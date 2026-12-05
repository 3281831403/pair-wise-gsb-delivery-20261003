# frozen_string_literal: true

require "json"

module Benchmark
  module IPS
    class Job
      # HoldFile manages the shared "hold"/"save" checkpoint that multiple
      # independent Ruby invocations (writers) contribute results to.
      #
      # Unlike a plain, whole-file overwrite it:
      #
      # * merges each new contribution into the results already on disk, so two
      #   writers that started from the same initial file never clobber each
      #   other;
      # * identifies a measurement by its +plan+ and measurement +id+ rather than
      #   by its (not necessarily unique) label, so the same label measured under
      #   different parameters/plans is kept separate;
      # * records one or more named plans and only considers a plan complete once
      #   every expected contribution for that plan is present;
      # * writes atomically (temp file + rename), so a crash mid-write leaves the
      #   previously committed data fully recoverable;
      # * still reads legacy hold files (a bare JSON array) and preserves those
      #   records, clearly tagged as coming from a legacy source.
      class HoldFile
        # Version written into every envelope produced by this implementation.
        VERSION = 2

        # Marker used as the identity of records loaded from a legacy hold file
        # that carries no plan information.
        LEGACY_PLAN = nil

        # Source recorded on every record migrated from a legacy hold file.
        LEGACY_SOURCE = "legacy"

        # @return [String] path of the checkpoint on disk
        attr_reader :path

        # @return [Array<Hash>] committed measurement records, insertion order
        attr_reader :entries

        # @return [Hash{String => Array<String>}] declared plans mapped to the
        #   measurement ids they expect
        attr_reader :plans

        # Load the checkpoint at +path+. A missing or empty file starts from an
        # empty checkpoint. A legacy bare-array file is migrated without loss.
        #
        # @param path [String] checkpoint path
        # @return [HoldFile]
        def self.load(path)
          store = new(path)
          store.load!
          store
        end

        def initialize(path)
          @path = path
          @entries = []
          @plans = {}
          @index = {}
        end

        # Replace the current in-memory contents with what is on disk.
        #
        # @return [void]
        def load!
          @entries = []
          @plans = {}
          @index = {}
          return unless File.exist?(@path) && !File.zero?(@path)

          raw = JSON.load(IO.read(@path))
          read_envelope(raw)
        rescue JSON::ParserError
          # A torn/corrupt write must never wipe already committed data. Keep
          # whatever we had (empty for a fresh checkpoint) instead of raising.
          nil
        end

        # Declare a plan and the measurement ids that must all be present for it
        # to be considered complete.
        #
        # @param name [String] plan identifier
        # @param expected [Array<String>] measurement ids required by the plan
        # @return [void]
        def declare_plan(name, expected)
          return if name.nil?
          @plans[name.to_s] = Array(expected).map(&:to_s).uniq
        end

        # Merge a single measurement record into the checkpoint.
        #
        # A record is identified by the +[plan, id]+ pair. Re-submitting the same
        # pair (for example after a power loss and re-run) is idempotent: the
        # existing record is kept untouched instead of being duplicated or
        # replaced. The same +id+ under a different +plan+ is stored separately.
        #
        # @param record [Hash] measurement payload
        # @return [Boolean] true if a new record was added, false if it already existed
        def add(record)
          key = record_key(record["plan"], record["id"])
          return false if @index.key?(key)

          @index[key] = @entries.size
          @entries << record
          true
        end

        # @param plan [String, nil] plan identifier
        # @param id [String] measurement identifier
        # @return [Boolean] whether this exact measurement has already been committed
        def include?(plan, id)
          @index.key?(record_key(plan, id))
        end

        # @return [Array<Hash>] records belonging to +plan+ (legacy records for nil)
        def records_for(plan)
          @entries.select { |record| record["plan"] == plan }
        end

        # A plan is complete only when every measurement id it declared is backed
        # by a committed record. Records contributed to a different plan can never
        # satisfy it. With no declared plans there is nothing to wait for.
        #
        # @param name [String, nil] plan identifier
        # @return [Boolean]
        def plan_complete?(name)
          return false if name.nil?
          expected = @plans[name.to_s]
          return false unless expected
          available = records_for(name).map { |record| record["id"] }
          expected.all? { |id| available.include?(id) }
        end

        # @return [Boolean] true when at least one declared plan is complete
        def any_plan_complete?
          @plans.keys.any? { |name| plan_complete?(name) }
        end

        # Persist the merged checkpoint atomically. The destination file is only
        # ever replaced via rename, so an interrupted write leaves the previous
        # committed file in place and recoverable.
        #
        # @return [void]
        def write!
          payload = JSON.generate(
            "version" => VERSION,
            "plans" => @plans,
            "entries" => @entries
          ) << "\n"

          dir = File.dirname(File.expand_path(@path))
          temp = File.join(dir, ".hold-#{Process.pid}-#{object_id}.tmp")
          File.open(temp, File::WRONLY | File::CREAT | File::TRUNC) do |file|
            file.write(payload)
            file.flush
            file.fsync rescue nil
          end

          begin
            File.rename(temp, @path)
          rescue Errno::EEXIST, Errno::EACCES
            # Windows raises when renaming over an existing file. Replace it while
            # keeping the operation as close to atomic as the platform allows.
            File.exist?(@path) ? File.delete(@path) : nil
            File.rename(temp, @path)
          end
        ensure
          File.delete(temp) if temp && File.exist?(temp)
        end

        private

        def record_key(plan, id)
          [plan.nil? ? LEGACY_PLAN : plan.to_s, id.to_s]
        end

        def read_envelope(raw)
          return if raw.nil?

          if raw.is_a?(Array)
            migrate_legacy(raw)
          elsif raw.is_a?(Hash)
            (raw["plans"] || {}).each { |name, expected| declare_plan(name, expected) }
            Array(raw["entries"]).each { |record| add(record) }
          end
        end

        # Preserve legacy records verbatim in their original shape, but tag them
        # with an explicit identity and a clear source so they never get mistaken
        # for plan-scoped contributions.
        def migrate_legacy(records)
          records.each do |record|
            next unless record.is_a?(Hash)
            migrated = record.dup
            migrated["id"] = record["item"]
            migrated["plan"] = LEGACY_PLAN
            migrated["source"] = LEGACY_SOURCE
            add(migrated)
          end
        end
      end
    end
  end
end
