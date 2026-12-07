# frozen_string_literal: true

require 'json'
require 'digest'
require 'fileutils'

module ParallelTests
  # Provenance-aware history of per-file test runtimes.
  #
  # The legacy runtime log is a plain `relative/path.rb:12.3` file. It stores
  # one number per file, so a run cancelled after one second is indistinguishable
  # from a run that really finished in one second, and there is no record of the
  # run specification (platform / CI matrix) the timing was measured under.
  #
  # RuntimeHistory keeps a richer JSON Lines history. Every observation keeps
  # the owning file path (directory-qualified), its real outcome and the spec it
  # was measured under:
  #
  #   {"file":"spec/foo_spec.rb","duration":8,"status":"completed","spec":"linux"}
  #   {"file":"spec/foo_spec.rb","duration":1,"status":"interrupted","spec":"linux"}
  #   {"file":"spec/foo_spec.rb","duration":30,"status":"completed","spec":"windows"}
  #
  # A round only selects records that belong to the requested file identity,
  # match the current run spec and are trustworthy `completed` observations.
  # Interrupted records stay available as observed lower bounds (their duration
  # is the elapsed time before cancellation) but are never averaged as measured
  # times; records from other specs cannot override the current spec's estimate.
  #
  # The estimate is a planning value handed to the Grouper. It is never written
  # back to the history as a measured sample.
  module RuntimeHistory
    STATUS_COMPLETED = 'completed'
    STATUS_INTERRUPTED = 'interrupted'

    COMPLETED_STATUSES = [
      'completed', 'complete', 'success', 'successful', 'succeeded',
      'ok', 'passed', 'finished', 'done'
    ].freeze
    INTERRUPTED_STATUSES = [
      'interrupted', 'cancelled', 'canceled', 'canceled_run', 'aborted',
      'timeout', 'timed_out', 'killed', 'stopped', 'cancelled_before_finish',
      'interrupted_before_finish'
    ].freeze

    DEFAULT_HISTORY_PATH = 'tmp/parallel_runtime_history.jsonl'
    SPEC_ENV_VAR = 'PARALLEL_TEST_RUNTIME_SPEC'
    HISTORY_ENV_VAR = 'PARALLEL_TEST_RUNTIME_HISTORY'

    # Extended line form: `path:duration:status[:spec]`. The legacy
    # `path:duration` form is still accepted (last colon separates the time).
    EXTENDED_LINE_PATTERN = %r{\A(?<file>.+):(?<duration>\d+(?:\.\d+)?):(?<status>[A-Za-z_]+)(?::(?<spec>.+))?\z}

    class FormatError < ArgumentError; end

    def self.blank?(value)
      value.nil? || value.to_s.strip.empty?
    end

    # Stable owner key for a file reference. Relative paths resolve against
    # `root` (normally Dir.pwd), so files with the same basename in different
    # directories (`a/foo_spec.rb` vs `b/foo_spec.rb`) never share records.
    def self.canonical_path(path, root = Dir.pwd)
      return nil if blank?(path)
      expanded = File.expand_path(path.to_s, root.to_s)
      normalized = expanded.tr('\\', '/')
      normalized = normalized.downcase if Gem.win_platform?
      normalized
    end

    # Records without an explicit spec are legacy/unspecified observations and
    # match any round; a round without an explicit spec does not filter.
    # Otherwise specs must match exactly.
    def self.spec_matches?(record_spec, current_spec)
      return true if blank?(record_spec) || blank?(current_spec)
      record_spec.to_s.strip == current_spec.to_s.strip
    end

    def self.current_spec(options = {})
      options[:runtime_spec] ||
        ENV[SPEC_ENV_VAR] ||
        default_spec
    end

    def self.default_spec
      Gem::Platform.local.to_s
    rescue StandardError
      [RbConfig::CONFIG['host_os'], RbConfig::CONFIG['arch']].compact.join('-')
    end

    # Mean of completed sample durations; nil when there are no complete samples.
    def self.estimate(durations)
      values = Array(durations).filter_map do |duration|
        Float(duration)
      rescue ArgumentError, TypeError
        nil
      end
      return nil if values.empty?
      values.sum / values.size
    end

    def self.pretty_duration(duration)
      number = Float(duration)
      return number.to_i.to_s if number == number.to_i
      format('%.3f', number).sub(/0+\z/, '').sub(/\.\z/, '')
    rescue ArgumentError, TypeError
      duration.to_s
    end

    # Select per-file selections for one round. Returns a Hash keyed by the
    # exact requested file strings.
    def self.select(records, files:, spec: current_spec, root: Dir.pwd)
      record_list = records.is_a?(Store) ? records.records : Array(records)
      Array(files).each_with_object({}) do |file, selections|
        selections[file] = Selection.new(
          file: file,
          spec: spec,
          records: record_list,
          root: root
        )
      end
    end

    # Load every history source configured for a round and build the selection
    # plan the Runner hands to the Grouper.
    def self.build_plan(tests, options = {})
      options ||= {}
      spec = current_spec(options)
      root = options[:root] || Dir.pwd
      source_paths = []
      stores = []

      primary_path = options[:runtime_log] || options[:log_path]
      if !blank?(primary_path) && File.exist?(primary_path)
        source_paths << primary_path.to_s
        stores << Store.load(primary_path)
      end

      history_path = options[:runtime_history] || ENV[HISTORY_ENV_VAR]
      history_path = DEFAULT_HISTORY_PATH if blank?(history_path) && File.exist?(DEFAULT_HISTORY_PATH)
      if !blank?(history_path) && File.exist?(history_path)
        history_path = history_path.to_s
        unless source_paths.any? { |path| File.expand_path(path) == File.expand_path(history_path) }
          source_paths << history_path
          stores << Store.load(history_path)
        end
      end

      combined = Store.new
      stores.each { |store| combined.merge(store) }

      selections = Array(tests).map do |test|
        Selection.new(file: test, spec: spec, records: combined.records, root: root)
      end

      Plan.new(
        spec: spec,
        tests: Array(tests),
        selections: selections,
        stores: stores,
        source_paths: source_paths
      )
    end

    # Parse a history document/text into Record objects. Accepts JSON Lines, a
    # JSON array/envelope (`records`/`samples` with per-sample `attempts`), the
    # extended `path:duration:status[:spec]` lines and legacy `path:duration`.
    def self.parse_payload(text)
      content = text.to_s
      stripped = content.strip
      return [] if stripped.empty?

      if stripped.start_with?('{', '[')
        begin
          return expand_value(JSON.parse(stripped))
        rescue JSON::ParserError
          # Not a single JSON document: try JSON Lines / text formats below.
        end
      end

      records = []
      content.each_line do |line|
        line = line.strip
        next if line.empty?

        if line.start_with?('{', '[')
          begin
            records.concat(expand_value(JSON.parse(line)))
            next
          rescue JSON::ParserError
            # Fall through to line-based parsing.
          end
        end

        record = parse_line(line)
        records << record if record
      end
      records
    end

    def self.parse_line(line)
      if (match = EXTENDED_LINE_PATTERN.match(line))
        return Record.new(
          file: match[:file],
          duration: match[:duration],
          status: match[:status],
          spec: match[:spec],
          source: 'line'
        )
      end

      # Legacy format: the time is the last colon-separated field, so file
      # names containing colons (e.g. `spec/foo[1:2:3]:1`) keep working.
      file, _separator, time = line.rpartition(':')
      return nil if blank?(file) || blank?(time)
      duration = Float(time)
      Record.new(file: file, duration: duration, status: STATUS_COMPLETED, spec: nil, source: 'legacy')
    rescue ArgumentError, FormatError
      nil
    end

    # Flatten imported payloads (records, samples with retries/attempts, stores)
    # into individual Record observations, preserving every retry's own state.
    def self.expand_value(value, envelope = {})
      case value
      when Store
        value.records
      when Record
        [value]
      when Array
        value.flat_map { |item| expand_value(item, envelope) }
      when Hash
        expand_hash(value, envelope)
      else
        raise FormatError, "cannot import #{value.inspect}"
      end
    end

    def self.expand_hash(hash, envelope = {})
      if hash.key?('records') || hash.key?(:records)
        expand_value(hash['records'] || hash[:records], hash)
      elsif hash.key?('entries') || hash.key?(:entries)
        expand_value(hash['entries'] || hash[:entries], hash)
      elsif hash.key?('samples') || hash.key?(:samples)
        expand_value(hash['samples'] || hash[:samples], hash)
      elsif hash.key?('attempts') || hash.key?(:attempts) || hash.key?('retries') || hash.key?(:retries)
        expand_sample(hash, envelope)
      else
        [Record.new(envelope.merge(hash))]
      end
    end

    def self.expand_sample(sample, envelope = {})
      sample = sample.is_a?(Hash) ? sample : { 'duration' => sample }
      attempts = sample['attempts'] || sample[:attempts] || sample['retries'] || sample[:retries]
      sample_spec = sample['spec'] || sample[:spec] || envelope['spec'] || envelope[:spec]
      sample_id = sample['sample_id'] || sample[:sample_id] ||
        sample['id'] || sample[:id] || sample['run_id'] || sample[:run_id]
      file = sample['file'] || sample[:file] || envelope['file'] || envelope[:file]
      base = {
        file: file,
        spec: sample_spec,
        sample_id: sample_id,
        started_at: sample['started_at'] || sample[:started_at] ||
          envelope['started_at'] || envelope[:started_at]
      }

      if attempts
        Array(attempts).each_with_index.map do |attempt, index|
          attempt_hash = attempt.is_a?(Hash) ? attempt : { 'duration' => attempt }
          attempt_number = attempt_hash['attempt'] || attempt_hash[:attempt] ||
            attempt_hash['retry'] || attempt_hash[:retry] ||
            attempt_hash['try'] || attempt_hash[:try] || (index + 1)
          Record.new(base.merge(attempt_hash).merge(attempt: attempt_number))
        end
      else
        [Record.new(base.merge(sample))]
      end
    end

    # One timing observation: a single run or a single retry/attempt.
    class Record
      attr_reader :file, :duration, :status, :spec, :sample_id, :attempt,
                  :started_at, :id, :source

      def initialize(attributes = {})
        attributes = attributes.is_a?(Record) ? attributes.to_h : (attributes || {})
        @file = fetch(attributes, :file, :path, :filename, :name)
        @duration = parse_duration(fetch(attributes, :duration, :time, :seconds, :elapsed, :runtime))
        @status = normalize_status(fetch(attributes, :status, :state, :outcome, :result))
        @spec = normalize_spec(fetch(attributes, :spec, :run_spec, :spec_id, :platform))
        @sample_id = fetch(attributes, :sample_id, :sample, :run_id, :run)
        @attempt = normalize_attempt(fetch(attributes, :attempt, :retry, :retries, :try))
        @started_at = fetch(attributes, :started_at, :timestamp, :ts, :at)
        @id = fetch(attributes, :id, :uid, :record_id)
        @source = fetch(attributes, :source) || 'history'
      end

      def completed?
        status == STATUS_COMPLETED
      end

      def interrupted?
        status == STATUS_INTERRUPTED
      end

      def key(root = Dir.pwd)
        RuntimeHistory.canonical_path(file, root)
      end

      # Explicit id wins; otherwise fingerprint the observation identity so the
      # same sample imported twice collapses to one record.
      def uid
        return @id.to_s unless RuntimeHistory.blank?(@id)
        identity = [
          key,
          format('%.6f', duration.to_f),
          status,
          spec.to_s,
          sample_id.to_s,
          attempt.to_s,
          started_at.to_s
        ].join("\0")
        "rec-#{Digest::SHA256.hexdigest(identity)}"
      end

      def to_h
        {
          id: @id,
          file: @file,
          duration: @duration,
          status: @status,
          spec: @spec,
          sample_id: @sample_id,
          attempt: @attempt,
          started_at: @started_at,
          source: @source
        }.compact
      end

      def ==(other)
        other.is_a?(Record) && uid == other.uid
      end
      alias eql? ==

      def hash
        uid.hash
      end

      private

      def fetch(attrs, *keys)
        keys.each do |key|
          return attrs[key] if attrs.key?(key)
          return attrs[key.to_s] if attrs.key?(key.to_s)
        end
        nil
      end

      def parse_duration(value)
        return nil if RuntimeHistory.blank?(value)
        number = Float(value)
        if number.nan? || number.infinite? || number < 0
          raise FormatError, "invalid duration #{value.inspect}"
        end
        number
      rescue ArgumentError => e
        raise FormatError, e.message
      end

      def normalize_status(value)
        return STATUS_COMPLETED if RuntimeHistory.blank?(value)
        token = value.to_s.strip.downcase.tr(' ', '_').tr('-', '_')
        return STATUS_COMPLETED if COMPLETED_STATUSES.include?(token)
        return STATUS_INTERRUPTED if INTERRUPTED_STATUSES.include?(token)
        token
      end

      def normalize_spec(value)
        RuntimeHistory.blank?(value) ? nil : value.to_s.strip
      end

      def normalize_attempt(value)
        return nil if RuntimeHistory.blank?(value)
        Integer(value)
      rescue ArgumentError, TypeError
        value
      end
    end

    # Append-friendly, deduplicating collection of records.
    class Store
      attr_reader :path, :records, :added_count, :duplicate_count

      def initialize(path = nil)
        @path = path
        @records = []
        @uids = {}
        @added_count = 0
        @duplicate_count = 0
      end

      def self.load(path)
        store = new(path)
        store.load_file(path)
        store
      end

      def load_file(path = @path)
        raise Errno::ENOENT, "No runtime history file: #{path}" unless File.file?(path)
        import(RuntimeHistory.parse_payload(File.read(path)))
        @path = path
        self
      end

      # Add one record (Hash or Record). Returns true when added, false when it
      # was a duplicate already present.
      def add(record)
        record = Record.new(record) if record.is_a?(Hash)
        uid = record.uid
        if @uids.key?(uid)
          @duplicate_count += 1
          return false
        end
        @uids[uid] = record
        @records << record
        @added_count += 1
        true
      end

      # Import a Store, an Array of records/hashes or a payload with samples
      # and retries. Re-importing the same data is idempotent.
      def import(value)
        RuntimeHistory.expand_value(value).each { |record| add(record) }
        self
      end

      def merge(other)
        import(other.is_a?(Store) ? other.records : other)
        self
      end
      alias merge! merge

      # Persist the canonical JSON Lines representation. This only writes
      # observed records; estimates are never saved here.
      def save(path = @path)
        raise ArgumentError, 'no path to save runtime history' if RuntimeHistory.blank?(path)
        directory = File.dirname(path)
        FileUtils.mkdir_p(directory) unless directory == '.' || directory.nil?
        payload = @records.map { |record| JSON.generate(record.to_h) }.join("\n")
        File.write(path, payload.empty? ? '' : "#{payload}\n")
        path
      end

      def size
        @records.size
      end

      def empty?
        @records.empty?
      end

      def each(&block)
        @records.each(&block)
      end
    end

    # Selection + estimate for one requested file in one round.
    class Selection
      attr_reader :file, :key, :spec, :completed_records, :interrupted_records,
                  :foreign_records, :estimate, :lower_bound

      def initialize(file:, spec:, records:, root: Dir.pwd)
        @file = file.to_s
        @spec = spec.to_s
        @key = RuntimeHistory.canonical_path(@file, root)
        record_list = Array(records)

        matching = record_list.select do |record|
          record.key(root) == @key && RuntimeHistory.spec_matches?(record.spec, @spec)
        end

        @completed_records = matching.select(&:completed?).reject { |record| record.duration.nil? }.sort_by(&:duration)
        @interrupted_records = matching.select(&:interrupted?).reject { |record| record.duration.nil? }.sort_by(&:duration)
        @foreign_records = record_list.select do |record|
          record.key(root) == @key && !RuntimeHistory.spec_matches?(record.spec, @spec)
        end

        @estimate = RuntimeHistory.estimate(@completed_records.map(&:duration))
        @lower_bound = @interrupted_records.map(&:duration).max
      end

      def usable?
        !@estimate.nil?
      end

      alias value estimate
      alias time estimate

      def sample_durations
        @completed_records.map(&:duration)
      end

      # Readable explanation of why no trustworthy estimate exists.
      def reason
        return nil if usable?
        details = []
        if @interrupted_records.any?
          bounds = @interrupted_records.map { |record| RuntimeHistory.pretty_duration(record.duration) }.join(', ')
          details << "#{@interrupted_records.size} interrupted run(s) only observed lower bound(s) >= #{bounds}s"
        end
        if @foreign_records.any?
          foreign = @foreign_records.map do |record|
            "#{record.status} #{RuntimeHistory.pretty_duration(record.duration)}s from spec '#{record.spec || 'unknown'}'"
          end.join('; ')
          details << "ignored #{@foreign_records.size} record(s) from other specs (#{foreign})"
        end
        details.empty? ? "no runtime records for spec '#{@spec}'" : details.join('; ')
      end
    end

    # Result of building a round's runtime data: the Hash of estimates handed to
    # the Grouper plus the provenance/reporting data behind it.
    class Plan
      attr_reader :spec, :tests, :selections, :stores, :source_paths, :runtimes

      def initialize(spec:, tests:, selections:, stores:, source_paths:)
        @spec = spec
        @tests = tests
        @selections = selections
        @stores = stores
        @source_paths = source_paths
        @runtimes = {}
        selections.each do |selection|
          @runtimes[selection.file] = selection.estimate if selection.usable?
        end
      end

      def selection_for(test)
        @selections.find { |selection| selection.file == test.to_s }
      end

      def history_present?
        # A configured source file that exists (even if empty or holding only
        # unusable records) still warrants a readable fallback explanation.
        !@source_paths.empty? || @stores.any? { |store| !store.empty? }
      end

      def matched_count
        @runtimes.size
      end

      def fallback_reason
        return nil unless history_present?
        lines = [
          "Runtime history for spec '#{@spec}' has completed matching samples for " \
            "#{matched_count}/#{@tests.size} test file(s)."
        ]
        @selections.reject(&:usable?).each do |selection|
          next if selection.reason.nil?
          lines << "  - #{selection.file}: #{selection.reason}"
        end
        lines << 'Falling back to file size for this round.'
        lines.join("\n")
      end

      # Extra detail appended to RuntimeLogTooSmallError.
      def shortage_detail
        missing = @selections.reject(&:usable?)
        return nil if missing.empty?
        details = missing.map { |selection| "#{selection.file} (#{selection.reason || 'no data'})" }.join('; ')
        " Spec '#{@spec}' selection: #{details}."
      end

      # Human-readable account of the actual selection, clearly labelling
      # aggregate estimates as estimates rather than measured times.
      def verbose_lines
        lines = ["Runtime selection for spec '#{@spec}':"]
        @selections.each do |selection|
          if selection.usable?
            samples = selection.sample_durations.map { |duration| RuntimeHistory.pretty_duration(duration) }.join(', ')
            line = "  #{selection.file}: estimate #{RuntimeHistory.pretty_duration(selection.estimate)}s " \
                   "(mean of #{selection.completed_records.size} completed sample(s) [#{samples}]; " \
                   'the estimate is used for balancing and is not stored as a measured time)'
            if selection.interrupted_records.any?
              bounds = selection.interrupted_records.map { |record| RuntimeHistory.pretty_duration(record.duration) }.join(', ')
              line += "; interrupted lower bound(s) #{bounds}s excluded from the estimate"
            end
            if selection.foreign_records.any?
              foreign = selection.foreign_records.map do |record|
                "#{record.spec || '?'}=#{RuntimeHistory.pretty_duration(record.duration)}s"
              end.join(', ')
              line += "; foreign-spec sample(s) excluded [#{foreign}]"
            end
            lines << line
          else
            lines << "  #{selection.file}: no trustworthy estimate (#{selection.reason})"
          end
        end
        lines
      end
    end
  end
end
