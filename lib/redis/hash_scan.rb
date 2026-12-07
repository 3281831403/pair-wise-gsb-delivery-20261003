# frozen_string_literal: true

require "json"
require "redis/xxh3"

class Redis
  # Resumable, checkpointed traversal of a single Redis hash (`HSCAN`).
  #
  # `Redis::Commands::Hashes#hscan_each` is a one-shot, best-effort enumerator:
  # it keeps the scan cursor in a local variable and a returned cursor is only
  # meaningful once the whole page that produced it has been consumed. That is
  # the wrong granularity for an inspection job that delivers a few entries,
  # stops, and resumes in a later process: a page can contain several fields and
  # the caller may have confirmed only the first one. Advancing the HSCAN cursor
  # after the first confirmation would skip the unconfirmed tail of the page.
  #
  # This module separates the *savable read position* ({Checkpoint}) from the
  # *driver* ({Scanner}):
  #
  # * {Checkpoint} is a serializable value object. It records the HSCAN options,
  #   the cursor for the next server request, the page most recently received
  #   (so an unconfirmed tail survives process exit), and how many leading
  #   entries of that page the caller has confirmed. Persist it with
  #   {Checkpoint#to_json} after every confirmation and restore it with
  #   {Checkpoint.from_json} (or {Checkpoint.load_file}).
  # * {Scanner} drives `HSCAN` against any object responding to `#hscan`
  #   (a `Redis`, a `Redis::Cluster`, or a `Redis::Distributed` node router).
  #   Empty pages that carry a non-zero next cursor are skipped transparently;
  #   only cursor `"0"` ends the traversal.
  #
  # ## Page identity across reconnects
  #
  # A Redis cursor is an opaque encoded position, not a server-side page token.
  # After a reconnect (or a failover to a replica with different data, or a
  # mutation/rehash of the hash) the same cursor value can address a different
  # page, and the server has no way to prove it is "the same page". In the
  # default mode the already-received page is carried inside the checkpoint, so
  # the unconfirmed tail is resumed from local state with no identity claim.
  # When the caller opts into strict verification (`verify: true` /
  # `stable_pages: true`), the scanner re-requests the cursor that produced the
  # buffered page and compares a local fingerprint. A mismatch is reported as
  # {PageIdentityError} (or as a failed {Verification} from {Scanner#verify_page})
  # instead of silently continuing as if the correct page had been recovered.
  #
  # ## Guarantees
  #
  # Neither this checkpoint nor `hscan_each` provides a frozen snapshot. Ordinary
  # HSCAN semantics still apply across page boundaries: while the hash is being
  # written or rehashed, entries can be returned more than once or missed. The
  # checkpoint makes the item-level resume of an already received page exact; it
  # does not turn HSCAN into a consistent read. The strict verification mode
  # only adds a detectable page-identity check and is sound when the scanned hash
  # is stable between runs.
  module HashScan
    SERIALIZATION_VERSION = 1
    SCAN_OPTION_KEYS = %i[match count novalues].freeze

    # Raised when a cursor cannot be proven to address the same page that the
    # saved read position refers to (for example after a reconnect to a server
    # whose reply for that cursor differs). The scan refuses to pretend it
    # resumed at the correct page.
    class PageIdentityError < Redis::BaseError
      attr_reader :key, :cursor, :reason, :report

      def initialize(message = nil, report: nil)
        @report = report
        @key = report&.key
        @cursor = report&.cursor
        @reason = report&.reason
        super(message || default_message)
      end

      def self.from_report(report)
        message = +"HSCAN page identity could not be verified for hash " \
                   "#{report.key.inspect} at cursor #{report.cursor.inspect} " \
                   "(#{report.reason}). Refusing to resume as if the correct " \
                   "page was recovered; restart the scan from cursor 0 or scan " \
                   "a stable snapshot."
        new(message, report: report)
      end

      private

      def default_message
        "HSCAN page identity could not be verified; the saved cursor does not " \
          "reproduce the recorded page."
      end
    end

    # Alias for callers that name the failure after the mismatched page.
    PageMismatchError = PageIdentityError

    # Result of a page-identity re-check. `verified?` is false when the server
    # cannot reproduce the recorded page; `reason` is one of `:match`,
    # `:page_changed`, or `:no_recorded_page`.
    Verification = Struct.new(
      :verified, :reason, :key, :cursor, :expected_digest, :actual_digest,
      keyword_init: true
    ) do
      def verified?
        verified == true
      end
    end

    # A savable read position for one HSCAN batch over one hash key.
    #
    # The position is the single source of truth for resume. It is a plain data
    # object: serialize it with {#to_json} (or {#to_h}) and restore it with
    # {.from_json} (or {.from_h}). Each batch owns its own position; two
    # checkpoints for the same key never share state and scan independently.
    class Checkpoint
      attr_reader :key, :options

      # Cursor to send on the next HSCAN request once the buffered page is
      # fully confirmed. Starts at `"0"`.
      attr_accessor :cursor

      # Cursor argument used to fetch the currently buffered page (`"0"` for
      # the first page). Used by strict page verification.
      attr_accessor :page_cursor

      # Normalized entries of the most recently fetched page: an array of
      # `[field, value]` pairs in default mode, or an array of field strings
      # with `novalues: true`.
      attr_accessor :entries

      # Number of leading buffered entries the caller has confirmed (the local
      # confirmed read position). The next entry to deliver is
      # `entries[confirmed]`.
      attr_accessor :confirmed

      # Local fingerprint of {#entries} at fetch time, used for page re-checks.
      attr_accessor :digest

      # Whether the most recently fetched page returned cursor `"0"` (the end
      # of the cursor chain), even if its entries are not confirmed yet.
      attr_accessor :terminal

      # `"active"` or `"complete"`.
      attr_accessor :status

      # True for objects reconstructed via {.from_h}/{.from_json}; useful for
      # callers/tests that distinguish a restored position from a fresh one.
      attr_reader :restored

      # @param key [String] the hash key being scanned
      # @param options [Hash, nil] HSCAN options (`:match`, `:count`, `:novalues`);
      #   scan options may also be passed as keyword arguments
      # @param cursor [String, Integer] initial next cursor (default `"0"`)
      # @param entries [Array, nil] buffered page entries
      # @param page_cursor [String, Integer, nil] cursor that produced `entries`
      # @param confirmed [Integer] number of confirmed leading entries
      # @param digest [String, nil] page fingerprint
      # @param terminal [Boolean] whether the fetched page ended the scan
      # @param status [String] `"active"` or `"complete"`
      def initialize(key, options = nil, cursor: "0", entries: nil, page_cursor: nil,
                     confirmed: 0, digest: nil, terminal: false, status: "active",
                     restored: false, **keyword_options)
        @key = key.to_s
        merged_options = normalize_options(options || {})
        unless keyword_options.empty?
          merged_options = normalize_options(merged_options.merge(keyword_options))
        end
        @options = merged_options
        @cursor = cursor.to_s
        @page_cursor = page_cursor.nil? ? nil : page_cursor.to_s
        @entries = entries
        @confirmed = Integer(confirmed)
        @digest = digest
        @terminal = terminal ? true : false
        @status = status.to_s
        @restored = restored ? true : false
      end

      # Coerce a {Checkpoint}, a Hash (as produced by {#to_h}), or a JSON
      # String into a {Checkpoint}.
      def self.coerce(position)
        case position
        when Checkpoint then position
        when Hash then from_h(position)
        when String then load(position)
        when nil then new(nil)
        else
          raise ArgumentError, "cannot coerce #{position.class} into Redis::HashScan::Checkpoint"
        end
      end

      def novalues?
        @options[:novalues] == true
      end

      def complete?
        @status == "complete"
      end

      def active?
        !complete?
      end

      # Options hash ready to splat into `Redis#hscan`.
      def scan_options
        @options.reject { |_name, value| value.nil? || value == false }
      end

      # The next entry awaiting confirmation, or `nil` when the buffered page
      # is fully consumed.
      def current_entry
        return nil if @entries.nil?
        @entries[@confirmed]
      end

      # Field name of the entry at the confirmed position (the last confirmed
      # field when at least one entry was confirmed).
      def last_confirmed_field
        return nil if @confirmed.zero? || @entries.nil?
        entry = @entries[@confirmed - 1]
        entry.is_a?(Array) ? entry.first : entry
      end

      # Confirm delivery of the current entry (or `count` entries), advancing
      # the saved read position past them. Persist the checkpoint afterwards to
      # make the confirmation durable.
      #
      # @param count [Integer] how many entries to acknowledge
      # @return [self]
      def confirm!(count = 1)
        raise Redis::BaseError, "checkpoint is complete; nothing to confirm" if complete?
        @confirmed += Integer(count)
        self
      end

      alias ack! confirm!
      alias acknowledge! confirm!
      alias advance! confirm!

      # Non-bang spellings for callers that treat confirmation as a plain
      # state transition.
      alias confirm confirm!
      alias ack ack!

      # Alternative names for the confirmed entry offset (the saved read
      # position inside the buffered page).
      def offset
        @confirmed
      end

      def offset=(value)
        @confirmed = Integer(value)
      end

      alias index offset
      alias index= offset=

      def mark_complete!
        @status = "complete"
        self
      end

      # Record a freshly fetched page as the buffered page and reset the
      # confirmed prefix for it.
      def record_page!(requested_cursor, next_cursor, entries)
        @page_cursor = requested_cursor.to_s
        @cursor = next_cursor.to_s
        @entries = entries
        @confirmed = 0
        @digest = digest_page(entries)
        @terminal = next_cursor.to_s == "0"
        @status = "active"
        self
      end

      # Stable local fingerprint of a page's normalized entries. Deterministic
      # across processes and protocols; used only for the optional identity
      # re-check, never sent to Redis.
      def self.digest_page(entries)
        Redis::XXH3.hexdigest(canonical_page(entries))
      end

      def digest_page(entries = @entries)
        self.class.digest_page(entries)
      end

      # @return [Hash] a plain-data representation safe to serialize
      def to_h
        {
          "version" => SERIALIZATION_VERSION,
          "key" => @key,
          "options" => stringify_options(@options),
          "cursor" => @cursor,
          "page_cursor" => @page_cursor,
          "entries" => @entries,
          "confirmed" => @confirmed,
          "digest" => @digest,
          "terminal" => @terminal,
          "status" => @status
        }
      end

      # @param args [Array] passed to `JSON.generate`
      # @return [String] JSON representation of the read position
      def to_json(*args)
        JSON.generate(to_h, *args)
      end

      # Restore a checkpoint from a {#to_h} hash (string or symbol keys).
      def self.from_h(hash)
        data = stringify_keys(hash)
        new(
          data["key"],
          symbolize_options(data["options"]),
          cursor: data.fetch("cursor", "0"),
          entries: data["entries"],
          page_cursor: data["page_cursor"],
          confirmed: data.fetch("confirmed", 0),
          digest: data["digest"],
          terminal: data.fetch("terminal", false),
          status: data.fetch("status", "active"),
          restored: true
        )
      end

      # Restore a checkpoint from JSON produced by {#to_json}.
      def self.from_json(json)
        from_h(JSON.parse(json))
      end

      # Restore a checkpoint from JSON text, or from a file path whose contents
      # were written by {#save_file}/{#save}.
      def self.load(source)
        if source.is_a?(String) && File.file?(source)
          load_file(source)
        else
          from_json(source)
        end
      end

      # Alias for {.from_json}.
      def self.parse(json)
        from_json(json)
      end

      # Write the JSON position to `path` (call after each confirmation).
      def save_file(path)
        File.write(path, to_json)
        self
      end

      # Alias for {#save_file}.
      def save(path)
        save_file(path)
      end

      # Read a JSON position previously written with {#save_file}/{#save}.
      def self.load_file(path)
        from_json(File.read(path))
      end

      # String conversion is the JSON representation, so `File.write(path, cp)`
      # persists the position.
      def to_s
        to_json
      end

      def inspect
        "#<#{self.class} key=#{@key.inspect} cursor=#{@cursor.inspect} " \
          "confirmed=#{@confirmed} page_size=#{@entries&.size || 0} " \
          "status=#{@status.inspect}>"
      end

      private

      def normalize_options(options)
        options = {} if options.nil?
        normalized = {}
        SCAN_OPTION_KEYS.each do |name|
          next unless options.key?(name) || options.key?(name.to_s)
          value = options[name] || options[name.to_s]
          normalized[name] = case name
                             when :count then value.nil? ? nil : Integer(value)
                             when :novalues then value ? true : false
                             else value&.to_s
                             end
        end
        normalized
      end

      def stringify_options(options)
        options.each_with_object({}) { |(name, value), out| out[name.to_s] = value }
      end

      def self.symbolize_options(options)
        return {} if options.nil?
        options.each_with_object({}) do |(name, value), out|
          key = name.to_sym
          out[key] = case key
                     when :count then value.nil? ? nil : Integer(value)
                     when :novalues then value ? true : false
                     else value
                     end
        end
      end

      def self.stringify_keys(hash)
        hash.each_with_object({}) { |(key, value), out| out[key.to_s] = value }
      end

      def self.canonical_page(entries)
        Array(entries).map do |entry|
          if entry.is_a?(Array)
            entry.map { |part| part.to_s }.join("\u0000")
          else
            entry.to_s
          end
        end.join("\u0001")
      end
    end

    # Drives `HSCAN` from a {Checkpoint}.
    #
    # The scanner is pull-based. {#next_entry} (and its {#peek} alias) returns
    # the entry at the checkpoint's confirmed position without moving it; after
    # delivering an entry to the downstream sink, call {Checkpoint#confirm!} (or
    # {#confirm!} on the scanner) and persist the checkpoint. {#next} is the
    # iterator convenience that reads and advances the position in one call.
    # The {#each} block form matches `hscan_each` yield shape and also works as
    # a plain enumerator: when the block does not confirm, each handed-out entry
    # advances the position after the block returns normally.
    class Scanner
      include Enumerable

      # @return [Object] any client responding to `#hscan`
      attr_reader :redis, :checkpoint

      # Last page-identity report (from the lazy resume check or {#verify_page}).
      attr_reader :verification

      # @param redis [Object] a Redis-like client with `#hscan`
      # @param checkpoint [Checkpoint, Hash, String] the savable position
      # @param verify [Boolean] when true, re-check a restored/buffered page's
      #   identity before serving its unconfirmed tail and raise
      #   {PageIdentityError} on mismatch
      # @param stable_pages [Boolean] alias for `verify:`: set true when the
      #   scanned hash is stable enough that a cursor reproduces its page
      # @param stable [Boolean] another alias for `verify:`/`stable_pages:`
      # @param strict [Boolean] another alias for `verify:`
      def initialize(redis, checkpoint, verify: false, stable_pages: nil,
                     stable: nil, strict: nil)
        @redis = redis
        @checkpoint = Checkpoint.coerce(checkpoint)
        @strict_verify = verify == true || stable_pages == true ||
                          stable == true || strict == true
        @verification_done = false
        @verification = nil
      end

      alias position checkpoint

      def strict_verify?
        @strict_verify
      end

      # Iterate the remaining unconfirmed entries. Yields `[field, value]` pairs
      # in default mode and field strings with `novalues: true`, matching
      # `hscan_each`.
      #
      # @yieldparam entry [Array<String>, String] the next hash entry
      # @return [self]
      def each
        return enum_for(:each) unless block_given?
        loop do
          entry = next_entry
          break if entry.nil?
          confirmed_before = @checkpoint.confirmed
          yield entry
          @checkpoint.confirm! if @checkpoint.confirmed == confirmed_before
        end
        self
      end

      # Return the next entry awaiting confirmation without advancing the
      # confirmed position. Fetches subsequent pages as needed and skips empty
      # pages with a non-zero next cursor. Returns `nil` when the scan is
      # finished.
      #
      # @return [Array<String>, String, nil]
      def next_entry
        return nil if @checkpoint.complete?
        run_resume_verification!

        if @checkpoint.entries && @checkpoint.confirmed < @checkpoint.entries.size
          return @checkpoint.current_entry
        end

        if @checkpoint.terminal
          @checkpoint.mark_complete!
          return nil
        end

        fetch_next_page!
        next_entry
      end

      alias peek next_entry

      # Iterator-style read: returns the next entry and advances the saved
      # position past it (equivalent to {#next_entry} followed by
      # {Checkpoint#confirm!}). Prefer {#next_entry} + explicit
      # {Checkpoint#confirm!} when delivery itself must be acknowledged before
      # the position is advanced.
      #
      # @return [Array<String>, String]
      # @raise [StopIteration] when no entries remain
      def next
        entry = next_entry
        raise StopIteration, "hscan checkpoint #{@checkpoint.key.inspect} is complete" if entry.nil?
        @checkpoint.confirm!
        entry
      end

      # Confirm the current entry on the underlying checkpoint.
      def confirm!(count = 1)
        @checkpoint.confirm!(count)
      end

      alias ack! confirm!

      # Re-request the cursor that produced the buffered page and compare the
      # returned page fingerprint with the recorded one. This is a read-only
      # check: it never mutates the checkpoint.
      #
      # @return [Verification]
      def verify_page
        cursor = @checkpoint.page_cursor
        expected = @checkpoint.digest
        if cursor.nil? || expected.nil? || @checkpoint.entries.nil?
          @verification = Verification.new(
            verified: false, reason: :no_recorded_page, key: @checkpoint.key,
            cursor: cursor, expected_digest: expected, actual_digest: nil
          )
          return @verification
        end

        _next_cursor, entries = @redis.hscan(
          @checkpoint.key, cursor, **@checkpoint.scan_options
        )
        actual_digest = Checkpoint.digest_page(entries || [])
        verified = actual_digest == expected
        @verification = Verification.new(
          verified: verified,
          reason: verified ? :match : :page_changed,
          key: @checkpoint.key,
          cursor: cursor,
          expected_digest: expected,
          actual_digest: actual_digest
        )
        @verification
      end

      # Like {#verify_page}, but raises {PageIdentityError} when the page cannot
      # be reproduced.
      #
      # @return [Verification]
      # @raise [PageIdentityError]
      def verify_page!
        report = verify_page
        raise PageIdentityError.from_report(report) unless report.verified?
        report
      end

      # Human-readable statement of what the checkpoint guarantees about page
      # stability. The default mode is explicit that duplicates/omissions are
      # possible against a changing hash; nothing here claims a frozen snapshot.
      def guarantee
        if @strict_verify
          {
            stable_pages: true,
            snapshot: false,
            identity_check: true,
            notice: "Strict page verification is enabled: a cursor that does not " \
                    "reproduce the recorded page raises PageIdentityError. This " \
                    "is only sound while the hash is stable between runs; HSCAN " \
                    "still is not a snapshot under concurrent writes."
          }
        else
          {
            stable_pages: false,
            snapshot: false,
            identity_check: false,
            notice: "No server-stable page guarantee: resuming a cursor after a " \
                    "reconnect or a hash mutation can revisit or skip entries. " \
                    "Duplicates and omissions are possible, exactly as with " \
                    "hscan_each; the checkpoint only makes the already received " \
                    "page's unconfirmed tail exact."
          }
        end
      end

      private

      def run_resume_verification!
        return if @verification_done
        return unless @strict_verify
        return if @checkpoint.page_cursor.nil? || @checkpoint.digest.nil?
        report = verify_page
        raise PageIdentityError.from_report(report) unless report.verified?
        # Arm the gate only after a successful check; a failed identity check
        # leaves it armed so a retry re-checks the server instead of silently
        # serving the unverified local page.
        @verification_done = true
      end

      def fetch_next_page!
        loop do
          requested_cursor = @checkpoint.cursor
          next_cursor, entries = @redis.hscan(
            @checkpoint.key, requested_cursor, **@checkpoint.scan_options
          )
          entries ||= []
          @checkpoint.record_page!(requested_cursor, next_cursor, entries)
          return if entries.any?
          return if @checkpoint.terminal
          # An empty page with a non-zero next cursor is not the end: keep
          # following the cursor chain instead of stopping on the empty reply.
        end
      end
    end
  end

  # Compatibility aliases for the checkpoint/reader vocabulary.
  Hscan = HashScan

  module HashScan
    Position = Checkpoint
    State = Checkpoint
    Reader = Scanner
    Resumable = Scanner
  end

  HscanCheckpoint = HashScan::Checkpoint
  HscanPosition = HashScan::Checkpoint
  HscanState = HashScan::Checkpoint
  HscanScanner = HashScan::Scanner
  HscanReader = HashScan::Scanner
  HscanPageIdentityError = HashScan::PageIdentityError
  HscanPageMismatchError = HashScan::PageMismatchError
end
