# frozen_string_literal: true

require 'maxmind/db/errors'

module MaxMind
  class DB
    # +Decoder+ decodes a {MaxMind DB}[https://maxmind.github.io/MaxMind-DB/]
    # data section.
    #
    # Typically you will interact with this class through a Reader rather than
    # directly.
    #
    # @!visibility private
    class Decoder
      # rubocop:disable Style/OptionalBooleanParameter, Metrics/ParameterLists

      # Create a +Decoder+.
      #
      # +io+ is the DB. It must provide +read+ and +getbyte+ methods. It must be
      # opened in binary mode.
      #
      # +pointer_base+ is the base number to use when decoding a pointer. It is
      # where the data section begins rather than the beginning of the file.
      # The specification states the formula in the `Data Section Separator'
      # section.
      #
      # +pointer_test+ is used for testing pointer code.
      #
      # +max_values+, +max_payload_bytes+, and +max_depth+ set the per-decode
      # limits described below and default to the constants there.
      def initialize(io, pointer_base = 0, pointer_test = false,
                     max_values: MAX_VALUES, max_payload_bytes: MAX_BYTES,
                     max_depth: MAX_DEPTH)
        @io = io
        @pointer_base = pointer_base
        @pointer_test = pointer_test
        @max_values = max_values
        @max_payload_bytes = max_payload_bytes
        @max_depth = max_depth
      end
      # rubocop:enable Style/OptionalBooleanParameter, Metrics/ParameterLists

      # Per-decode limits. The value and depth limits are the ones the MaxMind DB
      # specification recommends. The specification leaves the payload limit to
      # the reader, and 2 MiB matches libmaxminddb. +budget+ is a three-element
      # array, [values_remaining, depth, bytes_remaining], shared across the
      # recursion so every count survives it. It is call-local, which keeps the
      # decoder safe for concurrent reads.
      #
      # The value limit stops a pointer fan-out. It follows the specification's
      # flat rule: the root is one value, each array reserves one value per
      # element, and each map reserves two values per entry before iterating. A
      # pointer is not charged separately from the logical value at the root or
      # its position in a container. A re-decoded node drains the budget, and an
      # oversized declared size is rejected before the loop reads anything. The
      # largest real records decode a few hundred values.
      #
      # The byte limit stops payload amplification: a crafted database can point
      # many times at one large string or bytes value, so a bounded value count
      # still materializes gigabytes. Each string and bytes value, and each
      # variable-length integer, subtracts its own length before it is read, so a
      # re-decoded (fanned-out) target recharges its payload and an oversized
      # declared length is rejected before any bytes are copied. Fixed-width
      # scalars are not charged.
      #
      # The depth limit stops a pointer cycle or over-deep data before the stack
      # overflows.
      MAX_VALUES = 1 << 16
      private_constant :MAX_VALUES

      MAX_BYTES = 1 << 21
      private_constant :MAX_BYTES

      MAX_DEPTH = 512
      private_constant :MAX_DEPTH

      BUDGET_VALUES = 0
      BUDGET_DEPTH = 1
      BUDGET_BYTES = 2
      private_constant :BUDGET_VALUES, :BUDGET_DEPTH, :BUDGET_BYTES

      # JRuby can exhaust the stack before the depth limit is reached and raises
      # a Java StackOverflowError, which is not a SystemStackError. Catch both so
      # a pointer cycle always becomes an InvalidDatabaseError.
      STACK_ERRORS = if defined?(JRUBY_VERSION)
                       [SystemStackError, Java::JavaLang::StackOverflowError].freeze
                     else
                       [SystemStackError].freeze
                     end
      private_constant :STACK_ERRORS

      # The physical origin of a selected value. +record_offset+ is where the
      # value token starts in the data section, +value_offset+ is where the
      # actual value starts after following any pointers, and +pointers+ lists
      # every pointer hop used to reach it as [pointer_offset, target_offset].
      Source = Struct.new(
        :record_offset, :value_offset, :pointer_offset, :pointer_target,
        :pointers, :length, :type,
        keyword_init: true
      ) do
        def offset
          value_offset
        end

        def size
          length
        end

        def pointer
          pointer_offset
        end

        def target
          pointer_target
        end

        def [](key)
          case key
          when 0 then value_offset
          when 1 then length
          else to_h[key]
          end
        end

        def to_a
          [value_offset, length]
        end

        def to_h
          {
            record_offset: record_offset,
            value_offset: value_offset,
            pointer_offset: pointer_offset,
            pointer_target: pointer_target,
            pointers: pointers,
            length: length,
            type: type,
          }
        end
      end

      # One requested field. +found+ is false both for a missing path and a
      # failed read; +error+ distinguishes a failed read from a missing path.
      Selected = Struct.new(:path, :value, :found, :source, :error, keyword_init: true) do
        def found?
          found
        end

        def missing?
          !found && error.nil?
        end

        def failed?
          !error.nil?
        end

        def success?
          found?
        end

        alias raw value

        def offset
          source&.value_offset
        end

        def source_offset
          source&.record_offset
        end

        def pointer_offset
          source&.pointer_offset
        end

        def pointer_target
          source&.pointer_target
        end

        def to_h
          {
            path: path,
            value: value,
            found: found,
            source: source,
            error: error,
          }
        end
      end

      # The result of selecting several paths. It is a Hash containing the
      # selected part of the record, so it has the same shape as a partial
      # full decode. It also keeps every requested path in request order.
      class Selection < Hash
        attr_reader :paths, :entries, :errors

        def initialize(paths, entries, errors, record)
          super()
          update(record)
          @paths = paths.freeze
          @entries = entries.freeze
          @errors = errors.freeze
        end

        # An Integer indexes the per-request results. Any other key indexes the
        # selected record hash.
        def [](key)
          return @entries[key].value if key.is_a?(Integer)
          if key.is_a?(Array)
            entry = entry_for(key)
            return entry&.value
          end

          super
        end

        def fetch(key, *args, &block)
          if key.is_a?(Integer)
            entry = @entries.fetch(key, *args, &block)
            return entry.is_a?(Selected) ? entry.value : entry
          end
          if key.is_a?(Array)
            entry = entry_for(key)
            return entry.value if entry

            return args.first unless args.empty?
            return block.call(key) if block

            raise KeyError, "key not found: #{key.inspect}"
          end

          super
        end

        def key?(key)
          if key.is_a?(Array)
            entry = entry_for(key)
            return entry ? entry.found? : false
          end

          super
        end

        def values
          @entries.map(&:value)
        end

        alias selection_values values

        def values_at(*keys)
          if keys.all? { |key| key.is_a?(Integer) || key.is_a?(Array) }
            return keys.map { |key| self[key] }
          end

          super
        end

        def sources
          @entries.map(&:source)
        end

        def fields
          @entries
        end

        alias results entries

        def entry(index)
          @entries[index]
        end

        def request_count
          @entries.length
        end

        def each_entry(&block)
          @entries.each(&block)
        end

        def value_at(index)
          entry(index)&.value
        end

        def value_for(path)
          entry_for(path)&.value
        end

        def found_at(index)
          entry(index)&.found? || false
        end

        def missing_at(index)
          entry(index)&.missing? || false
        end

        def source_at(index)
          entry(index)&.source
        end

        def error_at(index)
          entry(index)&.error
        end

        def entry_for(path)
          @entries.reverse.find { |entry| entry.path == path }
        end

        def found?(path = nil)
          return @entries.any?(&:found?) if path.nil?

          entry = entry_for(path)
          entry ? entry.found? : false
        end

        def missing?(path = nil)
          return @entries.any?(&:missing?) if path.nil?

          entry = entry_for(path)
          entry ? entry.missing? : true
        end

        def failed?(path = nil)
          return @entries.any?(&:failed?) if path.nil?

          entry = entry_for(path)
          entry ? entry.failed? : false
        end

        def all_found?
          @entries.all?(&:found?)
        end

        def success?
          all_found? && @errors.empty?
        end

        def source(path)
          entry = entry_for(path)
          entry&.source
        end

        def error(path)
          entry = entry_for(path)
          entry&.error
        end

        def ==(other)
          return values == other if other.is_a?(Array)

          super
        end
      end

      # Tracks the last read so a selected field can report the exact range
      # that crossed the source boundary.
      class SelectionReader
        attr_reader :last_offset, :last_length

        def initialize(io)
          @io = io
        end

        def getbyte(offset)
          @last_offset = offset
          @last_length = 1
          @io.getbyte(offset)
        end

        def read(offset, size)
          @last_offset = offset
          @last_length = size
          @io.read(offset, size)
        end

        def size
          @io.size if @io.respond_to?(:size)
        end

        def reset
          @last_offset = nil
          @last_length = nil
        end
      end

      private

      # The limit checks are inlined at each call site so containers and
      # pointers do not add a helper call. Only the raise is factored out.
      def raise_depth_exceeded
        raise InvalidDatabaseError,
              'The MaxMind DB file\'s data section exceeds the maximum depth'
      end

      def raise_values_exceeded
        raise InvalidDatabaseError,
              'The MaxMind DB file\'s data section exceeds the maximum number of values'
      end

      # Each string, bytes, and variable-length integer decoder charges its size
      # against the payload budget inline, before the bytes are read, so an
      # oversized declared length is rejected before it is copied. Ruby integers
      # are arbitrary precision, so the subtraction cannot overflow.
      def raise_bytes_exceeded
        raise InvalidDatabaseError,
              'The MaxMind DB file\'s data section exceeds the maximum number of bytes'
      end

      def decode_array(size, offset, budget)
        raise_values_exceeded if (budget[BUDGET_VALUES] -= size) < 0
        raise_depth_exceeded if (budget[BUDGET_DEPTH] += 1) > @max_depth
        array = []
        size.times do
          value, offset = decode_with_budget(offset, budget)
          array << value
        end
        budget[BUDGET_DEPTH] -= 1
        [array, offset]
      end

      def decode_boolean(size, offset)
        [size != 0, offset]
      end

      def decode_bytes(size, offset, budget)
        raise_bytes_exceeded if (budget[BUDGET_BYTES] -= size) < 0
        [@io.read(offset, size), offset + size]
      end

      def decode_double(size, offset)
        verify_size(8, size)
        buf = @io.read(offset, 8)
        [buf.unpack1('G'), offset + 8]
      end

      def decode_float(size, offset)
        verify_size(4, size)
        buf = @io.read(offset, 4)
        [buf.unpack1('g'), offset + 4]
      end

      def verify_size(expected, actual)
        return if expected == actual

        raise_invalid_size
      end

      def raise_invalid_size
        raise InvalidDatabaseError,
              'The MaxMind DB file\'s data section contains bad data (unknown data type or corrupt data)'
      end

      def decode_int32(size, offset, budget)
        decode_int('l>', 4, size, offset, budget)
      end

      def decode_uint16(size, offset, budget)
        decode_int('n', 2, size, offset, budget)
      end

      def decode_uint32(size, offset, budget)
        decode_int('N', 4, size, offset, budget)
      end

      def decode_uint64(size, offset, budget)
        decode_int('Q>', 8, size, offset, budget)
      end

      def decode_int(type_code, type_size, size, offset, budget)
        raise_invalid_size if size > type_size
        return 0, offset if size == 0

        raise_bytes_exceeded if (budget[BUDGET_BYTES] -= size) < 0
        buf = @io.read(offset, size)
        buf = buf.rjust(type_size, "\x00") if size != type_size
        [buf.unpack1(type_code), offset + size]
      end

      def decode_uint128(size, offset, budget)
        raise_invalid_size if size > 16
        return 0, offset if size == 0

        raise_bytes_exceeded if (budget[BUDGET_BYTES] -= size) < 0
        buf = @io.read(offset, size)

        if size <= 8
          buf = buf.rjust(8, "\x00")
          return buf.unpack1('Q>'), offset + size
        end

        a_bytes = buf[0...-8].rjust(8, "\x00")
        b_bytes = buf[-8...buf.length]
        a = a_bytes.unpack1('Q>')
        b = b_bytes.unpack1('Q>')
        a <<= 64
        [a | b, offset + size]
      end

      def decode_map(size, offset, budget)
        # A map entry decodes a key and a value, so it costs two values.
        raise_values_exceeded if (budget[BUDGET_VALUES] -= size * 2) < 0
        raise_depth_exceeded if (budget[BUDGET_DEPTH] += 1) > @max_depth
        container = {}
        size.times do
          key, offset = decode_with_budget(offset, budget)
          value, offset = decode_with_budget(offset, budget)
          container[key] = value
        end
        budget[BUDGET_DEPTH] -= 1
        [container, offset]
      end

      def decode_pointer(size, offset)
        pointer_size = size >> 3

        # Build the pointer with integer arithmetic to avoid temporary strings
        # when combining control bits with the payload bytes.
        case pointer_size
        when 0
          new_offset = offset + 1
          pointer = ((size & 0x7) << 8) | @io.getbyte(offset)
        when 1
          new_offset = offset + 2
          pointer = ((size & 0x7) << 16) | @io.read(offset, 2).unpack1('n')
          pointer += 2048
        when 2
          new_offset = offset + 3
          buf = @io.read(offset, 3)
          pointer = ((size & 0x7) << 24) | (buf.getbyte(0) << 16) |
                    (buf.getbyte(1) << 8) | buf.getbyte(2)
          pointer += 526_336
        else
          new_offset = offset + 4
          pointer = @io.read(offset, 4).unpack1('N')
        end
        pointer += @pointer_base
        [pointer, new_offset]
      end

      def decode_utf8_string(size, offset, budget)
        raise_bytes_exceeded if (budget[BUDGET_BYTES] -= size) < 0
        new_offset = offset + size
        buf = @io.read(offset, size)
        buf.force_encoding(Encoding::UTF_8)
        # We could check it's valid UTF-8 with `valid_encoding?', but for
        # performance I do not.
        [buf, new_offset]
      end

      public

      # Decode a section of the data section starting at +offset+.
      #
      # +offset+ is the location of the data structure to decode.
      #
      # Returns an array where the first element is the decoded value and the
      # second is the offset after decoding it.
      #
      # When +selected_paths+, +fields+, or +paths+ is given, only those paths
      # are decoded and a Selection is returned instead of the full value.
      #
      # Throws an exception if there is an error.
      def decode(offset, selected_paths = nil, fields: nil, paths: nil,
                 path: nil, field: nil, select: nil, only: nil)
        if selected_paths
          normalized = normalize_decode_argument(selected_paths)
          return select_many(offset, normalized, raise_errors: normalized.one?)
        end

        requested = paths || fields || path || field || select || only
        return decode_selected(offset, requested) if requested

        # Bound the work per decode so a crafted database cannot exhaust CPU or
        # memory. +budget+ carries the remaining value count, the current depth,
        # and the remaining payload-byte allowance, and is call-local, which
        # keeps the decoder safe for concurrent reads. The root value is charged
        # here; containers charge their children. The depth limit catches a
        # pointer cycle on MRI. JRuby can exhaust the stack before the limit is
        # reached and raises a Java StackOverflowError, so catch that too and
        # report the same error.
        decode_with_budget(offset, [@max_values - 1, 0, @max_payload_bytes])
      rescue *STACK_ERRORS
        raise InvalidDatabaseError,
              'The MaxMind DB file\'s data section exceeds the maximum depth'
      end

      # Decode only the fields at +paths+ from the value at +offset+.
      #
      # +paths+ is a list of paths. A path is an array of map keys (String or
      # Symbol) and array indexes (Integer). A path may also be given as a
      # dot-separated String for a map-only path.
      #
      # The result has the same shape as the selected part of a full decode:
      # selecting <tt>['country', 'names', 'en']</tt> returns
      # <tt>{ 'country' => { 'names' => { 'en' => ... } } }</tt>. Results are
      # inserted in request order. A missing path is omitted; an empty value
      # that exists is retained. The Selection also exposes the per-request
      # entries, including whether a path was found and the physical source of
      # a value.
      #
      # Every path is followed independently, so data-section pointers use the
      # same rules as a full decode. Values that are not selected are stepped
      # over without reading their payload. When several paths are requested,
      # a bad field is reported in its entry without preventing the other
      # fields from being selected. A single requested path raises SelectionError.
      #
      # @return [Selection]
      def decode_selected(offset, selection = nil, raise_errors: nil,
                          fields: nil, paths: nil, path: nil, field: nil,
                          select: nil, only: nil)
        requested = selection || fields || paths || path || field || select || only
        raise ArgumentError, 'a field selection is required' if requested.nil?

        normalized = normalize_paths(requested)
        raise_errors = normalized.one? if raise_errors.nil?

        select_many(offset, normalized, raise_errors: raise_errors)
      rescue *STACK_ERRORS
        raise InvalidDatabaseError,
              'The MaxMind DB file\'s data section exceeds the maximum depth'
      end

      # Return the value at +path+, or +nil+ when the path is not present.
      # An empty value that exists is returned as its actual empty value (for
      # example +''+ for an empty String or bytes value).
      def decode_path(offset, selection = nil, path: nil, field: nil)
        requested = selection || path || field
        raise ArgumentError, 'a field path is required' if requested.nil?

        entry = select_path(offset, requested)
        entry.found? ? entry.value : nil
      rescue *STACK_ERRORS
        raise InvalidDatabaseError,
              'The MaxMind DB file\'s data section exceeds the maximum depth'
      end

      # Return the Selected entry for +path+, including whether it was found
      # and its source. A failed read raises SelectionError.
      def select_path(offset, selection = nil, path: nil, field: nil)
        requested = selection || path || field
        raise ArgumentError, 'a field path is required' if requested.nil?

        normalized = normalize_path(requested)
        result = select_many(offset, [normalized], raise_errors: true)

        result.entries.first
      rescue *STACK_ERRORS
        raise InvalidDatabaseError,
              'The MaxMind DB file\'s data section exceeds the maximum depth'
      end

      alias decode_fields decode_selected
      alias decode_paths decode_selected
      alias decode_field decode_path
      alias select_field decode_path
      alias select decode_selected
      alias select_fields decode_selected
      alias select_paths decode_selected
      alias project decode_selected
      alias project_fields decode_selected
      alias project_paths decode_selected
      alias read_fields decode_selected
      alias read_paths decode_selected
      alias read_selected decode_selected

      private

      def normalize_decode_argument(argument)
        if argument.is_a?(Hash) ||
           (argument.is_a?(Array) && argument.any? { |part| part.is_a?(Array) })
          normalize_paths(argument)
        else
          [normalize_path(argument)]
        end
      end

      def normalize_paths(paths)
        case paths
        when String, Symbol, Integer
          [normalize_path(paths)]
        when Array
          return [] if paths.empty?

          paths.map { |path| normalize_path(path) }
        when Hash
          normalize_selection_hash(paths)
        else
          raise ArgumentError, 'paths must be a path or an array of paths'
        end
      end

      def normalize_selection_hash(selection, prefix = [])
        selection.flat_map do |part, nested|
          key = part.is_a?(Symbol) ? part.to_s : part
          path = prefix + [key]

          if nested.is_a?(Hash)
            normalize_selection_hash(nested, path)
          elsif nested
            path
          else
            []
          end
        end
      end

      def normalize_path(path)
        case path
        when Array
          path.map { |part| part.is_a?(Symbol) ? part.to_s : part }
        when String
          path.split('.').map do |part|
            part.match?(/\A\d+\z/) ? part.to_i : part
          end
        when Symbol
          [path.to_s]
        when Integer
          [path]
        else
          raise ArgumentError, "invalid field path: #{path.inspect}"
        end
      end

      def select_many(offset, paths, raise_errors:)
        tracker = SelectionReader.new(@io)
        decoder = selection_decoder(tracker)
        entries = []
        errors = []

        paths.each do |path|
          tracker.reset
          begin
            entry, = decoder.send(
              :select_logical_entry,
              offset,
              path,
              [@max_values - 1, 0, @max_payload_bytes],
              [],
              path
            )
          rescue InvalidDatabaseError => e
            error = selection_error_for(path, e, tracker)
            entries << Selected.new(
              path: path,
              value: nil,
              found: false,
              source: nil,
              error: error
            )
            errors << error
            raise error if raise_errors
            next
          end

          entries << entry
        end

        record = selected_record(entries)
        Selection.new(paths, entries, errors, record)
      end

      def selection_decoder(io)
        self.class.new(
          io,
          @pointer_base,
          @pointer_test,
          max_values: @max_values,
          max_payload_bytes: @max_payload_bytes,
          max_depth: @max_depth
        )
      end

      def selection_error_for(path, error, tracker)
        offset = error.offset || tracker.last_offset
        length = error.length || tracker.last_length
        available = error.available
        boundary = tracker.size

        if boundary && offset
          available ||= [boundary - offset, 0].max
        end

        message = "The selected field #{path.inspect} could not be read"
        if offset && length
          message += ": offset #{offset}, length #{length}"
          message += ", available #{available}" unless available.nil?
          message += " (source boundary #{boundary})" if boundary
        end
        message += " [#{error.message}]" unless error.message.nil? || error.message.empty?

        SelectionError.new(
          message,
          path: path,
          offset: offset,
          length: length,
          available: available,
          reason: error,
          boundary: boundary
        )
      end

      def selected_record(entries)
        record = {}

        entries.each do |entry|
          next unless entry.found?

          if entry.path.empty?
            record.update(entry.value) if entry.value.is_a?(Hash)
            next
          end

          insert_selected_value(record, entry.path, entry.value)
        end

        record
      end

      def insert_selected_value(container, path, value)
        part = path[0]
        if path.length == 1
          container[part] = value
          return
        end

        child = if path[1].is_a?(Integer)
                  container[part].is_a?(Array) ? container[part] : []
                else
                  container[part].is_a?(Hash) ? container[part] : {}
                end
        container[part] = child
        insert_selected_value(child, path[1..], value)
      end

      def select_logical_entry(offset, path, budget, via, full_path)
        start = offset
        type, size, data_offset = read_type_and_size(offset)
        pointer_offset = nil
        pointer_target = nil
        after_pointer = nil

        if type == 1
          pointer_offset = start
          pointer_target, after_pointer = decode_pointer(size, data_offset)
          target_type, target_size, target_data_offset = read_type_and_size(pointer_target)
          if target_type == 1
            raise InvalidDatabaseError,
                  'The MaxMind DB file\'s data section contains bad data (pointer points to another pointer)'
          end
          type = target_type
          size = target_size
          data_offset = target_data_offset
          via = via + [[start, pointer_target]]
        end

        if path.empty?
          value, origin_next = decode_with_budget(start, budget)
          value_start = pointer_target || start
          actual_end = origin_next
          if pointer_target
            actual_end = estimated_value_end(type, size, data_offset)
          end
          length = actual_end && actual_end >= value_start ? actual_end - value_start : nil
          source = Source.new(
            record_offset: start,
            value_offset: value_start,
            pointer_offset: pointer_offset,
            pointer_target: pointer_target,
            pointers: via,
            length: length,
            type: type
          )
          entry = Selected.new(
            path: full_path,
            value: value,
            found: true,
            source: source,
            error: nil
          )
          return [entry, origin_next, actual_end, source]
        end

        pointer_depth = false
        if pointer_offset
          raise_depth_exceeded if (budget[BUDGET_DEPTH] += 1) > @max_depth
          pointer_depth = true
        end

        begin
          entry, origin_next, actual_end =
            case type
            when 7
              select_map(size, data_offset, path, budget, via, full_path)
            when 11
              select_array(size, data_offset, path, budget, via, full_path)
            else
              finish_missing_scalar(full_path, type, size, data_offset)
            end

          origin_next = after_pointer if pointer_offset
          entry.path = full_path
          [entry, origin_next, actual_end, entry.source]
        ensure
          budget[BUDGET_DEPTH] -= 1 if pointer_depth
        end
      end

      def select_map(size, data_offset, path, budget, via, full_path)
        raise_values_exceeded if (budget[BUDGET_VALUES] -= size * 2) < 0
        raise_depth_exceeded if (budget[BUDGET_DEPTH] += 1) > @max_depth

        first = path[0]
        rest = path[1..] || []
        last = nil
        map_end = data_offset

        size.times do
          key, key_end = decode_with_budget(map_end, budget)
          value_offset = key_end

          if key == first
            entry, origin_next, = select_logical_entry(
              value_offset,
              rest,
              budget,
              via,
              full_path
            )
            last = entry
            map_end = origin_next
            break
          else
            map_end = skip_value(value_offset, budget)
          end
        end

        budget[BUDGET_DEPTH] -= 1
        [last || missing_selected(full_path), map_end, map_end]
      end

      def select_array(size, data_offset, path, budget, via, full_path)
        raise_values_exceeded if (budget[BUDGET_VALUES] -= size) < 0
        raise_depth_exceeded if (budget[BUDGET_DEPTH] += 1) > @max_depth

        index = path[0]
        index = index.to_i if index.is_a?(String) && index.match?(/\A\d+\z/)
        rest = path[1..] || []
        last = nil
        array_end = data_offset

        size.times do |i|
          if index.is_a?(Integer) && i == index
            entry, origin_next, = select_logical_entry(
              array_end,
              rest,
              budget,
              via,
              full_path
            )
            last = entry
            array_end = origin_next
            break
          else
            array_end = skip_value(array_end, budget)
          end
        end

        budget[BUDGET_DEPTH] -= 1
        [last || missing_selected(full_path), array_end, array_end]
      end

      def finish_missing_scalar(full_path, type, size, data_offset)
        actual_end = scalar_end(type, size, data_offset)
        [missing_selected(full_path), actual_end, actual_end]
      end

      def missing_selected(path)
        Selected.new(path: path, value: nil, found: false, source: nil, error: nil)
      end

      def read_type_and_size(offset)
        ctrl_byte = @io.getbyte(offset)
        type_num = ctrl_byte >> 5
        new_offset = offset + 1
        type_num, new_offset = read_extended(new_offset) if type_num == 0
        size, new_offset = size_from_ctrl_byte(ctrl_byte, new_offset, type_num)
        [type_num, size, new_offset]
      end

      def skip_value(offset, budget)
        type_num, size, data_offset = read_type_and_size(offset)

        case type_num
        when 1
          _target, new_offset = decode_pointer(size, data_offset)
          new_offset
        when 2, 4
          data_offset + size
        when 5, 6, 8, 9, 10
          raise_invalid_size if size > integer_width(type_num)
          data_offset + size
        when 3
          verify_size(8, size)
          data_offset + 8
        when 15
          verify_size(4, size)
          data_offset + 4
        when 14
          data_offset
        when 7
          raise_values_exceeded if (budget[BUDGET_VALUES] -= size * 2) < 0
          raise_depth_exceeded if (budget[BUDGET_DEPTH] += 1) > @max_depth
          size.times do
            data_offset = skip_value(data_offset, budget)
            data_offset = skip_value(data_offset, budget)
          end
          budget[BUDGET_DEPTH] -= 1
          data_offset
        when 11
          raise_values_exceeded if (budget[BUDGET_VALUES] -= size) < 0
          raise_depth_exceeded if (budget[BUDGET_DEPTH] += 1) > @max_depth
          size.times { data_offset = skip_value(data_offset, budget) }
          budget[BUDGET_DEPTH] -= 1
          data_offset
        else
          raise InvalidDatabaseError,
                "The MaxMind DB file's data section contains bad data (unknown data type #{type_num})"
        end
      end

      def scalar_end(type_num, size, data_offset)
        case type_num
        when 2, 4
          data_offset + size
        when 5, 6, 8, 9, 10
          raise_invalid_size if size > integer_width(type_num)
          data_offset + size
        when 3
          verify_size(8, size)
          data_offset + 8
        when 15
          verify_size(4, size)
          data_offset + 4
        when 14
          data_offset
        when 7, 11
          raise InvalidDatabaseError, 'internal decoder error: container end requested'
        else
          raise InvalidDatabaseError,
                "The MaxMind DB file's data section contains bad data (unknown data type #{type_num})"
        end
      end

      def estimated_value_end(type_num, size, data_offset)
        return nil if type_num == 7 || type_num == 11

        scalar_end(type_num, size, data_offset)
      end

      def integer_width(type_num)
        case type_num
        when 5 then 2
        when 6, 8 then 4
        when 9 then 8
        when 10 then 16
        else 0
        end
      end

      # The dispatch below is one branch per data type, so the method's
      # cyclomatic complexity is above the cop's default. It is inlined here
      # for speed and the branches are uniform.
      # rubocop:disable-next Metrics/CyclomaticComplexity, Metrics/PerceivedComplexity
      def decode_with_budget(offset, budget)
        pointer_return_offset = nil
        new_offset = offset + 1
        ctrl_byte = @io.getbyte(offset)
        type_num = ctrl_byte >> 5
        type_num, new_offset = read_extended(new_offset) if type_num == 0

        size, new_offset = size_from_ctrl_byte(ctrl_byte, new_offset, type_num)
        if type_num == 1
          pointer, pointer_return_offset = decode_pointer(size, new_offset)
          return [pointer, pointer_return_offset] if @pointer_test

          # The root or containing collection already charged the logical value
          # at the pointer's position. Following it adds depth but no separate
          # value. Its target cannot be another pointer, and decoding the target
          # still reserves container children and charges payload bytes.
          raise_depth_exceeded if (budget[BUDGET_DEPTH] += 1) > @max_depth
          new_offset = pointer + 1
          ctrl_byte = @io.getbyte(pointer)
          type_num = ctrl_byte >> 5
          if type_num == 1
            raise InvalidDatabaseError,
                  'The MaxMind DB file\'s data section contains bad data (pointer points to another pointer)'
          end
          type_num, new_offset = read_extended(new_offset) if type_num == 0
          size, new_offset = size_from_ctrl_byte(ctrl_byte, new_offset, type_num)
        end

        # Direct case dispatch avoids looking the method up in a Hash and
        # calling it with send.
        result = case type_num
                 when 2 then decode_utf8_string(size, new_offset, budget)
                 when 3 then decode_double(size, new_offset)
                 when 4 then decode_bytes(size, new_offset, budget)
                 when 5 then decode_uint16(size, new_offset, budget)
                 when 6 then decode_uint32(size, new_offset, budget)
                 when 7 then decode_map(size, new_offset, budget)
                 when 8 then decode_int32(size, new_offset, budget)
                 when 9 then decode_uint64(size, new_offset, budget)
                 when 10 then decode_uint128(size, new_offset, budget)
                 when 11 then decode_array(size, new_offset, budget)
                 when 14 then decode_boolean(size, new_offset)
                 when 15 then decode_float(size, new_offset)
                 else
                   raise InvalidDatabaseError,
                         "The MaxMind DB file's data section contains bad data (unknown data type #{type_num})"
                 end
        return result unless pointer_return_offset

        budget[BUDGET_DEPTH] -= 1
        result[1] = pointer_return_offset
        result
      end

      def read_extended(offset)
        next_byte = @io.getbyte(offset)
        type_num = next_byte + 7
        if type_num < 7
          raise InvalidDatabaseError,
                "Something went horribly wrong in the decoder. An extended type resolved to a type number < 8 (#{type_num})"
        end
        [type_num, offset + 1]
      end

      def size_from_ctrl_byte(ctrl_byte, offset, type_num)
        size = ctrl_byte & 0x1f

        return size, offset if type_num == 1 || size < 29

        if size == 29
          size = 29 + @io.getbyte(offset)
          return size, offset + 1
        end

        if size == 30
          size_bytes = @io.read(offset, 2)
          size = 285 + size_bytes.unpack1('n')
          return size, offset + 2
        end

        size_bytes = "\x00".b << @io.read(offset, 3)
        size = 65_821 + size_bytes.unpack1('N')
        [size, offset + 3]
      end
    end
  end
end
