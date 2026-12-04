require "json"

module PgSlice
  module Fill
    # Checkpoint for a backfill run. The confirmed key is the last key that
    # was actually persisted, so a rerun resumes strictly after it. It is
    # never derived from MAX(primary key) on the destination, because the
    # destination can hold rows the source does not.
    class Progress
      attr_accessor :source_table, :dest_table, :primary_key, :conditions,
        :snapshot_min, :snapshot_max, :confirmed_key, :batch_size, :batches

      def initialize(source_table:, dest_table:, primary_key:, conditions:,
        snapshot_min: nil, snapshot_max: nil, confirmed_key: nil,
        batch_size: nil, batches: [])
        @source_table = source_table
        @dest_table = dest_table
        @primary_key = Array(primary_key)
        @conditions = conditions
        @snapshot_min = snapshot_min
        @snapshot_max = snapshot_max
        @confirmed_key = confirmed_key
        @batch_size = batch_size
        @batches = batches
      end

      def composite?
        primary_key.length > 1
      end

      def record_batch(range, inserted)
        batches << {
          "number" => batches.length + 1,
          "from" => range.begin.to_a,
          "to" => range.end.to_a,
          "inserted" => inserted
        }
      end

      def confirm(key)
        @confirmed_key = key
      end

      def resume_key
        confirmed_key
      end

      def complete?
        snapshot_max && confirmed_key == snapshot_max
      end

      def marker
        return nil unless confirmed_key

        if composite?
          "/* resume key: #{confirmed_key.values.map(&:to_s).join(",")} */"
        else
          "/* resume key: #{confirmed_key.values.first} */"
        end
      end

      def as_json
        {
          "source_table" => source_table.to_s,
          "dest_table" => dest_table.to_s,
          "primary_key" => primary_key,
          "snapshot" => {
            "min" => snapshot_min&.to_a,
            "max" => snapshot_max&.to_a
          },
          "conditions" => conditions.to_h,
          "confirmed_key" => confirmed_key&.to_a,
          "resume_key" => resume_key&.to_a,
          "batch_size" => batch_size,
          "complete" => complete?,
          "batches" => batches
        }
      end

      def to_json(*args)
        JSON.generate(as_json, *args)
      end
    end
  end
end
