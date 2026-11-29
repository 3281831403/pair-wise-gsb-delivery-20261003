module Delayed
  class InvalidCallback < RuntimeError; end

  class Lifecycle
    EVENTS = {
      :enqueue    => [:job],
      :execute    => [:worker],
      :loop       => [:worker],
      :perform    => [:worker, :job],
      :error      => [:worker, :job],
      :failure    => [:worker, :job],
      :invoke_job => [:job]
    }.freeze

    def initialize
      @callbacks = EVENTS.keys.each_with_object({}) do |e, hash|
        hash[e] = Callback.new
      end
    end

    def before(event, &block)
      add(:before, event, &block)
    end

    def after(event, &block)
      add(:after, event, &block)
    end

    def around(event, &block)
      add(:around, event, &block)
    end

    # Register a teardown callback. Unlike +after+, teardown callbacks run
    # even when the wrapped block raised, so they can release resources
    # (timers, leases, locks) acquired for the job. A failing teardown is
    # reported but never masks the job's original error, so retry decisions
    # keep being made from that original error.
    def teardown(event, &block)
      add(:teardown, event, &block)
    end

    def run_callbacks(event, *args, &block)
      missing_callback(event) unless @callbacks.key?(event)

      unless EVENTS[event].size == args.size
        raise ArgumentError, "Callback #{event} expects #{EVENTS[event].size} parameter(s): #{EVENTS[event].join(', ')}"
      end

      @callbacks[event].execute(*args, &block)
    end

  private

    def add(type, event, &block)
      missing_callback(event) unless @callbacks.key?(event)
      @callbacks[event].add(type, &block)
    end

    def missing_callback(event)
      raise InvalidCallback, "Unknown callback event: #{event}"
    end
  end

  class Callback
    def initialize
      @before = []
      @after = []
      @teardown = []

      # Identity proc. Avoids special cases when there is no existing around chain.
      @around = lambda { |*args, &block| block.call(*args) }
    end

    def execute(*args, &block)
      @before.each { |c| c.call(*args) }
      result = @around.call(*args, &block)
      @after.each { |c| c.call(*args) }
      result
    ensure
      run_teardowns(*args)
    end

    def add(type, &callback)
      case type
      when :before
        @before << callback
      when :after
        @after << callback
      when :teardown
        @teardown << callback
      when :around
        chain = @around # use a local variable so that the current chain is closed over in the following lambda
        @around = lambda { |*a, &block| chain.call(*a) { |*b| callback.call(*b, &block) } }
      else
        raise InvalidCallback, "Invalid callback type: #{type}"
      end
    end

  private

    # Every teardown is attempted, even if an earlier one failed. Teardown
    # errors are reported so they stay visible, but they are not re-raised:
    # the wrapped block's own outcome (success or its original error)
    # decides what happens next.
    def run_teardowns(*args)
      @teardown.each do |callback|
        begin
          callback.call(*args)
        rescue Exception => error # rubocop:disable RescueException
          report_teardown_error(error)
        end
      end
    end

    def report_teardown_error(error)
      message = "Error when running teardown callback: #{error.class.name}: #{error.message}"
      logger = Delayed::Worker.logger if defined?(Delayed::Worker)
      logger ? logger.error(message) : warn(message)
    end
  end
end
