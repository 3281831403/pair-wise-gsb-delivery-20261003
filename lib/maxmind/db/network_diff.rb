# frozen_string_literal: true

require 'ipaddr'
require 'digest/sha2'

module MaxMind
  class DB
    # Diff compares two MaxMind DB search trees by their visible lookup
    # results. It walks the union of the two trees' real prefix boundaries, so
    # a wider leaf in one database can be split by a narrower leaf in the
    # other without enumerating individual addresses.
    #
    # A yielded Segment keeps both the old and new record and the real network
    # each record came from. It also says whether the records changed
    # (+data_changed?+) or only the tree partitioning changed
    # (+structure_changed?+).
    class Diff
      include Enumerable

      # Raised when a cursor was produced for different database versions.
      class VersionMismatchError < ArgumentError
      end

      # A single aligned interval from the comparison.
      class Segment < Array
        include Comparable

        attr_reader :start_int, :end_int, :prefix_length, :network,
                    :old_record, :new_record,
                    :old_prefix_length, :new_prefix_length,
                    :old_network, :new_network,
                    :old_version, :new_version,
                    :old_node, :new_node

        def initialize(diff, start_int, end_int, old_position, new_position)
          @diff = diff
          @start_int = start_int
          @end_int = end_int
          @old_position = old_position
          @new_position = new_position
          @old_record = old_position.record
          @new_record = new_position.record
          @start = diff.address_string(start_int)
          super([@start, @old_record, @new_record])
          @old_prefix_length = old_position.depth
          @new_prefix_length = new_position.depth
          @old_node = old_position.node
          @new_node = new_position.node
          @old_network = diff.prefix_string(old_position.start,
                                            old_position.depth)
          @new_network = diff.prefix_string(new_position.start,
                                            new_position.depth)
          @old_version = diff.left_version
          @new_version = diff.right_version
          @prefix_length = diff.range_prefix_length(start_int, end_int)
          @network = @prefix_length && diff.prefix_string(start_int,
                                                          @prefix_length)
        end

        attr_reader :start
        alias start_address start
        alias first start
        alias from start

        def last_address
          @last_address ||= @diff.address_string(@end_int - 1)
        end
        alias finish last_address
        alias range_end last_address
        alias to last_address

        def next_start
          return @next_start if defined?(@next_start)

          @next_start = if @end_int >= @diff.address_space_end
                          nil
                        else
                          @diff.address_string(@end_int)
                        end
        end
        alias stop next_start
        alias end_address next_start
        alias next_address next_start

        def old_data
          @old_record
        end
        alias old old_data
        alias old_value old_data
        alias before old_data
        alias left old_data

        def new_data
          @new_record
        end
        alias new new_data
        alias new_value new_data
        alias after new_data
        alias right new_data

        def old_source
          @old_network
        end
        alias old_prefix old_source

        def new_source
          @new_network
        end
        alias new_prefix new_source

        def data_changed?
          @data_changed = @old_record != @new_record unless defined?(@data_changed)
          @data_changed
        end
        alias data_change? data_changed?
        alias value_changed? data_changed?
        alias changed? data_changed?

        def partition_changed?
          @partition_changed = @old_prefix_length != @new_prefix_length unless defined?(@partition_changed)
          @partition_changed
        end
        alias leaf_changed? partition_changed?
        alias raw_structure_changed? partition_changed?

        def structure_changed?
          partition_changed? && !data_changed?
        end
        alias structure_change? structure_changed?
        alias structural? structure_changed?
        alias structural_changed? structure_changed?

        def only_structure?
          structure_changed? && !data_changed?
        end

        def any_change?
          data_changed? || partition_changed?
        end

        def same_data?
          !data_changed?
        end

        def both_unassigned?
          @old_record.nil? && @new_record.nil?
        end

        def old_assigned?
          !@old_record.nil?
        end

        def new_assigned?
          !@new_record.nil?
        end

        def source
          if both_unassigned?
            :none
          elsif !old_assigned?
            :new
          elsif !new_assigned?
            :old
          else
            :both
          end
        end

        def status
          if data_changed?
            :data
          elsif structure_changed?
            :structure
          else
            :same
          end
        end
        alias kind status
        alias change_type status
        alias type status

        def classification
          case status
          when :data
            :data_change
          when :structure
            :structure_change
          else
            :same
          end
        end

        def range
          start...next_start
        end

        def prefix
          @network
        end
        alias cidr prefix

        def tuple
          Array.new(self)
        end

        def to_h
          {
            start: start,
            last: last_address,
            next_start: next_start,
            network: @network,
            prefix_length: @prefix_length,
            old_record: @old_record,
            new_record: @new_record,
            old: @old_record,
            new: @new_record,
            old_network: @old_network,
            new_network: @new_network,
            old_prefix_length: @old_prefix_length,
            new_prefix_length: @new_prefix_length,
            status: status,
            classification: classification,
            source: source,
            old_assigned: old_assigned?,
            new_assigned: new_assigned?,
            data_changed: data_changed?,
            structure_changed: structure_changed?,
            partition_changed: partition_changed?,
            changed: data_changed?,
            structure: structure_changed?,
          }
        end

        def [](key)
          case key
          when Integer
            to_a[key]
          when :start, :start_address, :first, :from, :address
            start
          when :last_address, :finish, :range_end
            last_address
          when :end, :stop, :end_address, :next_start, :next_address
            next_start
          when :network, :cidr, :prefix
            @network
          when :prefix_length
            @prefix_length
          when :old, :old_record, :old_data, :before, :left
            @old_record
          when :new, :new_record, :new_data, :after, :right
            @new_record
          when :old_network, :old_source, :old_prefix
            @old_network
          when :new_network, :new_source, :new_prefix
            @new_network
          when :old_prefix_length
            @old_prefix_length
          when :new_prefix_length
            @new_prefix_length
          when :status, :kind, :change_type, :type
            status
          when :classification
            classification
          when :source
            source
          when :old_assigned, :old_assigned?
            old_assigned?
          when :new_assigned, :new_assigned?
            new_assigned?
          when :changed, :data_changed, :changed?
            data_changed?
          when :structure_changed, :structural, :structure_changed?
            structure_changed?
          when :partition_changed, :leaf_changed, :raw_structure_changed
            partition_changed?
          else
            key.is_a?(String) && key.respond_to?(:to_sym) ? self[key.to_sym] : nil
          end
        end

        def <=>(other)
          return nil unless other.respond_to?(:start_int)

          @start_int <=> other.start_int
        end

        def ==(other)
          return false unless other.respond_to?(:start_int)

          @start_int == other.start_int && @end_int == other.end_int &&
            @old_record == other.old_record && @new_record == other.new_record &&
            @old_prefix_length == other.old_prefix_length &&
            @new_prefix_length == other.new_prefix_length
        end
        alias eql? ==

        def hash
          [@start_int, @end_int, @old_record, @new_record,
           @old_prefix_length, @new_prefix_length].hash
        end

        def inspect
          "#<#{self.class.name} #{start}...#{last_address} " \
            "#{@old_record.inspect}/#{@new_record.inspect} " \
            "old=#{@old_network.inspect} new=#{@new_network.inspect} " \
            "status=#{status.inspect}>"
        end
      end

      # A resumable position after the last yielded interval. It contains the
      # next address, both versions compared, and the logical node positions
      # found in each version.
      class Cursor
        attr_reader :next_start_int, :old_position, :new_position,
                    :old_version, :new_version, :family,
                    :range_start_int, :range_end_int

        def initialize(next_start_int:, old_position:, new_position:,
                       old_version:, new_version:, family:,
                       range_start_int:, range_end_int:, finished:)
          @next_start_int = next_start_int
          @old_position = old_position
          @new_position = new_position
          @old_version = old_version
          @new_version = new_version
          @family = family
          @range_start_int = range_start_int
          @range_end_int = range_end_int
          @finished = finished
        end

        def finished?
          @finished
        end

        def next_address
          return nil if @finished || @next_start_int.nil?

          @next_address ||= Diff.address_string_for_bits(
            @next_start_int,
            @family == 6 ? 128 : 32,
          )
        end
        alias address next_address
        alias position next_address
        alias next_network next_address

        def old_node
          @old_position && @old_position[:node]
        end
        alias old_node_number old_node

        def new_node
          @new_position && @new_position[:node]
        end
        alias new_node_number new_node

        def old_start
          @old_position && @old_position[:start]
        end

        def new_start
          @new_position && @new_position[:start]
        end

        def to_s
          next_address.to_s
        end

        def to_h
          {
            next_address: next_address,
            next_start_int: @next_start_int,
            old_position: @old_position,
            new_position: @new_position,
            old_version: @old_version,
            new_version: @new_version,
            family: @family,
            range_start_int: @range_start_int,
            range_end_int: @range_end_int,
            finished: @finished,
          }
        end

        def [](key)
          case key
          when :next_address, :address, :position, :next_start
            next_address
          when :old_position
            @old_position
          when :new_position
            @new_position
          when :old_version
            @old_version
          when :new_version
            @new_version
          when :family
            @family
          when :finished, :finished?
            finished?
          else
            key.is_a?(String) && key.respond_to?(:to_sym) ? self[key.to_sym] : nil
          end
        end

        def inspect
          "#<#{self.class.name} next=#{next_address.inspect} " \
            "old=#{@old_position.inspect} new=#{@new_position.inspect} " \
            "finished=#{finished?}>"
        end
      end

      # Internal logical position in one search tree. Physical node numbers
      # are kept only to resume; they are never compared between databases.
      class Position
        attr_reader :reader, :bits, :node, :depth, :start

        def initialize(reader, bits, node, depth, start)
          @reader = reader
          @bits = bits
          @node = node
          @depth = depth
          @start = start
        end

        def self.root(reader, bits)
          node = bits == 128 ? 0 : reader.send(:start_node, bits)
          new(reader, bits, node, 0, 0)
        end

        def self.at(reader, bits, address)
          position = root(reader, bits)
          while position.internal? && position.depth < bits &&
                position.start < address
            position = position.child(
              (address >> (bits - position.depth - 1)) & 1,
            )
          end
          position
        end

        def self.from_cursor(reader, bits, saved)
          return at(reader, bits, saved) if saved.is_a?(Integer)
          return nil unless saved.is_a?(Hash)

          start = saved[:start] || saved['start']
          depth = saved[:depth] || saved['depth']
          node = saved[:node] || saved['node']
          return at(reader, bits, start) if start.nil? || depth.nil? || node.nil?

          new(reader, bits, node, depth, start)
        end

        def node_count
          @node_count ||= @reader.metadata.node_count
        end

        def internal?
          @node < node_count
        end

        def leaf?
          @node >= node_count
        end

        def empty?
          @node == node_count
        end

        def record
          return @record if defined?(@record)

          @record = if empty?
                      nil
                    elsif internal?
                      raise InvalidDatabaseError, 'Invalid node in search tree'
                    else
                      @reader.send(:resolve_data_pointer, @node)
                    end
        end

        def finish
          @start + (1 << (@bits - @depth))
        end

        def child(index)
          raise InvalidDatabaseError, 'Invalid node in search tree' unless internal?
          raise InvalidDatabaseError, 'Invalid node in search tree' if @depth >= @bits

          child_node = @reader.send(:read_node, @node, index)
          child_start = @start + (index << (@bits - @depth - 1))
          Position.new(@reader, @bits, child_node, @depth + 1, child_start)
        end

        def children
          [child(0), child(1)]
        end

        def to_cursor
          { node: @node, depth: @depth, start: @start }
        end
      end

      FAMILY_NAMES = {
        4 => 4,
        6 => 6,
        ipv4: 4,
        ipv6: 6,
        af_inet: 4,
        af_inet6: 6,
        Socket::AF_INET => 4,
        Socket::AF_INET6 => 6,
      }.freeze
      private_constant :FAMILY_NAMES

      OPTION_ALIASES = {
        include_unchanged: %i[include_unchanged include_same include_equal all],
        include_unassigned: %i[include_unassigned include_empty include_nil],
      }.freeze
      private_constant :OPTION_ALIASES

      attr_reader :left, :right, :family, :last_segment,
                  :left_version, :right_version

      def initialize(left, right, options = nil, **keywords)
        raise ArgumentError, 'left database must be a MaxMind::DB' unless left.is_a?(DB)
        raise ArgumentError, 'right database must be a MaxMind::DB' unless right.is_a?(DB)

        @left = left
        @right = right
        if options && !options.respond_to?(:each_pair)
          key = options.is_a?(Range) ? :range : :cursor
          keywords = keywords.merge(key => options)
          options = nil
        end
        options = normalize_options(options, keywords)
        @requested_family = normalize_family(
          option(options, :family, :ip_version, :address_family),
        )
        @family = choose_family(@requested_family)
        @bits = @family == 6 ? 128 : 32
        @address_space_end = 1 << @bits
        @include_unchanged = option(options, *OPTION_ALIASES[:include_unchanged])
        @include_unassigned = option(options, *OPTION_ALIASES[:include_unassigned])
        @left_version = version_for(left)
        @right_version = version_for(right)
        @range_start, @range_end = range_from_options(options)
        @resume_input = option(options, :cursor, :resume, :resume_from,
                               :after, :after_network, :start_after)
        unless @resume_input
          start = option(options, :start)
          @resume_input = start if start.is_a?(Cursor) || start.is_a?(Segment)
        end
        apply_cursor(@resume_input) if @resume_input
        @cursor = nil
        @last_segment = nil
      end

      # Yield each aligned Segment in address order. Without a block this
      # returns an Enumerator. The Enumerator still updates +cursor+, so
      # stopping after any yielded item leaves a resume point after it.
      def each(resume = nil, &block)
        return enum_for(:each, resume) unless block

        state = resume_state(resume)
        if state[:finished]
          @cursor = finished_cursor
          return self
        end

        lower = state[:lower]
        upper = @range_end
        emitted = false
        walk(state[:old_position], state[:new_position], lower, upper) do |segment|
          emitted = true
          @last_segment = segment
          @cursor = cursor_after(segment.end_int)
          block.call(segment)
        end
        @cursor = cursor_after(@range_end) unless emitted
        self
      end

      def resume(cursor = nil)
        Diff.new(
          @left,
          @right,
          cursor: cursor || @cursor,
          family: @family,
        )
      end

      def each_from(cursor = nil, &block)
        resumed = resume(cursor)
        block ? resumed.each(&block) : resumed.each
      end

      def each_change(resume = nil, &block)
        each(resume, &block)
      end

      def cursor
        return @cursor if @cursor
        return finished_cursor if @range_start >= @range_end

        cursor_after(@range_start)
      end

      def segments
        to_a
      end
      alias changes segments
      alias results segments
      alias entries segments

      def data_changes
        select(&:data_changed?)
      end
      alias changed_segments data_changes

      def structure_changes
        select(&:structure_changed?)
      end
      alias structural_changes structure_changes

      def unchanged
        select { |segment| !segment.any_change? }
      end

      def to_h
        {
          changes: segments,
          data_changes: data_changes,
          structure_changes: structure_changes,
          cursor: cursor,
        }
      end

      def empty?
        each.first.nil?
      end

      def [](key)
        to_a[key]
      end

      def at(key)
        to_a.at(key)
      end

      def last
        to_a.last
      end

      def size
        each.count
      end
      alias length size

      def inspect
        "#<#{self.class.name} family=#{@family} " \
          "left=#{@left.metadata.database_type.inspect} " \
          "right=#{@right.metadata.database_type.inspect}>"
      end

      # @!visibility private
      def address_space_end
        @address_space_end
      end

      # @!visibility private
      def address_string(value)
        self.class.address_string_for_bits(value, @bits)
      end

      # @!visibility private
      def prefix_string(start, prefix_length)
        "#{address_string(start)}/#{prefix_length}"
      end

      # @!visibility private
      def range_prefix_length(start, finish)
        length = finish - start
        return nil if length <= 0

        prefix_length = length.bit_length - 1
        return nil unless (1 << prefix_length) == length
        return nil unless (start & (length - 1)).zero?

        @bits - prefix_length
      end

      class << self
        def address_string_for_bits(value, bits)
          family = bits == 128 ? Socket::AF_INET6 : Socket::AF_INET
          IPAddr.new(value, family).to_s
        end

        def compare(left, right, options = nil, **keywords)
          new(left, right, options, **keywords)
        end
        alias diff compare
        alias network_diff compare
        alias compare_networks compare
        alias preview compare
      end

      private

      def normalize_options(options, keywords)
        normalized = {}
        [options, keywords].each do |source|
          next unless source
          raise ArgumentError, 'options must be a Hash' unless source.respond_to?(:each_pair)

          source.each_pair { |key, value| normalized[key.to_sym] = value }
        end
        normalized
      end

      def option(options, *names)
        names.each do |name|
          return options[name] if options.key?(name)
        end
        nil
      end

      def flag(options, *names)
        names.each do |name|
          return true if options.key?(name) && options[name]
        end
        false
      end

      def normalize_family(value)
        return nil if value.nil?

        normalized = value.is_a?(String) ? value.downcase.to_sym : value
        return 4 if normalized == :'4'
        return 6 if normalized == :'6'

        FAMILY_NAMES[normalized] || (FAMILY_NAMES.key?(value) ? FAMILY_NAMES[value] : nil)
      end

      def choose_family(requested)
        if requested == 6
          unless @left.metadata.ip_version == 6 && @right.metadata.ip_version == 6
            raise ArgumentError, 'IPv6 comparison requires two IPv6 databases'
          end
          return 6
        end
        return 4 if requested == 4

        if @left.metadata.ip_version == @right.metadata.ip_version &&
           [4, 6].include?(@left.metadata.ip_version)
          @left.metadata.ip_version
        else
          4
        end
      end

      def version_for(reader)
        metadata = reader.metadata
        {
          database_type: metadata.database_type,
          build_epoch: metadata.build_epoch,
          node_count: metadata.node_count,
          record_size: metadata.record_size,
          ip_version: metadata.ip_version,
          file_size: reader.instance_variable_get(:@size),
          content_sha256: buffered_content_digest(reader),
        }.freeze
      end

      def buffered_content_digest(reader)
        io = reader.instance_variable_get(:@io)
        return nil unless io

        buffer = io.instance_variable_get(:@buf)
        buffer && Digest::SHA256.hexdigest(buffer)
      end

      def range_from_options(options)
        range = option(options, :range)
        if range.is_a?(Range)
          first = parse_address(range.begin)
          last = range.end
          exclusive = range.exclude_end?
          finish = parse_address(last)
          finish += 1 unless exclusive
          return [first, finish]
        end

        from = option(options, :from, :start_address, :lower)
        if from.nil?
          start = option(options, :start)
          from = start unless start.is_a?(Cursor) || start.is_a?(Segment)
        end
        to = option(options, :to, :through, :last)
        until_value = option(options, :until, :end, :stop, :upper)

        first = from.nil? ? 0 : parse_address(from)
        finish = if until_value
                   parse_address(until_value)
                 elsif to
                   parse_address(to) + 1
                 else
                   @address_space_end
                 end
        [first, [finish, @address_space_end].min]
      end

      def parse_address(value)
        return value if value.is_a?(Integer)

        if value.is_a?(IPAddr)
          return value.to_i
        end

        address = value.to_s
        address = address.split('/', 2).first
        IPAddr.new(address).to_i
      rescue ArgumentError
        raise ArgumentError, "invalid address: #{value.inspect}"
      end

      def apply_cursor(value)
        case value
        when Cursor
          apply_cursor_object(value)
        when Segment
          start = value.next_start
          @range_start = value.start_int
          @range_end = @address_space_end
          @resume_address = start && parse_address(start)
        when Hash
          apply_cursor_hash(normalize_options(value, {}))
        else
          @range_start = parse_address(value)
          @resume_address = @range_start
        end
      end

      def apply_cursor_object(cursor)
        if cursor.family != @family
          raise ArgumentError, 'cursor belongs to a different address family'
        end
        if cursor.old_version && cursor.old_version != @left_version
          raise VersionMismatchError, 'cursor was not created from this left database version'
        end
        if cursor.new_version && cursor.new_version != @right_version
          raise VersionMismatchError, 'cursor was not created from this right database version'
        end

        @range_start = cursor.range_start_int
        @range_end = cursor.range_end_int || @address_space_end
        @resume_address = cursor.next_start_int
        @resume_old_position = cursor.old_position
        @resume_new_position = cursor.new_position
        @cursor_finished = cursor.finished?
      end

      def apply_cursor_hash(options)
        family = normalize_family(options[:family])
        if family && family != @family
          raise ArgumentError, 'cursor belongs to a different address family'
        end
        old_version = deep_symbolize_keys(options[:old_version])
        new_version = deep_symbolize_keys(options[:new_version])
        if old_version && old_version != @left_version
          raise VersionMismatchError, 'cursor was not created from this left database version'
        end
        if new_version && new_version != @right_version
          raise VersionMismatchError, 'cursor was not created from this right database version'
        end

        @range_start = options[:range_start_int] || 0
        @range_end = options[:range_end_int] || @address_space_end
        @resume_address = options[:next_start_int] ||
                          parse_address(options[:next_address] || options[:address] || options[:position])
        @resume_old_position = options[:old_position]
        @resume_new_position = options[:new_position]
        @cursor_finished = options[:finished]
      end

      def deep_symbolize_keys(value)
        case value
        when Hash
          value.each_with_object({}) do |(key, item), result|
            normalized_key = key.respond_to?(:to_sym) ? key.to_sym : key
            result[normalized_key] = deep_symbolize_keys(item)
          end
        when Array
          value.map { |item| deep_symbolize_keys(item) }
        else
          value
        end
      end

      def resume_state(resume)
        value = resume || @resume_input
        if value && !value.equal?(@resume_input)
          @resume_address = nil
          @resume_old_position = nil
          @resume_new_position = nil
          @cursor_finished = false
          @range_start, @range_end = range_from_options({})
          apply_cursor(value)
          @resume_input = value
        end
        return { finished: true } if @cursor_finished

        lower = @resume_address
        unless lower
          lower = @range_start
          return { finished: true } if lower >= @range_end
        end
        return { finished: true } if lower >= @range_end

        old_position = position_from_cursor(@left, @resume_old_position, lower)
        new_position = position_from_cursor(@right, @resume_new_position, lower)
        {
          finished: false,
          lower: lower,
          old_position: old_position,
          new_position: new_position,
        }
      end

      def position_from_cursor(reader, saved, address)
        return Position.from_cursor(reader, @bits, saved) if saved

        Position.at(reader, @bits, address)
      end

      def walk(old_position, new_position, lower, upper, &block)
        start = [old_position.start, new_position.start, lower].max
        finish = [old_position.finish, new_position.finish, upper].min
        return if start >= finish

        if old_position.leaf? && new_position.leaf?
          segment = Segment.new(self, start, finish, old_position, new_position)
          block.call(segment) if emit?(segment)
        elsif old_position.leaf?
          new_position.children.each do |child|
            next unless overlaps_range?(child, start, finish)

            walk(old_position, child, start, finish, &block)
          end
        elsif new_position.leaf?
          old_position.children.each do |child|
            next unless overlaps_range?(child, start, finish)

            walk(child, new_position, start, finish, &block)
          end
        else
          walk_internal(old_position, new_position, start, finish, &block)
        end
      end

      def walk_internal(old_position, new_position, start, finish, &block)
        if old_position.start == new_position.start &&
           old_position.finish == new_position.finish
          old_position.children.zip(new_position.children).each do |old_child, new_child|
            next unless overlaps_range?(old_child, start, finish) &&
                        overlaps_range?(new_child, start, finish)

            walk(old_child, new_child, start, finish, &block)
          end
        elsif old_position.start <= new_position.start &&
              old_position.finish >= new_position.finish
          old_position.children.each do |child|
            next unless intersects?(child, new_position)

            walk(child, new_position, start, finish, &block)
          end
        elsif new_position.start <= old_position.start &&
              new_position.finish >= old_position.finish
          new_position.children.each do |child|
            next unless intersects?(child, old_position)

            walk(old_position, child, start, finish, &block)
          end
        else
          # Two CIDR blocks containing the same address are always nested.
          # This branch protects against malformed tree nodes while keeping
          # the walk finite.
          raise InvalidDatabaseError, 'Invalid search tree overlap'
        end
      end

      def overlaps_range?(position, start, finish)
        position.start < finish && position.finish > start
      end

      def intersects?(position, other)
        position.start < other.finish && position.finish > other.start
      end

      def emit?(segment)
        return true if @include_unchanged
        return true if segment.data_changed?
        return true if segment.structure_changed?
        return true if @include_unassigned && segment.both_unassigned?

        false
      end

      def cursor_after(next_start)
        if next_start >= @range_end || next_start >= @address_space_end
          return finished_cursor
        end

        old_position = Position.at(@left, @bits, next_start).to_cursor
        new_position = Position.at(@right, @bits, next_start).to_cursor
        Cursor.new(
          next_start_int: next_start,
          old_position: old_position,
          new_position: new_position,
          old_version: @left_version,
          new_version: @right_version,
          family: @family,
          range_start_int: @range_start,
          range_end_int: @range_end,
          finished: false,
        )
      end

      def finished_cursor
        Cursor.new(
          next_start_int: nil,
          old_position: nil,
          new_position: nil,
          old_version: @left_version,
          new_version: @right_version,
          family: @family,
          range_start_int: @range_start,
          range_end_int: @range_end,
          finished: true,
        )
      end
    end

    # Return a resumable comparison of this database with +other+.
    #
    # Options include :family/:ip_version (4 or 6), :cursor/:resume (a Cursor,
    # a next address, or a hash returned by Cursor#to_h), :from/:start and
    # :to/:until, :include_unchanged, and :include_unassigned.
    #
    # @return [MaxMind::DB::Diff]
    def diff(other, options = nil, **keywords)
      Diff.new(self, other, options, **keywords)
    end
    alias compare diff
    alias diff_with diff
    alias compare_with diff
    alias network_diff diff
    alias diff_networks diff
    alias compare_networks diff
    alias network_changes diff
    alias changes_against diff
    alias preview diff
    alias preview_changes diff

    def each_diff(other, options = nil, **keywords, &block)
      diff = self.diff(other, options, **keywords)
      block ? diff.each(&block) : diff.each
    end

    class << self
      def diff(left, right, options = nil, **keywords)
        Diff.new(left, right, options, **keywords)
      end
      alias compare diff
    end

    Diff::Change = Diff::Segment
    Diff::Result = Diff::Segment
    Diff::Range = Diff::Segment
    Diff::Difference = Diff::Segment
    Difference = Diff
    Comparison = Diff
    DiffResult = Diff
    NetworkDiff = Diff
  end
end
