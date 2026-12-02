# frozen_string_literal: true

module Yabeda
  class ConfigurationError < StandardError; end

  # Raises on repeated call to +Yabeda.configure!+
  class AlreadyConfiguredError < StandardError
    def initialize(configuring_location)
      super
      @message = "Yabeda was already configured in #{configuring_location}"
    end

    attr_reader :message
  end

  # Base class for errors happened while evaluating collector blocks during a single collection run
  class CollectionError < StandardError; end

  # Raised in strict mode when a collector block fails. The original exception is kept as the +cause+
  class CollectorError < CollectionError
    def initialize(collector, error, run: nil)
      @collector = collector
      @source_location = collector.source_location
      @run = run
      location = @source_location&.join(":") || "(unknown location)"
      super("Collector registered at #{location} failed: #{error.class}: #{error.message}")
    end

    attr_reader :collector, :source_location, :run
  end

  # Raised in strict mode when reporting of the debug timing (e.g. writing the collect_duration metric) fails
  class DebugReportError < CollectionError
    def initialize(collector, error, run: nil)
      @collector = collector
      @source_location = collector.source_location
      @run = run
      location = @source_location&.join(":") || "(unknown location)"
      super("Debug reporting for collector registered at #{location} failed: #{error.class}: #{error.message}")
    end

    attr_reader :collector, :source_location, :run
  end
end
