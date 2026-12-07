# frozen_string_literal: true

require "delegate"

class Redis
  class PipelinedConnection
    attr_accessor :db

    def initialize(pipeline, futures = [], client: pipeline, exception: true, queue_only: false)
      @pipeline = pipeline
      @client = client
      @futures = futures
      @exception = exception
      @queue_only = queue_only
    end

    include Commands

    def pipelined
      yield self
    end

    def multi
      transaction = MultiConnection.new(@pipeline, @futures, client: @client, exception: @exception,
                                        queue_only: true)
      send_command([:multi])
      size = @futures.size
      yield transaction
      multi_future = MultiFuture.new(@futures[size..-1])
      @pipeline.call_v([:exec]) do |result|
        multi_future._set(result)
      end
      @futures << multi_future
      multi_future
    end

    private

    def synchronize
      yield self
    end

    def send_command(command, &block)
      future = Future.new(command, block, @exception, @futures.size)
      if @queue_only
        # Queued inside a transaction: the per-command reply is a QUEUED
        # placeholder, the real reply arrives with EXEC (see MultiFuture).
        # Running the transformation on the placeholder would call it twice
        # per command, which is unsafe for transformations with side effects.
        @pipeline.call_v(command)
      else
        @pipeline.call_v(command) do |result|
          future._set(result)
        end
      end
      @futures << future
      future
    end

    def send_blocking_command(command, timeout, &block)
      future = Future.new(command, block, @exception, @futures.size)
      if @queue_only
        @pipeline.blocking_call_v(timeout, command)
      else
        @pipeline.blocking_call_v(timeout, command) do |result|
          future._set(result)
        end
      end
      @futures << future
      future
    end
  end

  class MultiConnection < PipelinedConnection
    def multi
      raise Redis::BaseError, "Can't nest multi transaction"
    end

    private

    # Blocking commands inside transaction behave like non-blocking.
    # It shouldn't be done though.
    # https://redis.io/commands/blpop/#blpop-inside-a-multi--exec-transaction
    def send_blocking_command(command, _timeout, &block)
      send_command(command, &block)
    end
  end

  class FutureNotReady < RuntimeError
    def initialize
      super("Value will be available once the pipeline executes.")
    end

    def exception(*)
      frozen? ? dup : super
    end
  end

  # Per-item result for a pipelined or transaction command whose Ruby-side
  # reply transformation raised. The server did execute the command and the
  # EXEC reply carried its value; the failure happened locally, after the
  # reply arrived, so it must not be confused with a missing server response.
  #
  # The detail records the command, its index within the committed batch, the
  # transformation that raised, the raw reply it was given, and the original
  # error. Reading it never re-runs the transformation.
  class FutureTransformError < BaseError
    attr_reader :command, :index, :transform, :reply, :error

    def initialize(command:, index:, transform:, reply:, error:)
      @command = command
      @index = index
      @transform = transform
      @reply = reply
      @error = error

      location = transform.source_location if transform.respond_to?(:source_location)
      message = +"#{error.class} raised while transforming the reply of #{command.inspect}"
      message << " (item #{index})" if index
      message << " at #{location.join(':')}" if location
      super(message)
    end
  end

  class Future < BasicObject
    FutureNotReady = ::Redis::FutureNotReady.new.freeze

    def initialize(command, coerce, exception, index = nil)
      @command = command
      @index = index
      @object = FutureNotReady
      @coerce = coerce
      @exception = exception
      @failure = nil
    end

    def inspect
      "<Redis::Future #{@command.inspect}>"
    end

    # The Redis::FutureTransformError detail if the reply transformation
    # raised, nil otherwise. Reading it never re-runs the transformation.
    def failure
      @failure
    end

    def _set_index(index)
      @index = index
    end

    def _set(object)
      @failure = nil
      @object = begin
        @coerce && !object.is_a?(::StandardError) ? @coerce.call(object) : object
      rescue ::StandardError => error
        @failure = ::Redis::FutureTransformError.new(
          command: @command, index: @index, transform: @coerce, reply: object, error: error
        )
        error
      end
      @failure || @object
    end

    def _set_unless_error(object)
      _set(object) unless @object.is_a?(::StandardError)
    end

    def value
      ::Kernel.raise(@object) if @exception && @object.is_a?(::StandardError)
      @object
    end

    def is_a?(other)
      self.class.ancestors.include?(other)
    end

    def class
      Future
    end
  end

  class MultiFuture < Future
    def initialize(futures)
      @futures = futures
      futures.each_with_index { |future, index| future._set_index(index) }
      @command = [:exec]
      @object = FutureNotReady
    end

    def _set(replies)
      @object = if replies && !replies.is_a?(::StandardError)
        @futures.map.with_index do |future, index|
          future._set(replies[index])
        end
      elsif replies.is_a?(::StandardError)
        @futures.each { |future| future._set_unless_error(replies) }
        replies
      else
        replies
      end
    end
  end
end
