module PgSlice
  module Fill
    # Original numeric backfill: range breaks every batch_size on the
    # first (and only) primary key column. --start remains the only numeric
    # parameter and behaves exactly as before.
    class NumericPlan < Plan
      def initialize(start_id: nil, swapped: false, **kwargs)
        super(**kwargs)
        @start_id = start_id
        @swapped = swapped
      end

      def run
        max_source_id = source.max_id(primary_key.first)

        starting_id =
          if @start_id
            @start_id
          elsif resume_key
            resume_key.values.first
          else
            starting_id_from_destination(max_source_id)
          end

        progress = Progress.new(
          source_table: source,
          dest_table: dest,
          primary_key: primary_key,
          conditions: conditions,
          snapshot_min: Key.new([starting_id]),
          snapshot_max: Key.new([max_source_id]),
          confirmed_key: Key.new([starting_id]),
          batch_size: batch_size
        )
        @progress = progress

        batch_count = ((max_source_id - starting_id) / batch_size.to_f).ceil
        if batch_count == 0
          executor.log_nothing
          return @progress
        end

        column = primary_key.first
        i = 1
        current_id = starting_id

        while current_id < max_source_id
          range_begin = current_id
          range_end = current_id + batch_size
          statement = insert_statement(column, range_begin, range_end, i, batch_count)
          executor.write(statement)

          inserted = [batch_size, max_source_id - range_begin].min
          @progress.confirm(Key.new([range_end]))
          @progress.record_batch(Key.new([range_begin])..Key.new([range_end]), inserted)

          current_id = range_end
          i += 1
          executor.sleep(sleep_time) if sleep_time > 0 && current_id <= max_source_id
        end

        @progress
      end

      private

      def starting_id_from_destination(max_source_id)
        max_dest_id = dest.max_id(
          primary_key.first,
          where: conditions.where,
          below: swapped? ? max_source_id : nil
        )

        if max_dest_id == 0 && !swapped?
          min_source_id = source.min_id(
            primary_key.first,
            conditions.time_field,
            conditions.time_cast,
            conditions.starting_time,
            conditions.where
          )
          max_dest_id = min_source_id - 1 if min_source_id
        end

        max_dest_id
      end

      def swapped?
        @swapped
      end

      def insert_statement(column, range_begin, range_end, index, batch_count)
        quoted_column = executor.quote_ident(column)
        where = +"#{quoted_column} > #{executor.escape_literal(range_begin)} AND " \
          "#{quoted_column} <= #{executor.escape_literal(range_end)}"

        fragments = condition_fragments
        where << " AND #{fragments.map(&:sql).join(" AND ")}" if fragments.any?

        sql = <<~SQL
          /* #{index} of #{batch_count} */
          INSERT INTO #{dest.quote_table} (#{column_list})
              SELECT #{column_list} FROM #{source.quote_table}
              WHERE #{where}
        SQL

        Statement.new(
          :insert,
          sql,
          [],
          Key.new([range_begin])..Key.new([range_end])
        )
      end

      def column_list
        @column_list ||= columns.map { |column| executor.quote_ident(column) }.join(", ")
      end
    end
  end
end
