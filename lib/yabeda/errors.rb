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

  # Raises on attempt to access a metric by a shortcut name that matches
  # multiple metrics from different groups (e.g. +job_io.done+ and +job.io_done+
  # both map to the +Yabeda.job_io_done+ shortcut).
  class AmbiguousMetricNameError < StandardError
    def initialize(shortcut_name, identities)
      super()
      descriptions = identities.map do |group, name|
        group ? "#{group}.#{name} (group :#{group})" : "#{name} (top-level metric)"
      end
      accessors = identities.select { |group, _name| group }.map { |group, name| "Yabeda.#{group}.#{name}" }
      @message = "Yabeda.#{shortcut_name} is ambiguous: it matches multiple metrics " \
        "(#{descriptions.join(', ')}). Access metrics through their groups instead " \
        "(e.g. #{accessors.join(' or ')})."
    end

    attr_reader :message
  end
end
