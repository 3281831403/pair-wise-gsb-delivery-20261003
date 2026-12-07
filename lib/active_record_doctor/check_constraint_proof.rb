# frozen_string_literal: true

module ActiveRecordDoctor
  # Statically determines whether a CHECK constraint expression guarantees
  # that a column can never be NULL.
  #
  # The expression is parsed into a small catalog of boolean structures
  # (AND/OR/NOT and `column IS [NOT] NULL` predicates). Anything that cannot
  # be recognized is treated as an opaque, potentially TRUE leaf instead of
  # being evaluated, so arbitrary SQL expressions are never executed.
  module CheckConstraintProof
    # Three-valued logic values mirroring SQL semantics: NULL comparisons
    # evaluate to UNKNOWN, and a CHECK rejects rows for which the expression
    # is not TRUE (i.e. FALSE or UNKNOWN).
    TRUE = :true
    FALSE = :false
    UNKNOWN = :unknown

    BOOLEAN_KEYWORDS = %w[AND OR NOT].freeze
    KEYWORDS = %w[AND OR NOT IS NULL].freeze

    class ParseError < StandardError; end

    Token = Struct.new(:kind, :value)

    # Returns the set of SQL truth values the expression can evaluate to when
    # the column is NULL. A NULL insert is accepted by a CHECK only when the
    # expression is TRUE, so the column is provably non-NULL when TRUE is
    # absent from the set. UNKNOWN is kept distinct from TRUE per the actual
    # CHECK semantics. nil means the expression could not be parsed.
    def self.possible_values_when_column_null(expression, column_name)
      tokens = tokenize(expression.to_s)
      return nil if tokens.empty?

      parser = Parser.new(tokens, column_name)
      ast = parser.parse_or
      return nil if !parser.consumed?

      possible_values(ast)
    rescue ParseError
      nil
    end

    def self.provably_rejects_null?(expression, column_name)
      values = possible_values_when_column_null(expression, column_name)
      !values.nil? && !values.include?(TRUE)
    end

    # True when the column's name appears as an identifier anywhere in the
    # expression. Words inside string literals are ignored by the tokenizer.
    def self.mentions_column?(expression, column_name)
      flatten_words(tokenize(expression.to_s)).any? do |identifier|
        matches_column?(identifier, column_name)
      end
    rescue ParseError
      false
    end

    def self.flatten_words(tokens)
      tokens.flat_map do |token|
        case token.kind
        when :group then flatten_words(token.value)
        when :word then [token.value]
        else []
        end
      end
    end

    # Truth tables for SQL three-valued logic.
    def self.negate(value)
      case value
      when TRUE then FALSE
      when FALSE then TRUE
      else UNKNOWN
      end
    end

    def self.conjoin(left, right)
      return FALSE if left == FALSE || right == FALSE
      return UNKNOWN if left == UNKNOWN || right == UNKNOWN
      TRUE
    end

    def self.disjoin(left, right)
      return TRUE if left == TRUE || right == TRUE
      return UNKNOWN if left == UNKNOWN || right == UNKNOWN
      FALSE
    end

    def self.possible_values(node)
      kind, payload = node

      case kind
      when :leaf then payload
      when :not
        possible_values(payload).map { |value| negate(value) }.uniq
      when :and
        combine(possible_values(payload[0]), possible_values(payload[1])) do |left, right|
          conjoin(left, right)
        end
      when :or
        combine(possible_values(payload[0]), possible_values(payload[1])) do |left, right|
          disjoin(left, right)
        end
      end
    end

    def self.combine(left_values, right_values)
      left_values.product(right_values).map { |left, right| yield(left, right) }.uniq
    end

    def self.evaluate_leaf(tokens, column_name)
      return [TRUE] if null_predicate?(tokens, column_name, negated: false)
      return [FALSE] if null_predicate?(tokens, column_name, negated: true)

      # Unrecognized expressions are never evaluated. Assume the full range of
      # SQL truth values so that constraints we cannot prove are not mistaken
      # for a non-NULL guarantee; merely mentioning the column (e.g. inside
      # COALESCE) is not enough on its own.
      [TRUE, FALSE, UNKNOWN]
    end

    # Matches `column IS [NOT] NULL`, with or without quoting/schema
    # qualification.
    def self.null_predicate?(tokens, column_name, negated:)
      words = tokens.select { |token| token.kind == :word }.map(&:value)
      keywords = tokens.select { |token| token.kind == :keyword }.map(&:value)

      expected = negated ? %w[IS NOT NULL] : %w[IS NULL]
      keywords == expected &&
        words.length == 1 &&
        matches_column?(words.first, column_name)
    end

    def self.matches_column?(identifier, column_name)
      normalized = unquote(identifier).downcase
      normalized == column_name.downcase ||
        normalized.end_with?(".#{column_name.downcase}")
    end

    def self.unquote(identifier)
      identifier
        .sub(/\A"(.*)"\z/, '\1')
        .sub(/\A`(.*)`\z/, '\1')
        .sub(/\A\[(.*)\]\z/, '\1')
    end

    # Splits the raw SQL text into keywords, bare words and balanced
    # parenthesized groups. String literals are kept intact so that words
    # inside them are never mistaken for column names.
    def self.tokenize(expression)
      tokens = []
      index = 0

      while index < expression.length
        char = expression[index]

        if char =~ /\s/
          index += 1
        elsif char == "("
          group, index = read_group(expression, index)
          tokens << Token.new(:group, tokenize(group))
        elsif char == "'"
          literal, index = read_string_literal(expression, index)
          tokens << Token.new(:word, literal)
        elsif char == '"' || char == "`"
          identifier, index = read_quoted_identifier(expression, index, char)
          tokens << Token.new(:word, identifier)
        elsif char == "["
          identifier, index = read_bracket_identifier(expression, index)
          tokens << Token.new(:word, identifier)
        elsif char =~ /[A-Za-z0-9_.]/
          identifier = expression[index..].match(/\A[A-Za-z0-9_.]+/)[0]
          index += identifier.length
          add_word_or_keyword(tokens, identifier)
        else
          index += 1
        end
      end

      tokens
    end

    def self.add_word_or_keyword(tokens, identifier)
      if KEYWORDS.include?(identifier.upcase)
        tokens << Token.new(:keyword, identifier.upcase)
      else
        tokens << Token.new(:word, identifier)
      end
    end

    def self.read_group(expression, start)
      depth = 0
      index = start

      while index < expression.length
        depth += 1 if expression[index] == "("
        depth -= 1 if expression[index] == ")"
        index += 1
        break if depth.zero?
      end

      raise(ParseError, "unbalanced parentheses") if depth.nonzero?

      [expression[(start + 1)...(index - 1)], index]
    end

    def self.read_string_literal(expression, start)
      index = start + 1

      while index < expression.length
        if expression[index] == "'"
          if expression[index + 1] == "'"
            index += 2
          else
            index += 1
            break
          end
        else
          index += 1
        end
      end

      [expression[start...index], index]
    end

    def self.read_quoted_identifier(expression, start, quote)
      index = start + 1
      index += 1 while index < expression.length && expression[index] != quote
      raise(ParseError, "unbalanced quoted identifier") if index >= expression.length

      [expression[start..index], index + 1]
    end

    def self.read_bracket_identifier(expression, start)
      index = start + 1
      index += 1 while index < expression.length && expression[index] != "]"
      raise(ParseError, "unbalanced bracketed identifier") if index >= expression.length

      [expression[start..index], index + 1]
    end

    # Recursive-descent parser for the recognized boolean grammar. OR has the
    # lowest precedence, followed by AND and then NOT.
    class Parser
      def initialize(tokens, column_name)
        @tokens = tokens
        @position = 0
        @column_name = column_name
      end

      def consumed?
        @position == @tokens.length
      end

      def parse_or
        left = parse_and
        while keyword?("OR")
          advance
          left = [:or, [left, parse_and]]
        end
        left
      end

      def parse_and
        left = parse_not
        while keyword?("AND")
          advance
          left = [:and, [left, parse_not]]
        end
        left
      end

      def parse_not
        if prefix_not?
          advance
          [:not, parse_not]
        else
          parse_primary
        end
      end

      # `NOT` is a prefix operator except inside `IS NOT NULL`, where it
      # belongs to the predicate leaf.
      def prefix_not?
        keyword?("NOT") && !is_not_null_keyword?
      end

      def is_not_null_keyword?
        previous = @tokens[@position - 1]
        following = @tokens[@position + 1]
        previous && previous.kind == :keyword && previous.value == "IS" &&
          following && following.kind == :keyword && following.value == "NULL"
      end

      def parse_primary
        token = peek
        raise(ParseError, "unexpected end of expression") if token.nil?

        if token.kind == :group
          advance
          parse_group(token.value)
        else
          parse_leaf
        end
      end

      # Parentheses may wrap either another boolean expression or an opaque
      # scalar expression (e.g. a function call). Try the boolean grammar
      # first and fall back to treating the contents as a single leaf.
      def parse_group(inner_tokens)
        nested = Parser.new(inner_tokens, @column_name)
        ast = nested.parse_or
        raise(ParseError, "nested expression is not boolean") if !nested.consumed?
        ast
      rescue ParseError
        [:leaf, CheckConstraintProof.evaluate_leaf(inner_tokens, @column_name)]
      end

      def parse_leaf
        tokens = collect_leaf_tokens
        raise(ParseError, "empty expression") if tokens.empty?
        [:leaf, CheckConstraintProof.evaluate_leaf(tokens, @column_name)]
      end

      def collect_leaf_tokens
        tokens = []
        loop do
          token = peek
          break if token.nil?
          break if token.kind == :keyword &&
            (["AND", "OR"].include?(token.value) ||
              (token.value == "NOT" && prefix_not?))
          tokens << advance
        end
        tokens
      end

      def keyword?(value)
        token = peek
        token && token.kind == :keyword && token.value == value
      end

      def peek
        @tokens[@position]
      end

      def advance
        token = @tokens.fetch(@position)
        @position += 1
        token
      end
    end
  end
end
