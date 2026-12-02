require "dotenv/parser"

module Dotenv
  EXPORT_COMMAND = "export ".freeze

  class EnvTemplate
    def initialize(env_file)
      @env_file = env_file
    end

    def create_template
      File.open(@env_file, "r") do |env_file|
        template = render(env_file.read)
        File.open("#{@env_file}.template", "w") do |env_template|
          env_template.write(template)
        end
      end
    end

    private

    def render(content)
      normalized = content.gsub(/\r\n?/, "\n")
      lines = normalized.lines
      declarations = scan_declarations(normalized)
      output = []
      line_index = 0
      declaration_index = 0

      while line_index < lines.size
        declaration = declarations[declaration_index]

        if declaration && line_index == declaration[:start_line]
          output << placeholder_line(declaration)
          line_index = declaration[:end_line] + 1
          declaration_index += 1
        else
          line = lines[line_index]
          body = line.end_with?("\n") ? line[0...-1] : line
          output << body if preservable_line?(body)
          line_index += 1
        end
      end

      output.empty? ? "" : "#{output.join("\n")}\n"
    end

    def scan_declarations(content)
      declarations = []
      content.scan(Parser::LINE) do
        match = $LAST_MATCH_INFO
        key = match[:key]
        next unless key

        value_end = match.end(:value) || match.end(:key)
        declarations << {
          key: key,
          export: !match[:export].nil?,
          start_line: line_index_of(content, match.begin(:key)),
          end_line: line_index_of(content, value_end)
        }
      end
      declarations
    end

    def line_index_of(content, offset)
      content[0...offset].count("\n")
    end

    def placeholder_line(declaration)
      prefix = declaration[:export] ? EXPORT_COMMAND : ""
      "#{prefix}#{declaration[:key]}=#{declaration[:key]}"
    end

    def preservable_line?(line)
      stripped = line.strip
      stripped.empty? || stripped.start_with?("#")
    end
  end
end
