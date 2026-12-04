module PgSlice
  module Fill
    # Keyset backfill for composite primary keys.
    #
    # A run first takes a snapshot of the smallest and largest key that
    # match the current conditions, then pages the source in key order with
    # row-value comparisons ((a, b) > ($1, $2)) and inserts each row,
    # confirming the persisted key after every successful insert.
    class CompositePlan < Plan
      def run
        snapshot_min, snapshot_max = source.composite_key_bounds(primary_key, conditions)

        progress = Progress.new(
          source_table: source,
          dest_table: dest,
          primary_key: primary_key,
          conditions: conditions,
          snapshot_min: snapshot_min,
          snapshot_max: snapshot_max,
          confirmed_key: resume_key,
          batch_size: batch_size
        )
        @progress = progress

        if snapshot_min.nil?
          executor.log_nothing
          return @progress
        end

        cursor = resume_key
        batch_number = 1

        while cursor.nil? || cursor < snapshot_max
          window = source.composite_key_window(
            primary_key,
            conditions,
            after: cursor,
            limit: batch_size,
            upper_bound: snapshot_max
          )
          break if window.empty?

          inserted = 0
          window.each do |key|
            executor.write(insert_statement(key))
            @progress.confirm(key)
            inserted += 1
          end

          @progress.record_batch(window.first..window.last, inserted)
          cursor = window.last

          break if cursor >= snapshot_max

          executor.sleep(sleep_time) if sleep_time > 0
          batch_number += 1
        end

        @progress
      end

      private

      def insert_statement(key)
        fragments = condition_fragments
        values = key.to_a
        select_sql = +"SELECT #{column_list} FROM #{source.quote_table} WHERE #{key_columns} = (#{placeholders(values.length)})"
        select_sql << " AND #{fragments.map(&:sql).join(" AND ")}" if fragments.any?

        sql = <<~SQL
          INSERT INTO #{dest.quote_table} (#{column_list})
          #{select_sql}
        SQL

        Statement.new(:insert, sql, values, key..key)
      end

      def column_list
        @column_list ||= columns.map { |column| executor.quote_ident(column) }.join(", ")
      end

      def placeholders(count)
        count.times.map { |i| "$#{i + 1}" }.join(", ")
      end
    end
  end
end
