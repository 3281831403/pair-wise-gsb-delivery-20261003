module Delayed
  class PerformableMethod
    attr_accessor :object, :method_name, :args
    attr_writer :kwargs

    def initialize(object, method_name, args, kwargs = {})
      raise NoMethodError, "undefined method `#{method_name}' for #{object.inspect}" unless object.respond_to?(method_name, true)

      if object.respond_to?(:persisted?) && !object.persisted?
        raise(ArgumentError, "job cannot be created for non-persisted record: #{object.inspect}")
      end

      self.object       = object
      self.args         = args
      self.kwargs       = kwargs
      self.method_name  = method_name.to_sym
    end

    # Jobs persisted by older versions of delayed_job have no kwargs in
    # their payload, so treat a missing value as "no keyword arguments"
    # rather than trying to infer usage from the last positional argument.
    def kwargs
      @kwargs ||= {}
    end

    def display_name
      if object.is_a?(Class)
        "#{object}.#{method_name}"
      else
        "#{object.class}##{method_name}"
      end
    end

    def perform
      invoke_method if object
    end

    def method(sym)
      object.method(sym)
    end

    # rubocop:disable MethodMissing
    def method_missing(symbol, *args, **kwargs)
      kwargs.empty? ? object.send(symbol, *args) : object.send(symbol, *args, **kwargs)
    end
    # rubocop:enable MethodMissing

    def respond_to?(symbol, include_private = false)
      super || object.respond_to?(symbol, include_private)
    end

  protected

    # A payload without any keyword arguments is called exactly as it was
    # enqueued: a trailing positional Hash stays positional. Only payloads
    # that recorded keyword arguments are invoked with them.
    def invoke_method
      if kwargs.empty?
        object.send(method_name, *args)
      else
        object.send(method_name, *args, **kwargs)
      end
    end
  end
end
