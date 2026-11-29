if RUBY_VERSION >= "4.0"
  require "cgi/escape"
else
  require "cgi/util"
end

module Down
  module Utils
    module_function

    # Retrieves potential filename from the "Content-Disposition" header.
    #: (_ToS content_disposition) -> String?
    def filename_from_content_disposition(content_disposition)
      content_disposition = content_disposition.to_s
      params = parse_content_disposition(content_disposition)

      filename = filename_from_extended_value(params["filename*"])

      if filename.nil?
        plain_filename = params["filename"]
        filename = restore_encoding(plain_filename, content_disposition.encoding) if plain_filename
      end

      filename unless filename.nil? || filename.empty?
    end

    # Reinterprets a binary string in the given encoding (UTF-8 when the
    # header has no encoding), keeping it binary when its bytes aren't valid
    # in that encoding.
    #: (String value, Encoding encoding) -> String
    def restore_encoding(value, encoding)
      encoding = Encoding::UTF_8 unless encoding.ascii_compatible?
      encoding = Encoding::UTF_8 if encoding == Encoding::BINARY

      decoded = value.dup.force_encoding(encoding)
      decoded.valid_encoding? ? decoded : value
    end

    # Parses the parameters of the "Content-Disposition" header into a hash.
    # Values are returned as binary strings, so that headers with invalid
    # bytes don't raise when split.
    #: (String header) -> Hash[String, String]
    def parse_content_disposition(header)
      params = {} #: Hash[String, String]

      split_content_disposition_params(header).each do |param|
        name, separator, value = param.partition("=")
        next if separator.empty?

        name = name.strip.downcase
        next if name.empty?

        params[name] = unquote_header_value(value.strip)
      end

      params
    end

    # Splits the "Content-Disposition" header into parameters, ignoring
    # semicolons inside quoted strings.
    #: (String header) -> Array[String]
    def split_content_disposition_params(header)
      params = [] #: Array[String]
      param = String.new(encoding: Encoding::BINARY)
      quoted = false
      escaped = false

      header.each_byte do |byte|
        if escaped
          param << byte
          escaped = false
        elsif quoted && byte == 92 # "\\"
          param << byte
          escaped = true
        elsif byte == 34 # '"'
          param << byte
          quoted = !quoted
        elsif byte == 59 && !quoted # ";"
          params << param
          param = String.new(encoding: Encoding::BINARY)
        else
          param << byte
        end
      end

      params << param
      params
    end

    # Removes surrounding quotes and resolves backslash escapes in the given
    # parameter value.
    #: (String value) -> String
    def unquote_header_value(value)
      match = /\A"((?:\\.|[^"\\])*)"\z/m.match(value)

      match ? match[1].to_s.gsub(/\\(.)/m, '\1') : value
    end

    # Decodes a filename from an RFC 5987 extended parameter value, returning
    # nil if the charset is unsupported, a percent escape is malformed, or the
    # result isn't valid UTF-8.
    #: (String? value) -> String?
    def filename_from_extended_value(value)
      return nil if value.nil?

      charset, _language, encoded = value.split("'", 3)
      return nil if charset.nil?
      return nil if encoded.nil? || encoded.empty?
      return nil unless charset.match?(/\Autf-?8\z/i)

      decoded = percent_decode(encoded)
      return nil if decoded.nil?
      return nil if decoded.empty?

      filename = decoded.force_encoding(Encoding::UTF_8)
      filename if filename.valid_encoding?
    end

    # Percent-decodes the given string as binary data, returning nil when a
    # percent escape is malformed. Unlike CGI.unescape, it leaves "+" alone.
    #: (String value) -> String?
    def percent_decode(value)
      decoded = String.new(encoding: Encoding::BINARY)
      parts = value.split("%", -1)

      decoded << parts.shift.to_s

      parts.each do |part|
        hex = part.byteslice(0, 2).to_s
        return nil unless hex.match?(/\A[0-9A-Fa-f]{2}\z/)

        decoded << hex.to_i(16)

        remainder = part.byteslice(2, part.bytesize)
        decoded << remainder if remainder
      end

      decoded
    end

    # Retrieves potential filename from the URL path.
    #: (String path) -> String?
    def filename_from_path(path)
      filename = path.split("/").last
      CGI.unescape(filename) if filename
    end
  end
end
