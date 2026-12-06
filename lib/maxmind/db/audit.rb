# frozen_string_literal: true

module MaxMind
  class DB
    # Read-only provenance audit for a decoded MaxMind DB data value.
    #
    # A normal decode only keeps the Ruby value (for example the integer `7`).
    # Several different binary encodings decode to the same Ruby value, so the
    # audit links each logical field back to the binary type the generator
    # actually wrote, the exact byte ranges those bytes occupy, and the
    # pointer chain used to reach a shared physical value.
    #
    # The audit is a second, independent decode of the same byte source. It
    # never mutates the reader, the byte buffer, or the values returned by
    # {DB#get}; running it with different field selections only changes which
    # fields the report presents.
    #
    # @!visibility private
    module Audit
      # MaxMind data type numbers as named by the specification. Type `1` is
      # a pointer; the extended type byte maps to numbers starting at 8.
      TYPE_NAMES = {
        1 => 'pointer',
        2 => 'utf8_string',
        3 => 'double',
        4 => 'bytes',
        5 => 'uint16',
        6 => 'uint32',
        7 => 'map',
        8 => 'int32',
        9 => 'uint64',
        10 => 'uint128',
        11 => 'array',
        14 => 'boolean',
        15 => 'float',
      }.freeze

      # Nominal fixed widths in bytes for the scalar integer/float types. The
      # wire `size` may be smaller for variable-width integers, so the report
      # keeps both this width and the actual payload range.
      TYPE_WIDTHS = {
        'uint16' => 2,
        'uint32' => 4,
        'int32' => 4,
        'uint64' => 8,
        'uint128' => 16,
        'float' => 4,
        'double' => 8,
      }.freeze

      # One traced decode item. The decoder fills the provenance attributes as
      # it parses; the trace owns the parent/child structure and logical paths.
      #
      # @!visibility private
      class Node
        attr_reader :id, :parent_id, :role, :logical_key, :index
        attr_accessor :start, :end_offset, :type_name, :type_code, :size,
                      :header_end, :value, :pointer_info, :definition_info,
                      :path, :children

        def initialize(id, parent_id, start, role, logical_key, index)
          @id = id
          @parent_id = parent_id
          @start = start
          @role = role
          @logical_key = logical_key
          @index = index
          @children = []
          @path = []
        end

        def pointer?
          !@pointer_info.nil?
        end

        def container?
          %w[map array].include?(@type_name)
        end

        # Offset of the physical definition this logical field reads. A direct
        # value is defined at its own control byte; a pointer is defined at the
        # resolved target it points to.
        def physical_start
          pointer? ? @pointer_info[:target_offset] : @start
        end

        def payload_range
          return nil if container? || @header_end.nil?

          [@header_end, @end_offset]
        end

        def payload_length
          range = payload_range
          range ? range[1] - range[0] : nil
        end

        def pointer_hash
          return nil unless @pointer_info

          @pointer_info.transform_keys(&:to_s)
        end

        def definition_hash
          return nil unless @definition_info

          @definition_info.transform_keys(&:to_s)
        end
      end

      # Collects the parallel provenance tree while a traced decode runs.
      #
      # @!visibility private
      class Trace
        attr_reader :nodes, :pointer_base

        def initialize(pointer_base:)
          @pointer_base = pointer_base
          @nodes = []
          @by_id = {}
          @stack = []
          @seq = 0
        end

        def begin_node(start, role:, logical_key: nil, index: nil)
          @seq += 1
          node = Node.new(@seq, @stack.last, start, role, logical_key, index)
          @nodes << node
          @by_id[node.id] = node
          if node.parent_id
            parent = @by_id[node.parent_id]
            parent.children << node
          end
          @stack << node.id
          node
        end

        def complete_direct(node, value:, end_offset:, type_num:, size:, header_end:)
          node.value = value
          node.end_offset = end_offset
          node.type_code = type_num
          node.type_name = type_name_for(type_num)
          node.size = size
          node.header_end = header_end
          pop(node)
        end

        def note_pointer(node, site_end:, size_code:, pointer_size_class:,
                         wire_target:, target_offset:)
          node.pointer_info = {
            site_offset: node.start,
            site_end: site_end,
            reference_range: [node.start, site_end],
            size_code: size_code,
            pointer_size_class: pointer_size_class,
            encoded_target: wire_target,
            target_offset: target_offset,
          }
        end

        def complete_pointer(node, value:, target_end:, target_type_num:,
                            target_size:, target_header_end:, target_start:)
          node.value = value
          node.end_offset = node.pointer_info[:site_end]
          # The control byte carries the pointer type and the high pointer bits
          # (where applicable); the following bytes are the pointer value.
          node.header_end = node.start + 1
          node.type_code = 1
          node.type_name = TYPE_NAMES[1]
          node.size = node.pointer_info[:size_code]
          node.definition_info = {
            start: target_start,
            end: target_end,
            type_code: target_type_num,
            type_name: type_name_for(target_type_num),
            size: target_size,
            payload_start: target_header_end,
            payload_end: target_end,
          }
          pop(node)
        end

        def resolve_paths!
          @nodes.each { |node| node.path = path_for(node) }
        end

        def root_node
          @nodes.find { |node| node.role == :root }
        end

        # The logical fields of the decoded root value. For a root map or array
        # these are its value children in source order; for a scalar or a root
        # pointer the root node itself is the single field.
        def root_value_nodes
          root = root_node
          return [] unless root

          return [root] unless root.container?

          root.children.select do |child|
            child.role == :map_value || child.role == :array_element
          end
        end

        def value_nodes
          @nodes.select do |node|
            node.role == :root || node.role == :map_value ||
              node.role == :array_element
          end
        end

        def pointer_nodes
          @nodes.select(&:pointer?)
        end

        private

        def type_name_for(type_num)
          TYPE_NAMES.fetch(type_num) { "unknown_#{type_num}" }
        end

        def pop(node)
          @stack.pop if @stack.last == node.id
        end

        def path_for(node)
          segments = []
          current = node
          while current&.parent_id
            parent = @by_id[current.parent_id]
            case current.role
            when :map_value then segments << current.logical_key.to_s
            when :array_element then segments << current.index
            end
            current = parent
          end
          segments.reverse
        end
      end
    end

    # One explained logical field in an {AuditReport}.
    #
    # The entry is a frozen snapshot of the evidence gathered during the audit
    # decode. Offsets are coordinates into the byte source the decoder read
    # (buffer offsets for a standalone {Decoder}, file offsets for {DB}).
    class AuditEntry
      # @param node [Audit::Node]
      def initialize(node)
        @node = node
        @path = node.path.dup
        @path_string = @path.map(&:to_s).join('.')
        @shared_with = []
      end

      # Logical path from the decoded root, e.g. `['a']` or `['map', 'en']`.
      attr_reader :path

      # Dot-joined logical path used as a stable report key.
      attr_reader :path_string

      # The decoded Ruby value, equal to what the ordinary decode returns.
      def value
        @node.value
      end

      # Original binary type encoded at this field's own byte position, as a
      # symbol (`:uint16`, `:uint32`, `:pointer`, ...). For a pointer field
      # this is `:pointer`; use {#resolved_type} for the target type.
      def type
        @node.type_name&.to_sym
      end
      alias type_symbol type

      # Original binary type name as encoded at this field's position.
      def type_name
        @node.type_name
      end

      # MaxMind type number from the control byte.
      def type_code
        @node.type_code
      end

      # Declared size from the control byte: payload byte count for scalars,
      # entry/element count for containers, and the pointer size code for
      # pointers.
      def size
        @node.size
      end

      # Offset of this field's own first byte (its control byte). For a pointer
      # field this is the reference site, not the target definition.
      def start_offset
        @node.start
      end

      # Alias for {#start_offset}.
      def offset
        @node.start
      end

      # Offset one past this field's own encoded bytes. For a pointer field
      # this is one past the pointer encoding.
      def end_offset
        @node.end_offset
      end

      # Half-open `[start_offset, end_offset]` range of the field's own bytes.
      def range
        [@node.start, @node.end_offset]
      end

      # Half-open range of the bytes after the header (scalar payload or the
      # first child's control byte for containers).
      def payload_range
        @node.payload_range
      end

      # Number of payload bytes read for a scalar, or `nil` for a container.
      def payload_length
        @node.payload_length
      end

      # Nominal fixed width in bytes of the scalar type (`2` for uint16,
      # `4` for uint32/int32/float, ...), or `nil` for variable/container
      # types.
      def type_width
        Audit::TYPE_WIDTHS[@node.type_name]
      end

      # Pointer evidence for a pointer field: reference range, pointer width
      # class, the data-relative target encoded in the pointer, and the
      # resolved target offset. `nil` for direct fields.
      def pointer
        @node.pointer_hash
      end

      # Provenance of the value a pointer resolves to: target byte range and
      # its actual encoded type. `nil` for direct fields.
      def definition
        @node.definition_hash
      end

      # Type of the physical value this field ultimately reads after following
      # any pointer.
      def resolved_type
        definition ? definition['type_name'].to_sym : type
      end
      alias resolved_type_symbol resolved_type

      # Type name of the physical value this field ultimately reads.
      def resolved_type_name
        definition ? definition['type_name'] : type_name
      end

      # Offset of the physical definition this field shares. Equal to
      # {#start_offset} for a direct field and to the pointer target offset
      # for a pointer field.
      def physical_offset
        @node.physical_start
      end

      # Path strings of other top-level fields sharing the same physical
      # definition offset.
      attr_accessor :shared_with

      # Access evidence by name, accepting string or symbol keys.
      # rubocop:disable Metrics/CyclomaticComplexity, Metrics/PerceivedComplexity
      def [](key)
        case key.to_s
        when 'path' then path
        when 'path_string' then path_string
        when 'value' then value
        when 'type' then type_name
        when 'type_symbol' then type
        when 'type_name' then type_name
        when 'type_code' then type_code
        when 'size' then size
        when 'start_offset', 'offset', 'start' then start_offset
        when 'end_offset', 'end' then end_offset
        when 'range' then range
        when 'payload_range' then payload_range
        when 'payload_length' then payload_length
        when 'type_width', 'width' then type_width
        when 'pointer' then pointer
        when 'definition' then definition
        when 'resolved_type' then resolved_type_name
        when 'resolved_type_symbol' then resolved_type
        when 'physical_offset' then physical_offset
        when 'shared_with' then shared_with
        else nil
        end
      end
      # rubocop:enable Metrics/CyclomaticComplexity, Metrics/PerceivedComplexity

      # A JSON-safe plain hash of the entry's evidence.
      def to_h
        {
          'path' => path,
          'path_string' => path_string,
          'value' => value,
          'type' => type_name,
          'type_code' => type_code,
          'size' => size,
          'start_offset' => start_offset,
          'end_offset' => end_offset,
          'range' => range,
          'payload_range' => payload_range,
          'payload_length' => payload_length,
          'type_width' => type_width,
          'pointer' => pointer,
          'definition' => definition,
          'resolved_type' => resolved_type_name,
          'physical_offset' => physical_offset,
          'shared_with' => shared_with,
        }
      end

      def inspect
        format('#<MaxMind::DB::AuditEntry %s type=%s range=%s value=%p>',
               path_string.empty? ? '$root' : path_string,
               type_name, range.inspect, value)
      end
    end

    # A field that could not be fully explained, with a real byte location
    # anchoring the reason.
    class AuditIssue
      attr_reader :code, :message, :path, :offset, :end_offset

      # @param code [Symbol] machine-readable reason, e.g. `:field_not_found`.
      # @param message [String] human-readable explanation.
      # @param path [Array<String, Integer>] requested logical path.
      # @param location [Hash] `:offset` and `:end_offset` of the nearest
      #   real encoded container or field.
      def initialize(code, message, path, location = {})
        @code = code
        @message = message
        @path = path
        @offset = location[:offset]
        @end_offset = location[:end_offset]
      end

      def to_h
        {
          'code' => code.to_s,
          'message' => message,
          'path' => path,
          'offset' => offset,
          'end_offset' => end_offset,
        }
      end

      def inspect
        format('#<MaxMind::DB::AuditIssue %s path=%s at=%s>',
               code, path.inspect, offset.inspect)
      end
    end

    # The read-only result of an audit decode.
    #
    # Obtain one from {DB#audit} or {Decoder#audit}. The report is a stable
    # snapshot: repeated reads of the same report return the same evidence,
    # and each repeated pointer site keeps its own source location.
    class AuditReport
      include Enumerable

      attr_reader :issues, :shared_groups, :pointer_sites, :pointer_base,
                  :entries, :all_entries, :top_entries

      alias shared_physical_values shared_groups
      alias top_level_fields top_entries
      alias all_fields all_entries

      # @!visibility private
      def initialize(trace, fields = nil)
        @pointer_base = trace.pointer_base
        trace.resolve_paths!
        @trace = trace
        @issues = []
        @entry_by_node = {}

        @all_entries = trace.value_nodes.map { |node| entry_for(node) }
        @top_entries = trace.root_value_nodes.map { |node| entry_for(node) }
        build_sharing
        @pointer_sites = trace.pointer_nodes.map { |node| pointer_site_summary(node) }
        @entries = select_entries(normalize_fields(fields))
      end

      # Alias for {#entries}; the presented fields as an array.
      alias fields entries

      # Alias for {#entries}.
      alias records entries

      # Iterate over the presented entries.
      def each(&block)
        return enum_for(:each) unless block

        @entries.each(&block)
      end

      # Look up a field by its top-level name (`report['a']`), a symbol, or a
      # full path array (`report[['map', 'en']]`). Report-level keys such as
      # `'shared_physical_values'` are also accepted for hash-style access.
      def [](key)
        path = coerce_path(key)
        entry = find_entry(path)
        return entry if entry

        report_section(key)
      end

      # Alias for {#[]}.
      def field(key)
        self[key]
      end

      # Dot access to a top-level field: `report.a` returns its {AuditEntry}.
      def method_missing(name, *args)
        key = name.to_s
        if args.empty? && top_level_key?(key)
          self[key]
        else
          super
        end
      end

      def respond_to_missing?(name, include_private = false)
        top_level_key?(name.to_s) || super
      end

      # Original encoded type name at `path`, e.g. `'uint16'`; a pointer
      # field reports `'pointer'`.
      def type_of(path)
        entry = self[path]
        entry&.type_name
      end

      # Concrete physical type name after following any pointer at `path`.
      def resolved_type_of(path)
        entry = self[path]
        entry&.resolved_type_name
      end

      # Path-string => original type name for the presented entries.
      def types
        @entries.each_with_object({}) do |entry, hash|
          hash[entry.path_string] = entry.type_name
        end
      end

      # A nested provenance tree mirroring the decode, including map key nodes
      # and container structure.
      def tree
        root = @trace.root_node
        root ? tree_node_hash(root) : nil
      end

      # JSON-safe plain representation of the whole report.
      def to_h
        {
          'pointer_base' => @pointer_base,
          'fields' => @entries.map(&:to_h),
          'top_level_fields' => @top_entries.map(&:to_h),
          'all_fields' => @all_entries.map(&:to_h),
          'shared_physical_values' => @shared_groups,
          'pointer_sites' => @pointer_sites,
          'issues' => @issues.map(&:to_h),
        }
      end

      # Serialize the report as JSON. The json library is loaded on demand so
      # the reader itself keeps its zero-runtime-dependency load path.
      def to_json(*args)
        require 'json'
        JSON.generate(to_h, *args)
      end

      # A compact human-readable rendering of the audit evidence.
      def to_s
        lines = ["MaxMind DB audit report (byte coordinate base #{@pointer_base})"]
        @top_entries.each do |entry|
          location = "#{entry.start_offset}..#{entry.end_offset}"
          line = format('  %-12s path=%-12s type=%-10s bytes=%s value=%p',
                        entry.path_string.empty? ? '$root' : entry.path_string,
                        entry.path_string.empty? ? '$' : "/#{entry.path.join('/')}",
                        entry.type_name, location, entry.value)
          if entry.pointer
            pointer = entry.pointer
            definition = entry.definition || {}
            line << format('  pointer_ref=%s..%s -> definition=%s..%s (%s)',
                           pointer['site_offset'], pointer['site_end'],
                           definition['start'], definition['end'],
                           definition['type_name'])
          end
          lines << line
          next if entry.shared_with.empty?

          lines << "      shared physical value at offset #{entry.physical_offset} " \
                   "with: #{entry.shared_with.join(', ')}"
        end
        @shared_groups.each do |group|
          lines << "  shared physical offset #{group['physical_offset']} " \
                   "(#{group['type']}): #{group['fields'].join(', ')}"
        end
        @issues.each do |issue|
          at = issue.offset ? " at byte #{issue.offset}..#{issue.end_offset}" : ''
          lines << "  issue #{issue.code}: #{issue.message}#{at}"
        end
        lines.join("\n")
      end

      def inspect
        format('#<MaxMind::DB::AuditReport fields=%d shared_groups=%d issues=%d>',
               @entries.length, @shared_groups.length, @issues.length)
      end

      private

      def top_level_key?(key)
        @top_entries.any? do |entry|
          entry.path_string == key || entry.path == [key]
        end
      end

      def report_section(key)
        case key.to_s
        when 'fields', 'entries', 'records' then @entries
        when 'top_level_fields', 'top_entries' then @top_entries
        when 'all_fields', 'all_entries' then @all_entries
        when 'shared_physical_values', 'shared_groups' then @shared_groups
        when 'pointer_sites' then @pointer_sites
        when 'issues' then @issues
        when 'pointer_base' then @pointer_base
        when 'tree' then tree
        when 'types' then types
        else nil
        end
      end

      def entry_for(node)
        @entry_by_node[node.id] ||= AuditEntry.new(node)
      end

      def find_entry(path)
        @all_entries.find do |entry|
          entry.path.map(&:to_s) == path.map(&:to_s)
        end
      end

      def coerce_path(key)
        return key.map(&:to_s) if key.is_a?(Array)

        [key.to_s]
      end

      def normalize_fields(fields)
        return nil if fields.nil?

        Array(fields).map do |spec|
          case spec
          when Array then spec.map(&:to_s)
          when String, Symbol then [spec.to_s]
          else
            raise ArgumentError,
                  'audit fields must be field names (String/Symbol) or path Arrays'
          end
        end
      end

      def select_entries(requested)
        return @top_entries.dup if requested.nil?

        selected = []
        requested.each do |path|
          entry = find_entry(path)
          if entry
            selected << entry unless selected.include?(entry)
          else
            @issues << missing_path_issue(path)
          end
        end
        selected
      end

      def missing_path_issue(path)
        container = @trace.root_node
        traversed = []
        path.each do |segment|
          child = value_child_named(container, segment)
          if child.nil?
            if traversed.empty?
              return AuditIssue.new(
                :field_not_found,
                "No root field #{path.inspect} in the decoded record",
                path, node_location(container)
              )
            end
            return AuditIssue.new(
              :field_not_found,
              "No field #{segment.inspect} under #{traversed.inspect}",
              path, node_location(container)
            )
          end
          traversed << segment
          container = child
          if path.index(segment) < path.length - 1 && !container.container?
            return AuditIssue.new(
              :path_through_scalar,
              "Path #{path.inspect} continues through #{container.type_name} " \
              "at byte #{container.start}",
              path, node_location(container)
            )
          end
        end
        AuditIssue.new(:field_not_found, "Field #{path.inspect} not explained",
                        path, node_location(container))
      end

      def value_child_named(node, segment)
        return nil unless node

        node.children.find do |child|
          (child.role == :map_value && child.logical_key.to_s == segment) ||
            (child.role == :array_element && child.index.to_s == segment)
        end
      end

      def node_location(node)
        return {} unless node

        { offset: node.start, end_offset: node.end_offset }
      end

      def build_sharing
        groups = @top_entries.group_by(&:physical_offset)
        @shared_groups = groups.values.filter_map do |entries|
          next if entries.length < 2

          paths = entries.map(&:path_string)
          entries.each { |entry| entry.shared_with = paths - [entry.path_string] }
          {
            'physical_offset' => entries.first.physical_offset,
            'type' => entries.first.resolved_type_name,
            'fields' => paths,
          }
        end
      end

      def pointer_site_summary(node)
        info = node.pointer_hash
        {
          'path' => node.path,
          'site_offset' => info['site_offset'],
          'site_end' => info['site_end'],
          'reference_range' => info['reference_range'],
          'pointer_size_class' => info['pointer_size_class'],
          'encoded_target' => info['encoded_target'],
          'target_offset' => info['target_offset'],
          'target_range' => node.definition_info ? [node.definition_info[:start],
                                                     node.definition_info[:end]] : nil,
          'target_type' => node.definition_info ? node.definition_info[:type_name] : nil,
        }
      end

      def tree_node_hash(node)
        {
          'path' => node.path,
          'role' => node.role.to_s,
          'key' => node.logical_key,
          'index' => node.index,
          'type' => node.type_name,
          'type_code' => node.type_code,
          'size' => node.size,
          'start_offset' => node.start,
          'end_offset' => node.end_offset,
          'header_end' => node.header_end,
          'value' => node.value,
          'pointer' => node.pointer_hash,
          'definition' => node.definition_hash,
          'children' => node.children.map { |child| tree_node_hash(child) },
        }
      end
    end
  end
end
