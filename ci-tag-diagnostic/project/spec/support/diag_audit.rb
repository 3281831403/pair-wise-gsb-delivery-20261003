# frozen_string_literal: true

# Diagnostic auditor for the metadata-order lab.
#
# It records three read points without changing selection:
#   1. on_example_group_definition: right after a group body finished,
#      metadata is final for that subtree (optionally aggressively
#      pre-read every group/example when DIAG_PREREAD=1).
#   2. before(:suite): after spec files loaded and after RSpec's lazy
#      filter pruning has run (announce_filters -> example_count), so the
#      audit can report exactly which examples the filter selected and
#      which hooks are installed in each repository.
#   3. a tag-free before(:each) observer: records the metadata the hook
#      matcher sees at execution time for every selected example.

require_relative "diag_recorder" unless defined?(Diag)

module Diag
  module Audit
    module_function

    def build
      world = RSpec.world
      {
        "ruby" => RUBY_VERSION,
        "rspec_core" => RSpec::Core::Version::STRING,
        "argv" => ARGV.map(&:to_s),
        "timing_mode" => ENV["DIAG_CONTEXT_TIMING"] || "parent",
        "preread" => ENV["DIAG_PREREAD"] == "1",
        "filter" => filter_snapshot,
        "shared_registry" => dump_shared_registry(world.shared_example_group_registry),
        "context_inclusions" => Diag.events
          .select { |event| event["type"] == "shared_context_block_evaluated" }
          .map { |event| { "name" => event["name"], "host_group" => event["host_group"] } },
        "config_hooks" => dump_hook_collections(RSpec.configuration.hooks, "RSpec.configuration"),
        "groups" => world.all_example_groups.map { |group| dump_group(group) }
      }
    end

    def filter_snapshot
      config = RSpec.configuration
      {
        "cli_inclusion_rules" => config.filter_manager.inclusions.rules.transform_keys(&:to_s),
        "cli_exclusion_rules" => config.filter_manager.exclusions.rules.transform_keys(&:to_s),
        "inclusion_description" => config.inclusion_filter.description,
        "exclusion_description" => config.exclusion_filter.description
      }
    rescue StandardError => error
      { "error" => "#{error.class}: #{error.message}" }
    end

    def dump_shared_registry(registry)
      store = registry.instance_variable_get(:@shared_example_groups) || {}
      store.flat_map do |context, groups_by_name|
        groups_by_name.map do |name, shared_module|
          definition = shared_module.definition
          {
            "context_scope" => context.to_s,
            "name" => name.to_s,
            "metadata" => stringify_hash(shared_module.instance_variable_get(:@metadata)),
            "definition_location" => definition&.source_location&.first(2)&.join(":")
          }
        end
      end
    end

    def dump_group(group)
      direct_selected = group.filtered_examples
      {
        "description" => group.metadata[:full_description],
        "scoped_id" => group.metadata[:scoped_id],
        "location" => group.metadata[:location],
        "user_metadata" => stringify_hash(group.instance_variable_get(:@user_metadata)),
        "group_tags" => Diag.tag_slice(group.metadata),
        "included_shared_contexts" => group.ancestors
          .grep(RSpec::Core::SharedExampleGroupModule)
          .map { |mod| dump_shared_module(mod) },
        "examples" => group.examples.map do |example|
          {
            "scoped_id" => example.metadata[:scoped_id],
            "description" => example.metadata[:full_description],
            "location" => example.metadata[:location],
            "example_tags" => Diag.tag_slice(example.metadata),
            "selected_by_filter" => direct_selected.include?(example)
          }
        end,
        "descendant_selected" => group.descendant_filtered_examples
          .map { |example| example.metadata[:full_description] },
        "hooks" => dump_hook_collections(group.hooks, group.metadata[:full_description])
      }
    end

    def dump_shared_module(shared_module)
      {
        "name" => shared_module.inspect.to_s,
        "metadata" => stringify_hash(shared_module.instance_variable_get(:@metadata)),
        "definition_location" => shared_module.definition&.source_location&.first(2)&.join(":")
      }
    end

    def dump_hook_collections(collections, owner)
      repositories = {
        "before_example" => :@before_example_hooks,
        "after_example" => :@after_example_hooks,
        "around_example" => :@around_example_hooks,
        "before_context" => :@before_context_hooks,
        "after_context" => :@after_context_hooks
      }
      repositories.flat_map do |scope, ivar_name|
        repository = collections.instance_variable_get(ivar_name)
        next [] unless repository
        repository.items_and_filters.map do |hook, filter_metadata|
          location = hook.block.source_location
          {
            "scope" => scope,
            "owner" => owner.to_s,
            "filter" => stringify_hash(filter_metadata),
            "hook_class" => hook.class.name,
            "source_location" => location&.first(2)&.join(":")
          }
        end
      end
    end

    def stringify_hash(hash)
      return {} unless hash.is_a?(Hash)
      hash.each_with_object({}) do |(key, value), result|
        result[key.to_s] = json_safe(value)
      end
    end

    def json_safe(value)
      case value
      when Symbol then value.to_s
      when Module, Class then value.name.to_s
      when Hash then stringify_hash(value)
      when Array then value.map { |item| json_safe(item) }
      when TrueClass, FalseClass, NilClass, Integer, Float, String then value
      else value.to_s
      end
    end
  end
end

RSpec.configure do |config|
  config.on_example_group_definition do |group|
    Diag.record("definition", "group_defined",
                group: group,
                user_metadata: group.instance_variable_get(:@user_metadata),
                group_tags: Diag.tag_slice(group.metadata),
                location: group.metadata[:location])

    next unless ENV["DIAG_PREREAD"] == "1"

    group.descendants.each do |descendant|
      Diag.record("preread", "read_group_final_metadata",
                  group: descendant, group_tags: Diag.tag_slice(descendant.metadata))
      descendant.examples.each do |example|
        _all_metadata = example.metadata.to_h
        Diag.record("preread", "read_example_final_metadata",
                    example: example, example_tags: Diag.tag_slice(example.metadata))
      end
    end
  end

  config.before(:suite) do
    Diag.record("audit", "suite_before_audit_start")
    Diag.audit = Diag::Audit.build
    group_count = Diag.audit["groups"].size
    hook_count = Diag.audit["config_hooks"].size +
                 Diag.audit["groups"].sum { |group| group["hooks"].size }
    Diag.record("audit", "suite_before_audit_built",
               groups: group_count, installed_hook_entries: hook_count)
  end

  config.before(:each) do |example|
    Diag.record("execution", "observer_before_each",
                 example: example, example_tags: Diag.tag_slice(example.metadata))
  end

  config.after(:suite) do
    Diag.record("flush", "suite_after_flush")
    Diag.flush!
  end
end
