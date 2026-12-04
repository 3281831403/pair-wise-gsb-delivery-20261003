module PgSlice
  module Helpers
    SQL_FORMAT = {
      day: "YYYYMMDD",
      month: "YYYYMM",
      year: "YYYY"
    }

    protected

    # output

    def log(message = nil)
      error message
    end

    def log_sql(message = nil)
      say message
    end

    def abort(message)
      raise Thor::Error, message
    end

    # database connection

    def connection
      @connection ||= begin
        url = options[:url] || ENV["PGSLICE_URL"]
        abort "Set PGSLICE_URL or use the --url option" unless url

        uri = URI.parse(url)
        params = CGI.parse(uri.query.to_s)
        # remove schema
        @schema = Array(params.delete("schema") || "public")[0]
        uri.query = params.any? ? URI.encode_www_form(params) : nil

        ENV["PGCONNECT_TIMEOUT"] ||= "3"
        conn = PG::Connection.new(uri.to_s)
        conn.set_notice_processor do |message|
          say message
        end
        @server_version_num = conn.exec("SHOW server_version_num")[0]["server_version_num"].to_i
        if @server_version_num < 130000
          abort "This version of pgslice requires Postgres 13+"
        end
        conn
      end
    rescue PG::ConnectionBad => e
      abort e.message
    rescue URI::InvalidURIError
      abort "Invalid url"
    end

    def schema
      connection # ensure called first
      @schema
    end

    def execute(query, params = [])
      connection.exec_params(query, params).to_a
    end

    def run_queries(queries)
      connection.transaction do
        execute("SET LOCAL client_min_messages TO warning") unless options[:dry_run]
        log_sql "BEGIN;"
        log_sql
        run_queries_without_transaction(queries)
        log_sql "COMMIT;"
      end
    end

    def run_query(query)
      log_sql query
      unless options[:dry_run]
        begin
          execute(query)
        rescue PG::ServerError => e
          abort "#{e.class.name}: #{e.message}"
        end
      end
      log_sql
    end

    def run_queries_without_transaction(queries)
      queries.each do |query|
        run_query(query)
      end
    end

    def server_version_num
      connection # ensure called first
      @server_version_num
    end

    # helpers

    def sql_date(time, cast, add_cast = true)
      if cast == "timestamptz"
        fmt = "%Y-%m-%d %H:%M:%S UTC"
      else
        fmt = "%Y-%m-%d"
      end
      str = quote(time.strftime(fmt))
      if add_cast
        case cast
        when "date", "timestamptz"
          "#{str}::#{cast}"
        else
          abort "Invalid cast"
        end
      else
        str
      end
    end

    def name_format(period)
      case period.to_sym
      when :day
        "%Y%m%d"
      when :month
        "%Y%m"
      else
        "%Y"
      end
    end

    def partition_date(partition, name_format)
      DateTime.strptime(partition.name.split("_").last, name_format)
    end

    def round_date(date, period)
      date = date.to_date
      case period.to_sym
      when :day
        date
      when :month
        Date.new(date.year, date.month)
      else
        Date.new(date.year)
      end
    end

    def assert_table(table)
      abort "Table not found: #{table}" unless table.exists?
    end

    def assert_no_table(table)
      abort "Table already exists: #{table}" if table.exists?
    end

    def advance_date(date, period, count = 1)
      date = date.to_date
      case period.to_sym
      when :day
        date.next_day(count)
      when :month
        date.next_month(count)
      else
        date.next_year(count)
      end
    end

    def quote_ident(value)
      PG::Connection.quote_ident(value)
    end

    def quote(value)
      if value.is_a?(Numeric)
        value
      else
        connection.escape_literal(value)
      end
    end

    def quote_table(table)
      table.quote_table
    end

    def quote_no_schema(table)
      quote_ident(table.name)
    end

    def create_table(name)
      if name.include?(".")
        schema, name = name.split(".", 2)
      else
        schema = self.schema
      end
      Table.new(schema, name)
    end

    def make_index_def(index_def, table)
      index_def = index_def.delete_suffix(";")
      make_index_def_fast(index_def, table) || make_index_def_robust(index_def, table)
    end

    # Fast path for the common shape emitted by pg_get_indexdef:
    # CREATE [UNIQUE] INDEX [name] ON <relation> USING ...
    # A relation token without whitespace is unambiguous; anything more complex
    # (quoted names with spaces, predicates containing the words ON/USING) falls
    # through to the grammar-aware path.
    def make_index_def_fast(index_def, table)
      match = /\A(CREATE (?:UNIQUE )?INDEX )(?:(\S+) )?ON (\S+) USING (.*)\z/m.match(index_def)
      return unless match
      return if match[3].include?(" ")

      rebuilt = "#{match[1]}ON #{quote_table(table)} USING #{match[4]}"
      "#{rebuilt};"
    end

    # Grammar-aware rewrite that understands quoted identifiers, string
    # literals and parenthesised expressions. The target relation is changed
    # explicitly, while the key expression, INCLUDE list and WHERE predicate are
    # preserved byte for byte. The source index name is dropped so Postgres
    # assigns a fresh, non-conflicting name (the original unnamed intent).
    def make_index_def_robust(index_def, table)
      tokens = scan_index_def(index_def)
      create_token = tokens[0]
      index_token = tokens.find { |token| keyword?(token, "INDEX") }
      abort_index_def(index_def, table) unless create_token && keyword?(create_token, "CREATE") && index_token

      on_token = tokens.find { |token| keyword?(token, "ON") }
      abort_index_def(index_def, table) unless on_token

      # relation is the one or two (schema.table) tokens immediately after ON,
      # followed by USING (or ON for an expression-only index)
      first_rel = tokens[on_token[:index] + 1]
      second_rel = tokens[on_token[:index] + 2]
      if second_rel && second_rel[:type] == :punct && second_rel[:value] == "."
        relation_tokens = [first_rel, second_rel, tokens[on_token[:index] + 3]]
        following = tokens[on_token[:index] + 4]
      else
        relation_tokens = [first_rel]
        following = second_rel
      end
      abort_index_def(index_def, table) unless valid_relation_tokens?(relation_tokens) && following && (keyword?(following, "USING") || keyword?(following, "ON"))

      relation_start = relation_tokens.first[:start]
      relation_end = relation_tokens.last[:end]
      rebuilt = index_def.dup
      rebuilt[relation_start...relation_end] = quote_table(table)
      # everything between INDEX and ON is the source index name,
      # which is intentionally dropped so Postgres assigns a fresh name
      if on_token[:index] > index_token[:index] + 1
        # span "<space><name><space>" and leave a single space behind
        name_start = index_token[:end]
        name_end = on_token[:start] - 1
        rebuilt[name_start...name_end] = ""
      end
      "#{rebuilt};"
    end

    def keyword?(token, expected)
      token && token[:type] == :word && token[:value].upcase == expected
    end

    def valid_relation_tokens?(tokens)
      tokens.all? do |token|
        token && (token[:type] == :ident || token[:type] == :word || (token[:type] == :punct && token[:value] == "."))
      end
    end

    # Splits an index definition into words, quoted identifiers, string
    # literals and punctuation, tracking original offsets so surrounding text
    # (expressions, INCLUDE and WHERE) can be kept untouched.
    def scan_index_def(index_def)
      tokens = []
      scanner = StringScanner.new(index_def)
      until scanner.eos?
        start = scanner.pos
        if scanner.scan(/\s+/)
          next
        elsif (value = scanner.scan(/"(?:""|[^"])*"/))
          type = :ident
        elsif (value = scanner.scan(/'(?:''|[^'])*'/))
          type = :string
        elsif (value = scanner.scan(/[A-Za-z_][A-Za-z0-9_]*/))
          type = :word
        elsif (value = scanner.scan(/[().,]/))
          type = :punct
        elsif (value = scanner.scan(/\S+/))
          type = :other
        else
          break
        end
        tokens << { type: type, value: value, start: start, end: scanner.pos, index: tokens.length }
      end
      tokens
    end

    def abort_index_def(index_def, table)
      abort "Could not rewrite index definition for #{table}: #{index_def}"
    end

    def make_fk_def(fk_def, table)
      "ALTER TABLE #{quote_table(table)} ADD #{fk_def};"
    end

    def make_stat_def(stat_def, table)
      m = /ON (.+) FROM/.match(stat_def)
      # errors on duplicate names, but should be rare
      stat_name = "#{table}_#{m[1].split(", ").map { |v| v.gsub(/\W/i, "") }.join("_")}_stat"
      stat_def.sub(/ FROM \S+/, " FROM #{quote_table(table)}").sub(/ STATISTICS .+ ON /, " STATISTICS #{quote_ident(stat_name)} ON ") + ";"
    end
  end
end
