# frozen_string_literal: true

module ActiveRecordDoctor
  # A declared way in which the application actually reads a table.
  #
  # A constraint consists of columns filtered by equality and an optional
  # ordering. The ordering includes both the direction (ASC/DESC) and where
  # NULLs are placed. Indexes can satisfy a constraint directly (forward scan)
  # or by scanning backwards, which reverses both direction and NULL placement.
  class ReadConstraint
    class OrderTerm # :nodoc:
      attr_reader :column, :direction, :nulls

      def initialize(column, direction, nulls)
        @column = column.to_s
        @direction = direction
        @nulls = nulls
      end

      def to_s
        "#{column} #{direction.to_s.upcase} NULLS #{nulls.to_s.upcase}"
      end

      def reversed
        OrderTerm.new(
          column,
          direction == :asc ? :desc : :asc,
          nulls == :first ? :last : :first
        )
      end
    end

    attr_reader :table, :equalities, :order, :name

    def initialize(table:, equalities: [], order: [], name: nil)
      @table = table.to_s
      @equalities = Array(equalities).map(&:to_s)
      @order = order
      @name = name
    end

    # Returns :forward, :backward, or nil if the index cannot supply this
    # constraint.
    def scan_for(index)
      terms = self.class.index_terms(index)
      columns = terms.map(&:column)

      return nil unless equality_prefix?(columns)

      offset = equalities.count
      ordered_terms = terms[offset, order.count]
      return nil if ordered_terms.nil? || ordered_terms.count != order.count
      return nil unless ordered_terms.map(&:column) == order.map(&:column)

      return :forward if ordered_terms_match?(ordered_terms, reverse: false)
      return :backward if ordered_terms_match?(ordered_terms, reverse: true)

      nil
    end

    # True when the index is about the same read as this constraint. This is
    # intentionally broader than #scan_for? because an index can mention the
    # right columns but still have an ordering that cannot satisfy the read.
    def related_to?(index)
      index_columns = Array(index.columns).map(&:to_s)
      wanted_columns = equalities + order.map(&:column)

      return false if wanted_columns.empty?

      contains_all?(index_columns, wanted_columns) ||
        prefix?(index_columns, wanted_columns)
    end

    # True when the index covers only a leading subset of the columns needed by
    # this constraint. Such an index can still be dropped if a longer index
    # supplies the full declared read.
    def prefix_of?(index)
      index_columns = Array(index.columns).map(&:to_s)
      wanted_columns = equalities + order.map(&:column)

      !wanted_columns.empty? && prefix?(index_columns, wanted_columns)
    end

    def description
      parts = []
      parts << "equality on #{equalities.join(', ')}" unless equalities.empty?
      parts << "ORDER BY #{order.join(', ')}" unless order.empty?
      parts.join(" and ")
    end

    def to_s
      description
    end

    class << self
      def parse_collection(raw, default_table: nil)
        case raw
        when nil
          []
        when Array
          raw.flat_map { |item| parse_collection(item, default_table: default_table) }
        when Hash
          if constraint_definition?(raw)
            [parse(raw, default_table: default_table)]
          else
            raw.flat_map do |table, definition|
              parse_collection(definition, default_table: table)
            end
          end
        else
          raise ArgumentError, "invalid read constraint: #{raw.inspect}"
        end
      end

      def index_terms(index)
        orders = index.respond_to?(:orders) ? index.orders : nil

        Array(index.columns).each_with_index.map do |column, position|
          raw_order = order_for_column(orders, column, position)
          parse_order_value(column.to_s, raw_order)
        end
      end

      private

      def parse(definition, default_table:)
        table = definition[:table] || definition["table"] ||
          definition[:table_name] || definition["table_name"] ||
          definition[:on] || definition["on"] ||
          default_table

        if table.nil?
          raise ArgumentError, "read constraint is missing a table: #{definition.inspect}"
        end

        equalities = definition[:equalities] || definition["equalities"] ||
          definition[:equal] || definition["equal"] ||
          definition[:equality] || definition["equality"] ||
          definition[:equal_columns] || definition["equal_columns"] ||
          definition[:equality_columns] || definition["equality_columns"] ||
          definition[:filters] || definition["filters"] ||
          definition[:where] || definition["where"] ||
          definition[:predicates] || definition["predicates"] ||
          definition[:columns] || definition["columns"] ||
          definition[:keys] || definition["keys"] ||
          definition[:prefix] || definition["prefix"] ||
          []

        order = definition[:order] || definition["order"] ||
          definition[:order_by] || definition["order_by"] ||
          definition[:orders] || definition["orders"] ||
          definition[:sort] || definition["sort"] ||
          []

        ReadConstraint.new(
          table: table,
          equalities: parse_equalities(equalities),
          order: parse_order(order),
          name: definition[:name] || definition["name"]
        )
      end

      def constraint_definition?(hash)
        keys = hash.keys.map(&:to_sym)
        (keys & %i[
          table table_name on equalities equal equality equal_columns
          equality_columns filters where predicates columns keys prefix
          order orders order_by sort name
        ]).any?
      end

      def parse_equalities(raw)
        case raw
        when nil
          []
        when Array
          raw.map { |column| column_name(column) }
        when Hash
          raw.keys.map(&:to_s)
        else
          raw.to_s.split(/,|\bAND\b/i).map { |column| column_name(column) }
        end
      end

      def column_name(raw)
        text = raw.to_s.strip
        match = text.match(/\A(?:[`"\[]?)([A-Za-z_][A-Za-z0-9_.]*)(?:[`"\]]?)\s*(?:=|IS\b|IN\b)/)
        match ? match[1] : text.gsub(/\A[`"\[]|[`"\]]\z/, "")
      end

      def parse_order(raw)
        case raw
        when nil
          []
        when Hash
          if order_definition?(raw)
            [parse_order_term(raw)]
          else
            raw.map { |column, value| parse_order_value(column, value) }
          end
        when Array
          raw.flat_map do |item|
            if item.is_a?(String) && item.include?(",")
              parse_order(item.split(","))
            elsif item.is_a?(Hash) && !order_definition?(item)
              parse_order(item)
            else
              [parse_order_term(item)]
            end
          end
        when String
          parse_order(raw.split(","))
        else
          [parse_order_term(raw)]
        end
      end

      def order_definition?(value)
        keys = value.keys.map(&:to_sym)
        (keys & %i[column name key direction dir nulls null_order nulls_order]).any?
      end

      def parse_order_term(raw)
        case raw
        when Hash
          column = raw[:column] || raw["column"] || raw[:name] || raw["name"] ||
            raw[:key] || raw["key"]
          direction = raw[:direction] || raw["direction"] || raw[:dir] || raw["dir"]
          nulls = raw[:nulls] || raw["nulls"] || raw[:null_order] ||
            raw["null_order"] || raw[:nulls_order] || raw["nulls_order"]
          build_order_term(column, direction, nulls)
        when Array
          build_order_term(raw[0], raw[1], raw[2])
        when String, Symbol
          parse_order_string(raw.to_s)
        else
          raise ArgumentError, "invalid order term: #{raw.inspect}"
        end
      end

      def parse_order_value(column, raw)
        case raw
        when Hash
          direction = raw[:direction] || raw["direction"] || raw[:dir] || raw["dir"]
          nulls = raw[:nulls] || raw["nulls"] || raw[:null_order] ||
            raw["null_order"] || raw[:nulls_order] || raw["nulls_order"]
          build_order_term(column, direction, nulls)
        when Array
          build_order_term(column, raw[0], raw[1])
        else
          direction, nulls = parse_order_modifiers(raw.to_s)
          build_order_term(column, direction, nulls)
        end
      end

      def parse_order_string(raw)
        text = raw.strip
        before_modifiers = text.sub(/\s+(?:NULLS\s+(?:FIRST|LAST)|(?:FIRST|LAST))\z/i, "")
        modifiers = text[before_modifiers.length..-1].to_s

        split = before_modifiers.match(/\A(.+?)(?:\s+(ASC|DESC|ASCENDING|DESCENDING))?\z/i)
        column = split ? split[1] : before_modifiers
        direction = split && split[2]
        order_nulls = modifiers[/NULLS\s+(FIRST|LAST)/i, 1] || modifiers[/\b(FIRST|LAST)\b/i, 1]

        build_order_term(column, direction, order_nulls)
      end

      def parse_order_modifiers(raw)
        text = raw.strip
        direction = text[/\b(ASC|DESC|ASCENDING|DESCENDING)\b/i, 1]
        nulls = text[/\bNULLS\s+(FIRST|LAST)\b/i, 1] ||
          text[/\b(FIRST|LAST)\b/i, 1]
        [direction, nulls]
      end

      def build_order_term(column, direction, nulls)
        if column.nil? || column.to_s.strip.empty?
          raise ArgumentError, "order term is missing a column"
        end

        normalized_direction = normalize_direction(direction)
        default_nulls = normalized_direction == :desc ? :first : :last

        OrderTerm.new(
          column.to_s.strip,
          normalized_direction,
          normalize_nulls(nulls) || default_nulls
        )
      end

      def normalize_direction(raw)
        case raw.to_s.strip.downcase
        when "desc", "descending", "-"
          :desc
        else
          :asc
        end
      end

      def normalize_nulls(raw)
        case raw.to_s.strip.downcase
        when "first", "nulls first", "nulls_first", "null_first", "nulls-first", "1"
          :first
        when "last", "nulls last", "nulls_last", "null_last", "nulls-last", "-1"
          :last
        end
      end

      def order_for_column(orders, column, position)
        case orders
        when Hash
          orders[column] || orders[column.to_sym] ||
            orders[column.to_s] || orders[position]
        when nil
          nil
        else
          orders
        end
      end
    end

    private

    def equality_prefix?(columns)
      prefix = columns[0, equalities.count]
      prefix && prefix.sort == equalities.sort
    end

    def ordered_terms_match?(terms, reverse:)
      terms.each_with_index.all? do |term, position|
        expected = order[position]
        actual = reverse ? term.reversed : term
        actual.direction == expected.direction && actual.nulls == expected.nulls
      end
    end

    def contains_all?(array1, array2)
      (array2 - array1).empty?
    end

    def prefix?(lhs, rhs)
      lhs.count <= rhs.count && rhs[0...lhs.count] == lhs
    end
  end
end
