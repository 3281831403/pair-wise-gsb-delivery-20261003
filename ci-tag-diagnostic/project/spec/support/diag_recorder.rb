# frozen_string_literal: true

# Diag is the shared recorder for the metadata-order diagnostic lab.
#
# Every CLI invocation points at a per-case output directory with
# ENV["DIAG_RUN_DIR"]. The audit support file flushes the event stream and
# the introspection snapshot to trace.json / events.jsonl in an
# `after(:suite)` hook. The recorder itself never touches RSpec selection:
# it only appends events and serializes plain data.
module Diag
  TAG_KEYS = %i[work slow io_ctx].freeze

  module_function

  def run_dir
    ENV["DIAG_RUN_DIR"]
  end

  def events
    @events ||= []
  end

  def audit
    @audit ||= {}
  end

  def audit=(value)
    @audit = value
  end

  def tag_slice(metadata)
    return {} unless metadata.respond_to?(:key?)
    TAG_KEYS.each_with_object({}) do |key, hash|
      hash[key.to_s] = metadata[key] if metadata.key?(key)
    end
  end

  def record(stage, type, **data)
    event = {
      "seq"   => events.size + 1,
      "stage" => stage,
      "type"  => type,
      "pid"   => Process.pid
    }
    data.each do |key, value|
      event[key.to_s] = sanitize(value)
    end
    events << event
    event
  end

  def hook_fire(name, target)
    record("execution", "hook_fire", hook: name, target: target)
  end

  def sanitize(value)
    case value
    when Symbol then value.to_s
    when Module, Class then value.name.to_s
    when Hash then value.each_with_object({}) { |(key, val), hash| hash[key.to_s] = sanitize(val) }
    when Array then value.map { |item| sanitize(item) }
    when TrueClass, FalseClass, NilClass, Integer, Float, String then value
    when ->(item) { metadata_holder?(item) }
      describe_metadata_holder(value)
    else
      value.respond_to?(:inspect) ? value.inspect.to_s : value.to_s
    end
  end

  def metadata_holder?(item)
    return true if item.respond_to?(:metadata) && item.metadata.is_a?(Hash)
    item.class.respond_to?(:metadata) && item.class.metadata.is_a?(Hash)
  rescue StandardError
    false
  end

  def describe_metadata_holder(holder)
    metadata =
      if holder.respond_to?(:metadata) && holder.metadata.is_a?(Hash)
        holder.metadata
      else
        holder.class.metadata
      end
    if metadata.key?(:example_group)
      {
        "kind" => "example",
        "full_description" => metadata[:full_description],
        "scoped_id" => metadata[:scoped_id],
        "location" => metadata[:location],
        "tags" => tag_slice(metadata)
      }
    else
      {
        "kind" => "group",
        "full_description" => metadata[:full_description],
        "scoped_id" => metadata[:scoped_id],
        "location" => metadata[:location],
        "tags" => tag_slice(metadata)
      }
    end
  end

  def flush!
    dir = run_dir
    return unless dir && !dir.empty?

    require "json"
    FileUtils.mkdir_p(dir) if defined?(FileUtils)

    File.write(File.join(dir, "events.jsonl"),
               events.map { |event| JSON.generate(event) }.join("\n") + "\n")
    File.write(File.join(dir, "trace.json"),
               JSON.pretty_generate("events" => events, "audit" => audit))
  rescue StandardError => error
    warn "Diag flush failed: #{error.class}: #{error.message}"
  end
end
