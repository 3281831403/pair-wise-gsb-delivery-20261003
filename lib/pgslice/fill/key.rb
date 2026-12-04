module PgSlice
  module Fill
    # A composite primary key value, compared in declared key order
    # (for example ["tenant_id", "record_id"]) instead of by a single
    # numeric range.
    class Key
      include Comparable

      attr_reader :values

      def initialize(values)
        @values = Array(values)
      end

      def <=>(other)
        values <=> other.values
      end

      def ==(other)
        other.is_a?(Key) && values == other.values
      end
      alias_method :eql?, :==

      def hash
        values.hash
      end

      def to_a
        values
      end

      def to_s
        "(#{values.join(", ")})"
      end

      def self.cast(value)
        value.is_a?(Key) ? value : new(value)
      end
    end
  end
end
