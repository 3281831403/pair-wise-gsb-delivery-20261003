require "set"
require "honeybadger/breadcrumbs/cursor"

module Honeybadger
  module Breadcrumbs
    class RingBuffer
      # Ring buffer that keeps item count constrained using a rolling window.
      # Items from the front of the buffer are dropped as more are pushed on
      # the end of the stack.
      #
      # Readers may take a fixed read point ({#read_point}) to pin the window
      # as it existed at that moment. Taking a read point snapshots the entries
      # currently in the window into a shared archive; entries that later scroll
      # out of the live window stay reachable through that archive instead of
      # forcing every consumer to copy the whole buffer. A {#clear!} starts a
      # new generation, distinct from normal head eviction. Archived entries are
      # reclaimed once no live read point pins them (see {Cursor#release}), so a
      # buffer without fallback readers never retains entries indefinitely.
      include Enumerable

      attr_reader :buffer

      def initialize(buffer_size = 40, &snapshot_block)
        @buffer_size = buffer_size
        @snapshot_block = snapshot_block
        @archive = {}
        @cursors = Set.new
        @generation = 0
        @sequence = 0
        clear!
      end

      def add!(item)
        new_sequence = @sequence
        @buffer << item
        @ct += 1
        if @ct > @buffer_size
          @buffer.shift(1)
          @ct -= 1
        end
        @sequence += 1
        pin_entry(new_sequence, item)
      end

      def clear!
        @buffer = []
        @ct = 0
        @archive = {}
        @cursors.each(&:release)
        @cursors.clear
        @generation += 1
        @sequence = 0
      end

      def to_a
        @buffer
      end

      def each(&blk)
        @buffer.each(&blk)
      end

      def previous
        @buffer.last
      end

      def drop
        item = @buffer.pop
        @ct -= 1
        @sequence -= 1
        item
      end

      # Monotonic generation of the buffer. Bumped on every {#clear!}, but not
      # on normal head eviction, so readers can tell a reset from a scroll.
      #
      # @return [Integer]
      def generation
        @generation
      end

      # Sequence number assigned to the next added item.
      #
      # @return [Integer]
      def sequence
        @sequence
      end

      # Sequence of the oldest entry currently held in the live window.
      #
      # @return [Integer]
      def window_start
        @sequence - @ct
      end

      # Take a fixed read point over the current window. The returned cursor
      # snapshots the entries currently in the window and shares the buffer's
      # archive storage instead of copying the buffer per consumer.
      #
      # @return [Cursor]
      def read_point
        start = window_start
        @buffer.each_with_index do |item, index|
          @archive[start + index] ||= archive_entry(item)
        end
        cursor = Cursor.new(self, generation: @generation, sequence: start)
        @cursors.add(cursor)
        cursor
      end

      # @api private
      # Resolve a read point to the entries reachable from its position.
      def read_cursor(cursor)
        return [] if cursor.released? || cursor.generation != @generation

        (cursor.sequence...@sequence).map { |seq| @archive[seq] }.compact
      end

      # @api private
      def release_cursor(cursor)
        @cursors.delete(cursor)
        prune_archive!
      end

      private

      def archive_entry(item)
        @snapshot_block ? @snapshot_block.call(item) : item
      end

      # Freeze an entry into the shared archive only while a live read point can
      # reach its sequence, so ordinary writes keep sharing the live objects.
      def pin_entry(sequence, item)
        return if @cursors.empty?
        return unless live_cursors.any? { |cursor| cursor.sequence <= sequence }

        @archive[sequence] ||= archive_entry(item)
      end

      # Drop archived entries no live read point needs. With no read points the
      # archive is emptied immediately, keeping retention bounded.
      def prune_archive!
        oldest = live_cursors.map(&:sequence).min
        if oldest
          @archive.delete_if { |seq, _| seq < oldest }
        else
          @archive.clear
        end
      end

      def live_cursors
        @cursors.reject(&:released?)
      end
    end
  end
end
