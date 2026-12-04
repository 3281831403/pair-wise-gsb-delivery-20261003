# -*- ruby encoding: utf-8 -*-

module Net
  class LDAP
    class Dataset < Hash
      ##
      # Raised when an LDIF line cannot be attached to a record or another
      # structural state violation is found.
      class ParseError < StandardError; end

      # One physical line returned by an input object that only implements
      # +gets+. Line numbers are counted from one and include blank lines.
      class PhysicalLine
        attr_reader :number, :raw, :text, :terminated

        def initialize(number, raw)
          @number = number
          @raw = raw
          @text = raw.to_s.chomp
          @terminated = raw.to_s.end_with?("\n")
        end

        def continuation?
          @text.start_with?(' ')
        end
      end

      FoldBreak = Struct.new(:offset, :line_number, keyword_init: true)

      AttributeOccurrence = Struct.new(
        :name, :value, :line_numbers, :fold_breaks, keyword_init: true
      )

      MetadataEvent = Struct.new(
        :kind, :value, :line_number, :line_numbers, keyword_init: true
      )

      CommentEvent = Struct.new(
        :text, :line_numbers, :position, keyword_init: true
      )

      ResumeCheckpoint = Struct.new(
        :resume_line, :record_start_line, :last_read_line, :next_line,
        :unterminated_line, :reason, keyword_init: true
      )

      ##
      # An LDIF record in physical file order. It is also a Hash compatible
      # with the old +Dataset+ attribute shape: +record[:description]+ is an
      # Array of decoded values and attribute names are lower-cased Symbols.
      class Record < Hash
        attr_reader :dn, :sequence, :start_line, :end_line,
                    :physical_line_numbers, :attribute_occurrences,
                    :complete, :terminated_by_blank, :pending_reason,
                    :checkpoint

        def initialize(dn:, sequence:, start_line:)
          super()
          @dn = dn
          @sequence = sequence
          @start_line = start_line
          @end_line = start_line
          @physical_line_numbers = [start_line]
          @attribute_occurrences = {}
          @complete = false
          @terminated_by_blank = false
          @pending_reason = nil
          @checkpoint = nil
        end

        def complete!(terminated_by_blank:)
          @complete = true
          @terminated_by_blank = terminated_by_blank
          self
        end

        def mark_pending!(reason:, checkpoint:)
          @complete = false
          @pending_reason = reason
          @checkpoint = checkpoint
          self
        end

        def complete?
          @complete
        end

        def pending?
          !@complete
        end

        def add_attribute(name, value, logical_line, value_start_offset)
          key = name.to_s.downcase.to_sym
          self[key] ||= []
          self[key] << value

          fold_breaks = logical_line.fold_breaks.map do |break_point|
            FoldBreak.new(
              offset: break_point.offset - value_start_offset,
              line_number: break_point.line_number
            )
          end
          occurrence = AttributeOccurrence.new(
            name: key,
            value: value,
            line_numbers: logical_line.line_numbers.dup,
            fold_breaks: fold_breaks
          )
          (@attribute_occurrences[key] ||= []) << occurrence
          touch(logical_line)
          key
        end

        def attach_logical_line(logical_line)
          touch(logical_line)
        end

        private

        def touch(logical_line)
          @end_line = logical_line.end_line_number
          logical_line.line_numbers.each do |line_number|
            next if @physical_line_numbers.include?(line_number)
            @physical_line_numbers << line_number
          end
        end

        public

        # The inclusive physical-line interval as +[first_line, last_line]+.
        # The terminating blank separator is not part of the record interval.
        def line_range
          [@start_line, @end_line]
        end
        alias lines line_range

        def line_span
          @start_line..@end_line
        end

        def line_numbers
          @physical_line_numbers.dup
        end
        alias physical_lines line_numbers

        def attribute_values(name)
          @attribute_occurrences[name.to_s.downcase.to_sym] || []
        end

        def to_entry
          entry = Net::LDAP::Entry.new(@dn)
          each do |attribute, values|
            entry[attribute] = values.dup
          end
          entry
        end

        def to_h
          super.merge(
            dn: @dn,
            sequence: @sequence,
            line_range: line_range,
            physical_line_numbers: line_numbers,
            complete: complete?
          )
        end
      end

      ##
      # Version and comments encountered before the first DN. Comments after
      # records are still streamed as +CommentEvent+ objects.
      class FileHeader
        attr_reader :version, :version_line, :comments, :comment_events

        def initialize
          @version = nil
          @version_line = nil
          @comments = []
          @comment_events = []
        end

        def add_version(value, line_number)
          @version = value if @version.nil?
          @version_line ||= line_number
        end

        def add_comment(event)
          @comments << event.text
          @comment_events << event
        end
      end

      class LineSource # :nodoc:
        attr_reader :line_number, :last_line

        def initialize(io, line_offset = 0)
          @io = io
          @line_number = line_offset
          @last_line = nil
        end

        def next_line
          raw = @io.gets
          return nil if raw.nil?

          @line_number += 1
          @last_line = PhysicalLine.new(@line_number, raw)
          @last_line
        end
      end

      class LogicalLine # :nodoc:
        attr_reader :text, :start_line_number, :line_numbers, :fold_breaks

        def initialize(line)
          @text = line.text.dup
          @start_line_number = line.number
          @line_numbers = [line.number]
          @fold_breaks = []
        end

        def append_continuation(line)
          match = line.text.match(/\A /)
          rest = match ? match.post_match : line.text
          @fold_breaks << FoldBreak.new(offset: @text.length, line_number: line.number)
          @text << rest
          @line_numbers << line.number
        end

        def end_line_number
          @line_numbers.last
        end
      end

      ##
      # Streaming, file-order LDIF reader.
      #
      # The input only needs to implement +gets+. The reader counts physical
      # lines itself and never calls +read+, +each+, +lineno+, or seek-like
      # methods. A record is delivered from +#next_record+ or +#each_record+
      # only after its terminating blank physical line has been consumed.
      # Reading the first record therefore stops at its blank separator and
      # does not read later records.
      #
      # At EOF without a blank separator, the accumulated tail is retained as
      # +#pending_record+ with a +#checkpoint+ rather than being emitted as a
      # completed record. Pass +eof_terminates: true+ for ordinary static
      # files whose final record has no trailing blank line.
      class Reader
        include Enumerable

        attr_reader :io, :header, :comment_events, :version_events,
                    :records_delivered, :pending_record, :checkpoint

        def initialize(io, eof_terminates: false, line_offset: 0)
          @io = io
          @source = LineSource.new(io, line_offset)
          @header = FileHeader.new
          @comment_events = []
          @version_events = []
          @events = []
          @current_logical = nil
          @current_record = nil
          @first_record_started = false
          @record_sequence = 0
          @records_delivered = 0
          @pending_record = nil
          @checkpoint = nil
          @finished = false
          @eof_terminates = eof_terminates
        end

        def version
          @header.version
        end

        # Comments from the file header, in source order.
        def comments
          @header.comments.dup
        end
        alias header_comments comments

        def all_comments
          @comment_events.map(&:text)
        end

        def resume_line
          @checkpoint&.resume_line
        end

        alias pending pending_record
        alias incomplete_record pending_record
        alias resume_checkpoint checkpoint

        ##
        # Yields +[:version, MetadataEvent]+, +[:comment, CommentEvent]+,
        # +[:record, Record]+, and possibly +[:partial, Record]+ in source
        # order.
        def each_event
          return enum_for(:each_event) unless block_given?

          while (event = next_event) != :end
            yield event
          end
          self
        end

        ##
        # Yields complete records in physical file order.
        def each_record
          return enum_for(:each_record) unless block_given?

          while (record = next_record)
            yield record
          end
          self
        end
        alias each each_record
        alias records each_record

        def next_record
          loop do
            event = next_event
            return nil if event == :end
            return event[1] if event.is_a?(Array) && event.first == :record
          end
        end

        def next_event
          return @events.shift unless @events.empty?

          until @events.any? || @finished
            advance_one
          end
          @events.shift || :end
        end

        private

        def advance_one
          line = @source.next_line
          if line.nil?
            finish_at_eof
            return
          end

          if @current_logical && line.continuation?
            @current_logical.append_continuation(line)
            return
          end

          finalize_logical_line
          if line.text.empty?
            @current_logical = nil
            handle_blank_line
          else
            @current_logical = LogicalLine.new(line)
          end
        end

        def finalize_logical_line
          logical = @current_logical
          @current_logical = nil
          return unless logical

          text = logical.text

          if text.start_with?('#')
            add_comment_event(logical)
          elsif (match = text.match(/\Aversion:[\s]*([0-9]+)\z/i))
            add_version_event(match, logical)
          elsif (match = text.match(/\Adn:([:])?[\s]*/i))
            begin_record(match, logical)
          elsif (match = text.match(/\A([^:]+):([:])?[\s]*/))
            add_attribute(match, logical)
          end
        end

        def add_comment_event(logical)
          position =
            if @current_record
              :within_record
            elsif @first_record_started
              :between_records
            else
              :header
            end
          event = CommentEvent.new(
            text: logical.text,
            line_numbers: logical.line_numbers.dup,
            position: position
          )
          @comment_events << event
          @header.add_comment(event) if position == :header
          enqueue(:comment, event)
        end

        def add_version_event(match, logical)
          event = MetadataEvent.new(
            kind: :version,
            value: match[1],
            line_number: logical.start_line_number,
            line_numbers: logical.line_numbers.dup
          )
          @version_events << event
          @header.add_version(match[1], logical.start_line_number)
          enqueue(:version, event)
        end

        def begin_record(match, logical)
          dn = decode_value(match.post_match, match[1] == ':')
          complete_current_record!(terminated_by_blank: false) if @current_record

          @record_sequence += 1
          @first_record_started = true
          @current_record = Record.new(
            dn: dn,
            sequence: @record_sequence,
            start_line: logical.start_line_number
          )
          @current_record.attach_logical_line(logical)
        end

        def add_attribute(match, logical)
          unless @current_record
            raise ParseError,
                  "LDIF attribute #{match[1].inspect} at line #{logical.start_line_number} " \
                  'appears before a dn line'
          end

          value = decode_value(match.post_match, match[2] == ':')
          @current_record.add_attribute(
            match[1], value, logical, match.end(0)
          )
        end

        def handle_blank_line
          complete_current_record!(terminated_by_blank: true)
        end

        def complete_current_record!(terminated_by_blank:)
          record = @current_record
          return unless record

          record.complete!(terminated_by_blank: terminated_by_blank)
          @records_delivered += 1
          @events << [:record, record]
          @current_record = nil
        end

        def finish_at_eof
          return if @finished

          finalize_logical_line
          if @current_record
            if @eof_terminates
              complete_current_record!(terminated_by_blank: false)
            else
              record = @current_record
              checkpoint = build_checkpoint(record)
              record.mark_pending!(
                reason: :eof_without_blank_separator,
                checkpoint: checkpoint
              )
              @pending_record = record
              @checkpoint = checkpoint
              @events << [:partial, record]
              @current_record = nil
            end
          end
          @finished = true
        end

        def build_checkpoint(record)
          last_line = @source.last_line
          unterminated_line =
            last_line && !last_line.terminated ? last_line.number : nil

          ResumeCheckpoint.new(
            resume_line: record.start_line,
            record_start_line: record.start_line,
            last_read_line: @source.line_number,
            next_line: @source.line_number + 1,
            unterminated_line: unterminated_line,
            reason: :eof_without_blank_separator
          )
        end

        def decode_value(value, base64_encoded)
          return value unless base64_encoded
          value.unpack('m').shift
        end

        def enqueue(kind, payload)
          @events << [kind, payload]
        end
      end

      # Common entry points for callers that do not need to construct Reader
      # directly.
      class << self
        def read_ordered_ldif(io, **options)
          Reader.new(io, **options)
        end
        alias read_ldif_ordered read_ordered_ldif
        alias read_ldif_stream read_ordered_ldif
        alias stream_ldif read_ordered_ldif

        def read_ldif_records(io, **options, &block)
          reader = Reader.new(io, **options)
          return reader.each_record(&block) if block
          reader.each_record
        end
      end

      OrderedReader = Reader
      StreamingReader = Reader
    end

    # Public LDIF streaming aliases for callers who prefer the format namespace.
    module LDIF
      Reader = Dataset::Reader
      Record = Dataset::Record
      ParseError = Dataset::ParseError
    end
  end
end
