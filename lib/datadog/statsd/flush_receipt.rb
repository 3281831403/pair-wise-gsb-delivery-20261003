# frozen_string_literal: true

module Datadog
  class Statsd
    # A FlushReceipt is an optional, synchronous acknowledgement of what happened
    # to the metrics covered by a single flush, locally on this machine.
    #
    # It deliberately stops at the local boundary. Three outcomes are tracked
    # independently, so a caller can tell an OS acceptance from a write failure
    # and from a message that never even reached the local sender queue:
    #
    # * {#packets_sent} / {#bytes_sent}: the socket write system call returned
    #   without raising, meaning the operating system accepted the packet. This
    #   is *not* a remote acknowledgement: the packet was handed to the OS, it
    #   was not necessarily received or processed by the DogStatsD agent.
    # * {#packets_dropped_writer} / {#bytes_dropped_writer}: the socket write
    #   system call raised, so the packet was dropped locally.
    # * {#packets_dropped_queue} / {#bytes_dropped_queue}: the message was
    #   rejected before any system call because the local sender queue was full.
    #
    # A receipt returned to a caller is a snapshot: recording later local
    # outcomes on the sender never mutates it, so work submitted after the
    # synchronous flush returned can never be mixed into an already handed back
    # receipt.
    class FlushReceipt
      def initialize(
        packets_sent: 0,
        bytes_sent: 0,
        packets_dropped_writer: 0,
        bytes_dropped_writer: 0,
        packets_dropped_queue: 0,
        bytes_dropped_queue: 0,
        synchronized: true
      )
        # The shared ledger is written from the companion thread (socket writes)
        # and from producer threads (queue-full rejections), so it synchronizes.
        # A snapshot handed back to a caller is thread-confined and read-only, so
        # it skips the mutex (and its allocation).
        @mx = synchronized ? Mutex.new : nil
        @packets_sent = packets_sent
        @bytes_sent = bytes_sent
        @packets_dropped_writer = packets_dropped_writer
        @bytes_dropped_writer = bytes_dropped_writer
        @packets_dropped_queue = packets_dropped_queue
        @bytes_dropped_queue = bytes_dropped_queue
      end

      # Number of packets accepted by the operating system (the socket write
      # system call returned without raising).
      def packets_sent
        @packets_sent
      end

      # Number of packets whose socket write system call raised.
      def packets_dropped_writer
        @packets_dropped_writer
      end

      # Number of messages rejected because the local sender queue was full.
      def packets_dropped_queue
        @packets_dropped_queue
      end

      # Number of bytes accepted by the operating system.
      def bytes_sent
        @bytes_sent
      end

      # Number of bytes whose socket write system call raised.
      def bytes_dropped_writer
        @bytes_dropped_writer
      end

      # Number of bytes belonging to messages rejected by the full local queue.
      def bytes_dropped_queue
        @bytes_dropped_queue
      end

      # Record the outcome of one local socket write.
      #
      # @param [Boolean] accepted whether the operating system accepted the packet
      # @param [Integer] bytes size of the payload handed to the system call
      # @return [self]
      def record_write(accepted, bytes)
        synchronize do
          if accepted
            @packets_sent += 1
            @bytes_sent += bytes
          else
            @packets_dropped_writer += 1
            @bytes_dropped_writer += bytes
          end
        end

        self
      end

      # Record a message that never entered the local sender queue because the
      # queue was full.
      #
      # @param [Integer] bytes size of the rejected message
      # @return [self]
      def record_queue_drop(bytes)
        synchronize do
          @packets_dropped_queue += 1
          @bytes_dropped_queue += bytes
        end

        self
      end

      # Add the counters of +other+ into this receipt.
      #
      # @return [self]
      def merge!(other)
        other = other.to_h

        synchronize do
          @packets_sent += other[:packets_sent]
          @bytes_sent += other[:bytes_sent]
          @packets_dropped_writer += other[:packets_dropped_writer]
          @bytes_dropped_writer += other[:bytes_dropped_writer]
          @packets_dropped_queue += other[:packets_dropped_queue]
          @bytes_dropped_queue += other[:bytes_dropped_queue]
        end

        self
      end

      # Return an independent copy of the current counters and reset this receipt
      # to zero. Used by the senders to hand out a per-flush snapshot.
      #
      # @return [FlushReceipt]
      def snapshot_and_reset
        synchronize do
          snapshot = self.class.new(
            packets_sent: @packets_sent,
            bytes_sent: @bytes_sent,
            packets_dropped_writer: @packets_dropped_writer,
            bytes_dropped_writer: @bytes_dropped_writer,
            packets_dropped_queue: @packets_dropped_queue,
            bytes_dropped_queue: @bytes_dropped_queue,
            synchronized: false,
          )

          @packets_sent = 0
          @bytes_sent = 0
          @packets_dropped_writer = 0
          @bytes_dropped_writer = 0
          @packets_dropped_queue = 0
          @bytes_dropped_queue = 0

          snapshot
        end
      end

      # @return [Hash{Symbol=>Integer}]
      def to_h
        {
          packets_sent: @packets_sent,
          bytes_sent: @bytes_sent,
          packets_dropped_writer: @packets_dropped_writer,
          bytes_dropped_writer: @bytes_dropped_writer,
          packets_dropped_queue: @packets_dropped_queue,
          bytes_dropped_queue: @bytes_dropped_queue,
        }
      end

      # Total number of messages accounted for by this receipt.
      def packets_total
        @packets_sent + @packets_dropped_writer + @packets_dropped_queue
      end

      def empty?
        packets_total.zero?
      end

      def inspect
        counters = to_h.map { |key, value| "#{key}=#{value}" }.join(' ')

        "#<#{self.class.name} #{counters}>"
      end

      private

      def synchronize
        @mx ? @mx.synchronize { yield } : yield
      end
    end
  end
end
