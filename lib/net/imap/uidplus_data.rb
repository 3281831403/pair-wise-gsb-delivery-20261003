# frozen_string_literal: true

module Net
  class IMAP < Protocol

    # >>>
    #   *NOTE:* <em>AppendUIDData replaced UIDPlusData for +APPENDUID+ in the
    #   +0.6.0+ release.</em>  To use AppendUIDData before +0.6.0+, set
    #   Config#parser_use_deprecated_uidplus_data to +false+.
    #
    # AppendUIDData represents the ResponseCode#data that accompanies the
    # +APPENDUID+ {response code}[rdoc-ref:ResponseCode].
    #
    # A server that supports +UIDPLUS+ (or +IMAP4rev2+) should send
    # AppendUIDData inside every TaggedResponse returned by the
    # append[rdoc-ref:Net::IMAP#append] command---unless the target mailbox
    # reports +UIDNOTSTICKY+.
    #
    # == Required capability
    # Requires either +UIDPLUS+ [RFC4315[https://www.rfc-editor.org/rfc/rfc4315]]
    # or +IMAP4rev2+ capability.
    class AppendUIDData < Data.define(:uidvalidity, :assigned_uids)
      def initialize(uidvalidity:, assigned_uids:)
        uidvalidity   = Integer(uidvalidity)
        assigned_uids = SequenceSet[assigned_uids]
        NumValidator.ensure_nz_number(uidvalidity)
        if assigned_uids.include_star?
          raise DataFormatError, "uid-set cannot contain '*'"
        end
        super
      end

      ##
      # attr_reader: uidvalidity
      # :call-seq: uidvalidity -> nonzero uint32
      #
      # The UIDVALIDITY of the destination mailbox.

      ##
      # attr_reader: assigned_uids
      #
      # A SequenceSet with the newly assigned UIDs of the appended messages.

      # Returns the number of messages that have been appended.
      def size
        assigned_uids.count_with_duplicates
      end
    end

    # >>>
    #   *NOTE:* <em>CopyUIDData replaced UIDPlusData for +COPYUID+ in the
    #   +0.6.0+ release.</em>  To use CopyUIDData before +0.6.0+, set
    #   Config#parser_use_deprecated_uidplus_data to +false+.
    #
    # CopyUIDData represents the ResponseCode#data that accompanies the
    # +COPYUID+ {response code}[rdoc-ref:ResponseCode].
    #
    # A server that supports +UIDPLUS+ (or +IMAP4rev2+) should send CopyUIDData
    # in response to
    # copy[rdoc-ref:Net::IMAP#copy], {uid_copy}[rdoc-ref:Net::IMAP#uid_copy],
    # move[rdoc-ref:Net::IMAP#copy], and {uid_move}[rdoc-ref:Net::IMAP#uid_move]
    # commands---unless the destination mailbox reports +UIDNOTSTICKY+.
    #
    # Note that copy[rdoc-ref:Net::IMAP#copy] and
    # {uid_copy}[rdoc-ref:Net::IMAP#uid_copy] return CopyUIDData in their
    # TaggedResponse.  But move[rdoc-ref:Net::IMAP#copy] and
    # {uid_move}[rdoc-ref:Net::IMAP#uid_move] _should_ send CopyUIDData in an
    # UntaggedResponse response before sending their TaggedResponse.  However
    # some servers do send CopyUIDData in the TaggedResponse for +MOVE+
    # commands---this complies with the older +UIDPLUS+ specification but is
    # discouraged by the +MOVE+ extension and disallowed by +IMAP4rev2+.
    #
    # == Required capability
    # Requires either +UIDPLUS+ [RFC4315[https://www.rfc-editor.org/rfc/rfc4315]]
    # or +IMAP4rev2+ capability.
    class CopyUIDData < Data.define(:uidvalidity, :source_uids, :assigned_uids)
      def initialize(uidvalidity:, source_uids:, assigned_uids:)
        uidvalidity   = Integer(uidvalidity)
        source_uids   = SequenceSet[source_uids]
        assigned_uids = SequenceSet[assigned_uids]
        NumValidator.ensure_nz_number(uidvalidity)
        if source_uids.include_star? || assigned_uids.include_star?
          raise DataFormatError, "uid-set cannot contain '*'"
        elsif source_uids.count_with_duplicates != assigned_uids.count_with_duplicates
          raise DataFormatError, "mismatched uid-set sizes for %s and %s" % [
            source_uids, assigned_uids
          ]
        end
        super
      end

      ##
      # attr_reader: uidvalidity
      #
      # The +UIDVALIDITY+ of the destination mailbox (a nonzero unsigned 32 bit
      # integer).

      ##
      # attr_reader: source_uids
      #
      # A SequenceSet with the original UIDs of the copied or moved messages.

      ##
      # attr_reader: assigned_uids
      #
      # A SequenceSet with the newly assigned UIDs of the copied or moved
      # messages.

      # Returns the number of messages that have been copied or moved.
      # source_uids and the assigned_uids will both the same number of UIDs.
      def size
        assigned_uids.count_with_duplicates
      end

      # :call-seq:
      #   assigned_uid_for(source_uid) -> uid
      #   self[source_uid] -> uid
      #
      # Returns the UID in the destination mailbox for the message that was
      # copied from +source_uid+ in the source mailbox.
      #
      # This is the reverse of #source_uid_for.
      #
      # Related: source_uid_for, each_uid_pair, uid_mapping
      def assigned_uid_for(source_uid)
        idx = source_uids.find_ordered_index(source_uid) and
          assigned_uids.ordered_at(idx)
      end
      alias :[] :assigned_uid_for

      # :call-seq:
      #   source_uid_for(assigned_uid) -> uid
      #
      # Returns the UID in the source mailbox for the message that was copied to
      # +assigned_uid+ in the source mailbox.
      #
      # This is the reverse of #assigned_uid_for.
      #
      # Related: assigned_uid_for, each_uid_pair, uid_mapping
      def source_uid_for(assigned_uid)
        idx = assigned_uids.find_ordered_index(assigned_uid) and
          source_uids.ordered_at(idx)
      end

      # Yields a pair of UIDs for each copied message.  The first is the
      # message's UID in the source mailbox and the second is the UID in the
      # destination mailbox.
      #
      # Returns an enumerator when no block is given.
      #
      # Please note the warning on uid_mapping before calling methods like
      # +to_h+ or +to_a+ on the returned enumerator.
      #
      # Related: uid_mapping, assigned_uid_for, source_uid_for
      def each_uid_pair
        return enum_for(__method__) unless block_given?
        source_uids.each_ordered_number.lazy
          .zip(assigned_uids.each_ordered_number.lazy) do
            |source_uid, assigned_uid|
            yield source_uid, assigned_uid
          end
      end
      alias each_pair each_uid_pair
      alias each      each_uid_pair

      # :call-seq: uid_mapping -> hash
      #
      # Returns a hash mapping each source UID to the newly assigned destination
      # UID.
      #
      # <em>*Warning:*</em> The hash that is created may consume _much_ more
      # memory than the data used to create it.  When handling responses from an
      # untrusted server, check #size before calling this method.
      #
      # Related: each_uid_pair, assigned_uid_for, source_uid_for
      def uid_mapping
        each_uid_pair.to_h
      end

    end

    # ======================================================================
    # Multi-batch UID COPY receipt reconciliation
    # ======================================================================
    #
    # {CopyUIDData} is the offline receipt for a *single* UID COPY round and
    # its {CopyUIDData#uid_mapping} is the convenient view for that one batch.
    # A migration program, however, copies the same source mailbox across many
    # rounds and the destination mailbox may be rebuilt between rounds: its
    # +UIDVALIDITY+ (the destination mailbox *generation*) can change while
    # freshly assigned destination UIDs happen to repeat the same numbers.
    #
    # {CopyUIDLedger} archives every round's server receipt together with the
    # *business batch* that received it and reconciles the positional pairs
    # across all rounds.  Pairing always follows the server receipt's original
    # response order (see {CopyUIDData#each_uid_pair}); a source UID in one
    # destination generation is never overwritten by the same number in another
    # generation.
    #
    # The ordinary single-round read calls on {CopyUIDData}
    # ({CopyUIDData#uid_mapping}, {CopyUIDData#assigned_uid_for},
    # {CopyUIDData#source_uid_for}, {CopyUIDData#each_uid_pair}) keep working
    # exactly as before.

    # CopyUIDPair is one located pairing from an archived UID COPY receipt.
    #
    # Every pair is tied to the destination mailbox generation
    # ({#uidvalidity}), the business batch ({#batch}) that received the
    # receipt, the pair's original position ({#position}) in the server
    # response, and the archived receipt ({#receipt_id}).  The same source
    # UID can therefore appear in several independent records when it was
    # copied in different generations or batches.
    class CopyUIDPair < Data.define(
      :source_uid, :target_uid, :uidvalidity, :batch,
      :position, :receipt_id, :sequence
    )
      # The destination mailbox generation (the receipt's +UIDVALIDITY+).
      def era = uidvalidity

      # The source UID, in the source mailbox.
      alias source source_uid

      # The UID assigned in the destination mailbox by the server receipt.
      alias target target_uid
      alias assigned_uid target_uid
      alias destination_uid target_uid

      # Returns the positional +[source_uid, target_uid]+ pair.
      def pair = [source_uid, target_uid]
      alias to_pair pair

      # The scope in which a source UID must be reconciled: one destination
      # mailbox generation plus one source UID.
      def conflict_key = [uidvalidity, source_uid].freeze
    end

    # CopyUIDConflict reports that one source UID was paired with more than
    # one distinct destination UID *within a single destination generation*.
    #
    # The original pair records are all retained: reporting a conflict never
    # drops or overwrites either pairing.
    class CopyUIDConflict < Data.define(:uidvalidity, :source_uid, :records)
      # All distinct destination UIDs reported for this source in this era.
      def target_uids = records.map(&:target_uid).uniq.sort

      # The business batches that contributed the conflicting pairings.
      def batches = records.map(&:batch)

      # The number of original pairing records behind the conflict.
      def pair_count = records.size
      alias size pair_count
    end

    # CopyUIDReceipt is one archived round of a UID COPY migration.
    #
    # It wraps the original {CopyUIDData} server receipt so that pairing is
    # always derived from the receipt's original positional order.  {#batch}
    # is the business batch (migration round/job) that received this receipt;
    # {#sequence} is the ledger-wide ingestion order; {#fingerprint} is the
    # idempotency identity used to de-duplicate redelivered receipts.
    class CopyUIDReceipt < Data.define(:data, :batch, :sequence, :fingerprint)
      def uidvalidity    = data.uidvalidity
      def source_uids    = data.source_uids
      def assigned_uids  = data.assigned_uids
      def size           = data.size

      # Delegates to the wrapped receipt's positional pair enumeration.
      def each_uid_pair(...) = data.each_uid_pair(...)

      # Single-round positional lookups, preserved verbatim.
      def assigned_uid_for(source_uid) = data.assigned_uid_for(source_uid)
      def source_uid_for(target_uid)    = data.source_uid_for(target_uid)

      # Builds the located {CopyUIDPair} for a position in this receipt.
      def pair_at(position, source_uid: nil, target_uid: nil)
        source_uid ||= source_uids.ordered_at(position)
        target_uid ||= assigned_uids.ordered_at(position)
        CopyUIDPair.new(
          source_uid: source_uid,
          target_uid: target_uid,
          uidvalidity: uidvalidity,
          batch: batch,
          position: position,
          receipt_id: fingerprint,
          sequence: sequence
        )
      end
    end

    # CopyUIDLedger archives every round's UID COPY offline receipt and reads
    # the accumulated pairings back by source UID history or by era-scoped
    # target UID reverse lookup.
    #
    #   ledger = Net::IMAP::CopyUIDLedger.new
    #   ledger.add(copy_uid_data_era10_to_21, batch: "migration-batch-1")
    #   ledger.add(copy_uid_data_era11_to_21, batch: "migration-batch-2")
    #   ledger.add(copy_uid_data_era11_to_24, batch: "migration-batch-3")
    #
    #   ledger.history_for(7)
    #   # => [CopyUIDPair(7 -> 21, uidvalidity: 10, ...),
    #   #     CopyUIDPair(7 -> 21, uidvalidity: 11, ...),
    #   #     CopyUIDPair(7 -> 24, uidvalidity: 11, ...)]
    #   ledger.reverse_for(21, uidvalidity: 10) # => era-10 record for source 7
    #   ledger.conflicts_for(11)[7]              # => CopyUIDConflict with both pairs
    #
    # Receipts are stored with their compressed {SequenceSet} ranges.  A
    # single UID or a small source window is resolved with the receipt's
    # ordered-index accessors, so a long UID range is never expanded into a
    # full +uid_mapping+ hash for these reads.
    class CopyUIDLedger
      # The archived receipts in ingestion (round) order.
      attr_reader :receipts

      # How many +add+ calls were de-duplicated as redelivered receipts.
      attr_reader :duplicate_count

      # Creates an empty ledger, optionally pre-loading receipts.  Each entry
      # may be a {CopyUIDData} or a {CopyUIDReceipt}; pass +batch:+ on
      # {#add} to tag the business batch.
      def initialize(receipts = nil)
        @receipts = []
        @by_fingerprint = {}
        @duplicate_count = 0
        (receipts || []).each { |receipt| add(receipt) }
      end

      # Archives one round's server receipt.
      #
      # +receipt+ is the {CopyUIDData} returned by +UID COPY+ (or an archived
      # {CopyUIDReceipt}).  +batch+ identifies the business batch that
      # received the pairing; when omitted the receipt is still ordered by its
      # ingestion round.
      #
      # Redelivering the same receipt (same business batch, destination
      # generation, and original ordered UID sets) is idempotent: the
      # existing {CopyUIDReceipt} is returned, {#duplicate_count} increases,
      # and no extra record or conflict is added.
      #
      # Returns the archived {CopyUIDReceipt} (the existing one for a
      # duplicate).
      def add(receipt, batch_value = nil, batch: nil, batch_id: nil)
        data = coerce_data(receipt)
        batch ||= batch_value
        batch ||= batch_id
        batch ||= receipt.batch if receipt.is_a?(CopyUIDReceipt)
        fingerprint = self.class.fingerprint_for(data, batch)
        if (existing = @by_fingerprint[fingerprint])
          @duplicate_count += 1
          return existing
        end
        archived = CopyUIDReceipt.new(
          data: data,
          batch: batch,
          sequence: @receipts.size + 1,
          fingerprint: fingerprint
        )
        @receipts << archived
        @by_fingerprint[fingerprint] = archived
        archived
      end
      alias record add
      alias ingest add
      alias add_receipt add
      alias append_receipt add
      alias_method :<<, :add

      # Number of archived (unique) receipts/rounds.
      def size = @receipts.size
      alias receipt_count size

      # Total number of positional pairs across all archived receipts.  Uses
      # SequenceSet cardinality rather than expanding the ranges.
      def pair_count = @receipts.sum(&:size)

      # Whether any redelivered receipt was de-duplicated.
      def duplicates? = @duplicate_count.positive?

      # Returns every located pair for +source+, across all generations and
      # business batches, in round/position order.
      #
      # +source+ may be a single UID (Integer), a Range, a sequence-set
      # String, or a {SequenceSet}; a single UID or small window is resolved
      # through ordered indexes without expanding the receipt's ranges.
      #
      # Optional filters: +uidvalidity:+ (or +era:+), +batch:+
      #
      # With no argument, returns every archived pair (a full reconciliation
      # scan).  Returns an Array of {CopyUIDPair}.
      def history_for(source = nil, uidvalidity: nil, era: nil, batch: nil)
        return each_pair.to_a if source.nil?
        query = SequenceSet[source]
        matches = []
        filtered_receipts(uidvalidity: uidvalidity || era, batch: batch).each do
          |receipt|
          each_matching_pair(receipt, query, :source) { |pair| matches << pair }
        end
        matches
      end
      alias history history_for
      alias by_source history_for
      alias source_history history_for
      alias records_for_source history_for
      alias find_by_source history_for
      alias lookup_source history_for
      alias history_by_source history_for

      # Returns the era-scoped reverse lookup for one destination UID: the
      # {CopyUIDPair} whose server-receipt position assigned +target+ in the
      # mailbox generation +uidvalidity+ (or +era+), or +nil+.
      #
      # Reverse lookups always work within one generation: target UID 21 in
      # generation 10 and target UID 21 in generation 11 are different
      # records.
      def reverse_for(target, uidvalidity: nil, era: nil, batch: nil)
        reverse_matches(target, uidvalidity: uidvalidity || era, batch: batch)
          .first
      end
      alias reverse_lookup reverse_for
      alias source_for_target reverse_for
      alias lookup_target reverse_for
      alias find_by_target reverse_for

      # Returns all era-scoped reverse matches for +target+ (an Array of
      # {CopyUIDPair}), usually one record per receipt/generation scope.
      def by_target(target, uidvalidity: nil, era: nil, batch: nil)
        reverse_matches(target, uidvalidity: uidvalidity || era, batch: batch)
      end
      alias reverse_history by_target
      alias records_for_target by_target

      # Returns the distinct destination UIDs paired with +source+ as a
      # compressed {SequenceSet}, preserving the range representation for
      # window-sized queries.
      def target_sequence_set_for(source, uidvalidity: nil, era: nil, batch: nil)
        SequenceSet[
          history_for(source, uidvalidity: uidvalidity, era: era, batch: batch)
            .map(&:target_uid)
        ]
      end
      alias targets_for_source target_sequence_set_for

      # Returns the distinct source UIDs that were assigned to +target+ within
      # one generation, as a compressed {SequenceSet}.
      def source_sequence_set_for_target(target, uidvalidity: nil, era: nil,
                                         batch: nil)
        era_value = uidvalidity || era
        if era_value.nil?
          raise ArgumentError, "uidvalidity (destination generation) is required"
        end
        SequenceSet[
          by_target(target, uidvalidity: era_value, batch: batch)
            .map(&:source_uid)
        ]
      end
      alias sources_for_target source_sequence_set_for_target

      # Reports conflicts for every generation:
      #
      #   { uidvalidity => { source_uid => CopyUIDConflict } }
      #
      # A conflict is a source UID that, within one destination generation,
      # was returned with more than one distinct target UID across receipts.
      # All original pair records remain available on each {CopyUIDConflict}.
      #
      # Pass +uidvalidity:+ (or +era:+) to limit the report to one generation;
      # {#conflicts_for} is the convenient single-generation form.
      def conflicts(uidvalidity: nil, era: nil)
        era_filter = uidvalidity || era
        grouped = Hash.new do |hash, generation|
          hash[generation] = Hash.new { |by_source, source| by_source[source] = [] }
        end
        each_pair do |pair|
          next if era_filter && pair.uidvalidity != era_filter
          grouped[pair.uidvalidity][pair.source_uid] << pair
        end
        report = {}
        grouped.each do |generation, by_source|
          conflicting = by_source.select do |_source_uid, records|
            records.map(&:target_uid).uniq.size > 1
          end
          next if conflicting.empty?
          report[generation] = conflicting.each_with_object({}) do
            |(source_uid, records), result|
            result[source_uid] = CopyUIDConflict.new(
              uidvalidity: generation,
              source_uid: source_uid,
              records: records
            )
          end
        end
        report
      end

      # Returns +{ source_uid => CopyUIDConflict }+ for one destination
      # generation (empty hash when that generation has no conflict).
      def conflicts_for(uidvalidity)
        conflicts(uidvalidity: uidvalidity).fetch(uidvalidity, {})
      end
      alias era_conflicts conflicts_for
      alias conflict_report_for conflicts_for

      # Flattened array of all {CopyUIDConflict} objects, optionally limited to
      # one generation.
      def conflict_objects(uidvalidity: nil, era: nil)
        conflicts(uidvalidity: uidvalidity, era: era).flat_map do
          |_generation, by_source| by_source.values
        end
      end

      # Whether the ledger (or one generation) currently reports a conflict.
      def has_conflicts?(uidvalidity = nil)
        if uidvalidity
          !conflicts_for(uidvalidity).empty?
        else
          !conflicts.empty?
        end
      end
      alias conflict? has_conflicts?

      # Streams every archived positional pair as a {CopyUIDPair}, in
      # round/position order.  Returns an enumerator when no block is given.
      def each_pair(&block)
        return enum_for(__method__) unless block_given?
        @receipts.each do |receipt|
          receipt.each_uid_pair.with_index do |(source_uid, target_uid), position|
            yield receipt.pair_at(
              position, source_uid: source_uid, target_uid: target_uid
            )
          end
        end
        self
      end
      alias each_record each_pair
      include Enumerable
      alias each each_pair

      # JSON-compatible snapshot of the archived offline receipts.
      def to_h
        {
          "format"    => "Net::IMAP::CopyUIDLedger",
          "version"   => 1,
          "receipts"  => @receipts.map { |receipt| receipt_to_h(receipt) }
        }
      end

      def to_json(*args)
        require "json"
        JSON.generate(to_h, *args)
      end

      # Saves the receipts as a JSON offline snapshot and returns +path+.
      def save(path)
        require "json"
        File.write(path, JSON.pretty_generate(to_h))
        path
      end

      # Rebuilds a ledger from a {#to_h} snapshot.  Replayed receipts are
      # de-duplicated by the same fingerprint rules as live ingestion.
      def self.from_h(hash)
        ledger = new
        Array(hash["receipts"]).each do |receipt_hash|
          data = CopyUIDData.new(
            uidvalidity: receipt_hash["uidvalidity"],
            source_uids: receipt_hash["source_uids"],
            assigned_uids: receipt_hash["assigned_uids"]
          )
          ledger.add(data, batch: receipt_hash["batch"])
        end
        ledger
      end

      # Rebuilds a ledger from a JSON string produced by {#to_json}.
      def self.from_json(string)
        require "json"
        from_h(JSON.parse(string))
      end

      # Rebuilds a ledger from a JSON file written by {#save}.
      def self.load(path)
        require "json"
        from_json(File.read(path))
      end

      def inspect
        "#<#{self.class} receipts=#{@receipts.size} " \
          "duplicates=#{@duplicate_count}>"
      end

      # Stable idempotency fingerprint for one receipt.  The ordered UID-set
      # strings preserve the server response's original pairing order.
      def self.fingerprint_for(data, batch)
        [
          batch.nil? ? "" : batch.to_s,
          data.uidvalidity.to_s,
          data.source_uids.to_s,
          data.assigned_uids.to_s
        ].join("\x1f")
      end

      private

      def coerce_data(receipt)
        case receipt
        when CopyUIDReceipt then receipt.data
        when CopyUIDData     then receipt
        else
          raise ArgumentError,
                "expected CopyUIDData or CopyUIDReceipt, got #{receipt.inspect}"
        end
      end

      def filtered_receipts(uidvalidity:, batch:)
        @receipts.select do |receipt|
          (uidvalidity.nil? || receipt.uidvalidity == uidvalidity) &&
            (batch.nil? || receipt.batch == batch)
        end
      end

      def reverse_matches(target, uidvalidity:, batch:)
        query = SequenceSet[target]
        matches = []
        filtered_receipts(uidvalidity: uidvalidity, batch: batch).each do |receipt|
          each_matching_pair(receipt, query, :target) { |pair| matches << pair }
        end
        matches
      end

      # Yields located pairs from +receipt+ whose +side+ UIDs intersect
      # +query+.  Runs are read from the compressed ordered entries and only
      # the intersecting (typically window-sized) numbers are expanded; the
      # aligned counterpart is fetched at the same original ordered position.
      def each_matching_pair(receipt, query, side)
        return enum_for(:each_matching_pair, receipt, query, side) unless block_given?
        key_set = side == :source ? receipt.source_uids : receipt.assigned_uids
        other_set = side == :source ? receipt.assigned_uids : receipt.source_uids
        position = 0
        key_set.each_entry do |entry|
          overlap = SequenceSet[entry] & query
          overlap.each_number do |uid|
            pair_position = position + entry_offset(entry, uid)
            other_uid = other_set.ordered_at(pair_position)
            source_uid, target_uid =
              side == :source ? [uid, other_uid] : [other_uid, uid]
            yield receipt.pair_at(
              pair_position, source_uid: source_uid, target_uid: target_uid
            )
          end
          position += entry_size(entry)
        end
      end

      def entry_size(entry)
        if entry.is_a?(Range)
          entry.end.nil? ? nil : entry.end - entry.begin + 1
        else
          1
        end
      end

      def entry_offset(entry, uid)
        entry.is_a?(Range) ? uid - entry.begin : 0
      end

      def receipt_to_h(receipt)
        {
          "batch"         => receipt.batch,
          "uidvalidity"   => receipt.uidvalidity,
          "source_uids"   => receipt.source_uids.to_s,
          "assigned_uids" => receipt.assigned_uids.to_s
        }
      end

    end

    # Common alternative names for the multi-batch ledger and its records.
    UidCopyLedger     = CopyUIDLedger
    UIDCopyLedger     = CopyUIDLedger
    CopyUIDHistory    = CopyUIDLedger
    CopyReceiptLedger = CopyUIDLedger
    UidCopyHistory    = CopyUIDLedger
    CopyUIDRecord     = CopyUIDPair
    CopyPair          = CopyUIDPair
    UidCopyPair       = CopyUIDPair
    CopyReceipt       = CopyUIDReceipt
    CopyConflict      = CopyUIDConflict

  end
end
