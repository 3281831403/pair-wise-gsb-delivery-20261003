module PgSlice
  module Fill
    # Filters that must be applied to every snapshot, key-window and
    # insert statement of a run: the predeclared partition time boundary
    # and the user supplied --where clause.
    class Conditions
      attr_reader :time_field, :time_cast, :starting_time, :ending_time, :where

      def initialize(time_field: nil, time_cast: nil, starting_time: nil, ending_time: nil, where: nil)
        @time_field = time_field
        @time_cast = time_cast
        @starting_time = starting_time
        @ending_time = ending_time
        @where = where
      end

      def time_bounded?
        !!(time_field && starting_time && ending_time)
      end

      # SQL fragments plus the bind parameters they need, in order.
      # Keeping binds separate from the fragment lets callers combine
      # several conditions without renumbering placeholders.
      def parts(quote_ident, sql_date)
        parts = []
        if time_bounded?
          parts << Part.new(
            "#{quote_ident.call(time_field)} >= #{sql_date.call(starting_time, time_cast)} AND " \
              "#{quote_ident.call(time_field)} < #{sql_date.call(ending_time, time_cast)}"
          )
        end
        parts << Part.new(where) if where && !where.empty?
        parts
      end

      def to_h
        {
          "time_field" => time_field,
          "starting_time" => starting_time&.iso8601,
          "ending_time" => ending_time&.iso8601,
          "where" => where
        }
      end

      class Part
        attr_reader :sql, :binds

        def initialize(sql, binds = [])
          @sql = sql
          @binds = binds
        end
      end
    end
  end
end
