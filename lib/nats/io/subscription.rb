# frozen_string_literal: true

# Copyright 2016-2021 The NATS Authors
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

module NATS
  # A Subscription represents interest in a given subject.
  #
  # @example Create NATS subscription with callback.
  #   require 'nats/client'
  #
  #   nc = NATS.connect("demo.nats.io")
  #   sub = nc.subscribe("foo") do |msg|
  #     puts "Received [#{msg.subject}]: #{}"
  #   end
  #
  class Subscription
    include MonitorMixin

    attr_accessor :subject, :queue, :future, :callback, :response, :received, :max, :pending, :sid
    attr_accessor :pending_queue, :pending_size, :wait_for_msgs_cond
    attr_accessor :pending_msgs_limit, :pending_bytes_limit
    attr_accessor :nc
    attr_accessor :jsi
    attr_accessor :closed, :drained
    alias_method :delivered, :received

    # Number of messages that dispatch rejected because they did not fit
    # in the pending queue, and of those, the ones rejected because of
    # pending_bytes_limit. A rejected message is neither queued nor
    # counted in pending_size.
    attr_reader :pending_rejected, :pending_bytes_rejected

    def initialize(**opts)
      super() # required to initialize monitor
      @subject = ""
      @queue = nil
      @future = nil
      @callback = nil
      @response = nil
      @received = 0
      @max = nil
      @pending = nil
      @sid = nil
      @nc = nil
      @closed = nil
      @drained = false

      # State from async subscriber messages delivery
      @pending_queue = nil
      @pending_size = 0
      @pending_msgs_limit = nil
      @pending_bytes_limit = nil

      # Messages that dispatch rejected, and why
      @pending_rejected = 0
      @pending_bytes_rejected = 0

      # Sync subscriber
      @wait_for_msgs_cond = nil

      # To limit number of concurrent messages being processed (1 to only allow sequential processing)
      @processing_concurrency = opts.fetch(:processing_concurrency, NATS::IO::DEFAULT_SINGLE_SUB_CONCURRENCY)
    end

    # Concurrency of message processing for a single subscription.
    # 1 means sequential processing
    # 2+ allow processed concurrently and possibly out of order.
    def processing_concurrency=(value)
      raise ArgumentError, "nats: subscription processing concurrency must be positive integer" unless value.positive?
      return if @processing_concurrency == value

      @processing_concurrency = value
      @concurrency_semaphore = Concurrent::Semaphore.new(value)
    end

    def concurrency_semaphore
      @concurrency_semaphore ||= Concurrent::Semaphore.new(@processing_concurrency)
    end

    # Auto unsubscribes the server by sending UNSUB command and throws away
    # subscription in case already present and has received enough messages.
    def unsubscribe(opt_max = nil)
      @nc.send(:unsubscribe, self, opt_max)
    end

    # next_msg blocks and waiting for the next message to be received.
    #
    # It takes the oldest message the subscription accepted, which is the
    # one that was delivered first, and frees the bytes it held against
    # pending_bytes_limit, so that new messages can take their place.
    # Messages that dispatch rejected are not here: they never held any
    # bytes. It raises NATS::Timeout when no message comes within timeout.
    def next_msg(opts = {})
      timeout = opts[:timeout] ||= 0.5
      synchronize do
        if @pending_queue.empty?
          # Wait for a bit until getting a signal.
          MonotonicTime.with_nats_timeout(timeout) do
            wait_for_msgs_cond.wait(timeout)
          end

          raise NATS::Timeout if @pending_queue.empty?
        end

        # Decrease pending size since consumed already
        msg = @pending_queue.pop
        @pending_size -= pending_bytes_of(msg)
        msg
      end
    end

    def inspect
      "#<NATS::Subscription(subject: \"#{@subject}\", queue: \"#{@queue}\", sid: #{@sid})>"
    end

    # Bytes that a message holds against pending_bytes_limit while it waits
    # in the pending queue: the bytesize of its data, not the number of
    # characters, so that a UTF-8 message counts as many bytes as it takes
    # on the wire ("中" takes 3). Headers do not count.
    def pending_bytes_of(msg)
      data = msg.data
      data ? data.bytesize : 0
    end

    # dispatch adds a message to those waiting for the subscription, unless
    # it does not fit in pending_msgs_limit or in pending_bytes_limit.
    #
    # It returns nil when the message was accepted, and a NATS::IO::SlowConsumer
    # error when it was rejected: a rejected message is not queued, not counted
    # in pending_size, and does not push out the messages already waiting, which
    # next_msg still reads in order. A subscription with neither limit set
    # accepts every message. pending_rejected and pending_bytes_rejected count
    # the messages rejected, in all and for the bytes limit.
    #
    # On the connection, the error callback is called with the error, and a
    # message rejected for an async subscriber is dropped, as the server
    # delivers again what a slow consumer does not take.
    def dispatch(msg)
      rejected = synchronize do
        error = admit_pending(msg)
        # For sync subscribers, signal that there is a new message.
        wait_for_msgs_cond&.signal unless error
        error
      end
      # For async subscribers, send message for processing to the thread pool.
      enqueue_processing(@nc.subscription_executor) if rejected.nil? && callback

      rejected
    end

    # pending_stats is a snapshot of how much the subscription holds and has
    # rejected, read under its lock: queued messages (:messages), the bytes
    # they hold against pending_bytes_limit (:bytes), the messages dispatch
    # rejected (:rejected) and those of them rejected for the bytes limit
    # (:bytes_rejected). Reading it does not block the queue for longer than
    # the call.
    def pending_stats
      synchronize do
        {
          messages: @pending_queue ? @pending_queue.size : 0,
          bytes: @pending_size,
          rejected: @pending_rejected,
          bytes_rejected: @pending_bytes_rejected
        }
      end
    end

    # process runs the callback of an async subscriber with a message that
    # dequeue_pending already took off those waiting, and so off pending_size.
    def process(msg)
      return unless callback

      nc.reloader.call do
        # Note: Keep some of the alternative arity versions to slightly
        # improve backwards compatibility.  Eventually fine to deprecate
        # since recommended version would be arity of 1 to get a NATS::Msg.
        case callback.arity
        when 0 then callback.call
        when 1 then callback.call(msg)
        when 2 then callback.call(msg.data, msg.reply)
        when 3 then callback.call(msg.data, msg.reply, msg.subject)
        else callback.call(msg.data, msg.reply, msg.subject, msg.header)
        end
      rescue => e
        # Report it outside the subscription lock too, so that the error
        # callback can read the subscription as it dequeues from it.
        nc.send(:err_cb_call, nc, e, self)
      end
    end

    # Send a message for its processing to a separate thread
    def enqueue_processing(executor)
      concurrency_semaphore.try_acquire || return # Previous message is being executed, let it finish and enqueue next one.
      executor.post do
        msg = dequeue_pending(true)
        process(msg) if msg
      ensure
        concurrency_semaphore.release
        [concurrency_semaphore.available_permits, pending_queue.size].min.times do
          enqueue_processing(executor)
        end
      end
    rescue Concurrent::RejectedExecutionError
      # The executor is being shut down (the connection is closing,
      # draining or reconnecting). Release the permit so the
      # subscription can process messages again after a reconnect;
      # the message stays in pending_queue.
      concurrency_semaphore.release
    end

    private

    # dequeue_pending takes the oldest message off those waiting, if there is
    # one, and frees the bytes it held: the space is released with the message,
    # not when its callback ends. It returns nil when the queue is empty, or
    # right away when non_block is set.
    def dequeue_pending(non_block = false)
      synchronize do
        return if @pending_queue.nil? || @pending_queue.empty?

        msg = @pending_queue.pop(non_block)
        @pending_size -= pending_bytes_of(msg)
        msg
      end
    end

    # admit_pending queues the message and counts its bytes, or rejects it.
    # It returns nil when the message fits, and the error to report when it
    # does not: the queue and pending_size are left as they were, so the
    # messages already waiting keep their place. Called under the monitor.
    def admit_pending(msg)
      nbytes = pending_bytes_of(msg)

      if (limit = @pending_msgs_limit) && @pending_queue.size >= limit
        return reject_pending("as many as #{limit} messages wait")
      end
      if (limit = @pending_bytes_limit) && (@pending_size + nbytes > limit)
        reason = "#{@pending_size} bytes wait, and #{nbytes} more would pass the #{limit} bytes limit"
        return reject_pending(reason, bytes: true)
      end
      unless enqueue_pending(msg)
        return reject_pending("the queue of #{@pending_queue.max} messages is full")
      end

      @pending_size += nbytes
      nil
    end

    # enqueue_pending adds a message to the queue without waiting for room,
    # so that a full queue cannot block the read loop with the monitor held,
    # as when the message limit was raised past the capacity of the queue.
    # It returns true if the message went in, and false if there was no room.
    def enqueue_pending(msg)
      if @pending_queue.is_a?(SizedQueue)
        @pending_queue.push(msg, true)
      else
        @pending_queue << msg
      end
      true
    rescue ThreadError
      false
    end

    # reject_pending counts a rejected message, and returns the error to
    # report for it. Called while holding the monitor.
    def reject_pending(reason, bytes: false)
      @pending_rejected += 1
      @pending_bytes_rejected += 1 if bytes
      NATS::IO::SlowConsumer.new("nats: slow consumer, message dropped: #{reason}")
    end
  end
end
