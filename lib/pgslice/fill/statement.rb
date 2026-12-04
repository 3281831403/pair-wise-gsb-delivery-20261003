module PgSlice
  module Fill
    # A generated SQL statement together with its bind parameters and the
    # key range it covers. Local doubles capture these to assert what the
    # backfill would execute without opening a database connection.
    class Statement
      attr_reader :sql, :binds, :range, :kind

      def initialize(kind, sql, binds, range = nil)
        @kind = kind
        @sql = sql
        @binds = Array(binds)
        @range = range
      end

      def render(escape_literal)
        sql.gsub(/\$\d+/) do |placeholder|
          value = binds[placeholder[1..].to_i - 1]
          escape_literal.call(value)
        end
      end

      def to_h
        {
          "kind" => kind,
          "sql" => sql,
          "binds" => binds,
          "range" => range && {
            "from" => range.begin.to_a,
            "to" => range.end.to_a
          }
        }
      end
    end
  end
end
