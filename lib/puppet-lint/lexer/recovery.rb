# Internal: Find complete top-level declarations that can be checked even when
# an unrelated declaration cannot be tokenised.
class PuppetLint::Lexer::Recovery
  DECLARATION_KEYWORDS = %w[class define node function].freeze
  RESOURCE_KEYWORDS = Set.new(
    PuppetLint::Lexer::KEYWORDS.keys - %w[class]
  ).freeze

  Declaration = Struct.new(:start, :finish, :line, :column, keyword_init: true)

  attr_reader :code

  def initialize(code)
    @code = code
    @protected_ranges = protected_ranges
  end

  # Internal: Return complete declarations that begin at the start of a line
  # and are outside comments, quoted strings and heredocs.
  def declarations
    result = []
    last_finish = 0

    line_starts.each do |line_start|
      next if line_start < last_finish
      next if protected?(line_start)

      line = code[line_start..].split(PuppetLint::Lexer::LINE_END_RE, 2).first || ''
      indent = line[/\A[ \t]*/].size
      start = line_start + indent
      next if protected?(start)

      opening_brace = declaration_opening_brace(line, indent)
      next if opening_brace.nil?

      opening_offset = line_start + opening_brace
      next if protected?(opening_offset)

      closing_offset = matching_brace(opening_offset)
      next if closing_offset.nil?

      finish = closing_offset + 1
      line_no, column = line_and_column(start)
      result << Declaration.new(start: start, finish: finish, line: line_no, column: column)
      last_finish = finish
    end

    result
  end

  private

  def line_starts
    result = [0]
    code.to_enum(:scan, PuppetLint::Lexer::LINE_END_RE).each do
      result << Regexp.last_match.end(0)
    end
    result
  end

  def line_and_column(offset)
    prefix = code[0...offset]
    lines = prefix.split(PuppetLint::Lexer::LINE_END_RE, -1)
    lines = [''] if lines.empty?
    [lines.length, (lines.last || '').size + 1]
  end

  def declaration_opening_brace(line, indent)
    keyword_match = line.match(%r{\A[ \t]*(?:#{DECLARATION_KEYWORDS.join('|')})\s+[^\{;]+?\{})
    return keyword_match.end(0) - 1 if keyword_match

    resource_match = line.match(%r{\A[ \t]*([A-Za-z_][-\w:]*(?:::[A-Za-z0-9_][-\w]*)*)\s*\{})
    return nil if resource_match.nil?

    resource_name = resource_match[1]
    return nil if RESOURCE_KEYWORDS.include?(resource_name)

    indent + resource_match[0].index('{')
  end

  def matching_brace(opening_offset)
    depth = 0
    offset = opening_offset

    while offset < code.length
      if (range = protected_range_at(offset))
        offset = range[1]
        next
      end

      case code[offset]
      when '{'
        depth += 1
      when '}'
        depth -= 1
        return offset if depth.zero?
      end

      offset += 1
    end

    nil
  end

  def protected?(offset)
    !protected_range_at(offset).nil?
  end

  def protected_range_at(offset)
    index = @protected_ranges.bsearch_index { |range| range[0] > offset }
    return nil if index.nil? && @protected_ranges.empty?

    index = @protected_ranges.length if index.nil?
    candidate = index.zero? ? nil : @protected_ranges[index - 1]
    candidate if candidate && candidate[1] > offset
  end

  def protected_ranges
    ranges = []
    offset = 0

    while offset < code.length
      case code[offset]
      when '#'
        finish = line_finish(offset)
        ranges << [offset, finish]
        offset = finish
      when '/'
        if code[offset, 2] == '//'
          finish = line_finish(offset)
          ranges << [offset, finish]
          offset = finish
        elsif code[offset, 2] == '/*'
          finish = code.index('*/', offset + 2)
          finish = finish.nil? ? code.length : finish + 2
          ranges << [offset, finish]
          offset = finish
        else
          offset += 1
        end
      when "'", '"'
        finish = quoted_string_finish(offset)
        ranges << [offset, finish]
        offset = finish
      when '@'
        if code[offset, 2] == '@('
          finish = heredoc_finish(offset)
          ranges << [offset, finish]
          offset = finish
        else
          offset += 1
        end
      else
        offset += 1
      end
    end

    ranges
  end

  def line_finish(offset)
    finish = code.index(PuppetLint::Lexer::LINE_END_RE, offset)
    finish.nil? ? code.length : finish
  end

  def quoted_string_finish(opening_offset)
    quote = code[opening_offset]
    offset = opening_offset + 1
    escaped = false

    while offset < code.length
      character = code[offset]
      if escaped
        escaped = false
      elsif character == '\\'
        escaped = true
      elsif character == quote
        return offset + 1
      end
      offset += 1
    end

    code.length
  end

  def heredoc_finish(opening_offset)
    close_offset = code.index(')', opening_offset + 2)
    return code.length if close_offset.nil?

    tag = code[(opening_offset + 2)...close_offset]
    heredoc_name = tag[%r{\A"?(.+?)"?(:.+?)?#{PuppetLint::Lexer::WHITESPACE_RE}*(/.*)?\Z}o, 1]
    return code.length if heredoc_name.nil?

    line_end_match = code.match(PuppetLint::Lexer::LINE_END_RE, close_offset)
    return code.length if line_end_match.nil?

    body_start = line_end_match.end(0)
    end_pattern = %r{^\|?\s*-?\s*#{Regexp.escape(heredoc_name)}$}
    position = body_start
    code[body_start..].each_line do |line|
      return position + line.length if line.chomp.match(end_pattern)

      position += line.length
    end

    code.length
  end
end

# Internal: The result of tokenising a manifest with error recovery.
class PuppetLint::Lexer::RecoveryResult
  Region = Struct.new(:start, :finish, :line, :column, :tokens, :raw, keyword_init: true)

  attr_accessor :tokens, :regions, :errors, :complete

  def initialize(tokens: [], regions: [], errors: [], complete: false)
    @tokens = tokens
    @regions = regions
    @errors = errors
    @complete = complete
  end

  def partial?
    !complete
  end

  def recovered?
    partial? && !regions.empty?
  end
end
