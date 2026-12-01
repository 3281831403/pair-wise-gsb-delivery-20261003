# frozen_string_literal: true

# Standalone, read-only metadata/filter/hook audit probe for maintainers.
# It has no dependency on the diagnostic lab recorder: copy this file into
# your project at spec/support/ci_metadata_audit.rb and require it from the
# CLI (or .rspec) together with your tag-derivation config.
#
# Run the three entries against the SAME spec files:
#   rspec -r spec/support/ci_slow_tags.rb -r spec/support/ci_metadata_audit.rb \
#         spec/path/to/io_groups_spec.rb --tag slow
#   rspec -r spec/support/ci_slow_tags.rb -r spec/support/ci_metadata_audit.rb \
#         spec/path/to/io_groups_spec.rb --tag '~slow'
#   rspec -r spec/support/ci_slow_tags.rb -r spec/support/ci_metadata_audit.rb \
#         spec/path/to/io_groups_spec.rb
#
# Lines prefixed with `CI_AUDIT|` give the actual group/example metadata
# read after definition, the filter decision (selected=), and every hook
# currently installed in each repository with its tag filter and source
# location. Set CI_METADATA_AUDIT_JSON=tmp/audit.json for a JSON snapshot.
#
# The probe only reads metadata and triggers RSpec's normal lazy prune; it
# never mutates metadata or filters, so it cannot change selection.

require "json"

module CiMetadataAudit
  TAG_KEYS = %i[work slow io_ctx].freeze

  module_function

  def run
    world = RSpec.world
    config = RSpec.configuration
    output = []

    output << "CI_AUDIT| phase=suite_before " \
              "inclusion=#{config.filter_manager.inclusions.rules.inspect} " \
              "exclusion=#{config.filter_manager.exclusions.rules.inspect}"

    registry = world.shared_example_group_registry
    registry.instance_variable_get(:@shared_example_groups).each do |scope, groups_by_name|
      groups_by_name.each do |name, shared_module|
        location = shared_module.definition&.source_location&.first(2)&.join(":")
        output << "CI_AUDIT| shared_context_registered scope=#{scope} name=#{name} " \
                  "metadata=#{shared_module.instance_variable_get(:@metadata).inspect} at=#{location}"
      end
    end

    snapshot_groups = world.all_example_groups.map do |group|
      direct = group.filtered_examples
      group_entry = {
        "group" => group.metadata[:full_description],
        "location" => group.metadata[:location],
        "user_metadata" => stringify(group.instance_variable_get(:@user_metadata)),
        "group_tags" => tag_slice(group.metadata),
        "examples" => group.examples.map do |example|
          {
            "example" => example.metadata[:full_description],
            "location" => example.metadata[:location],
            "tags" => tag_slice(example.metadata),
            "selected" => direct.include?(example)
          }
        end,
        "hooks" => hook_entries(group.hooks, group.metadata[:full_description])
      }

      output << "CI_AUDIT| group #{group_entry["group"]} " \
                "user_metadata=#{group_entry["user_metadata"].inspect} " \
                "group_tags=#{group_entry["group_tags"].inspect} " \
                "location=#{group_entry["location"]}"
      group_entry["examples"].each do |example|
        output << "CI_AUDIT|   example #{example["example"]} selected=#{example["selected"]} " \
                  "tags=#{example["tags"].inspect} location=#{example["location"]}"
      end
      group_entry["hooks"].each { |hook| output << "CI_AUDIT|   hook #{hook.inspect_line}" }
      group_entry
    end

    config_hooks = hook_entries(config.hooks, "RSpec.configuration")
    config_hooks.each { |hook| output << "CI_AUDIT| config_hook #{hook.inspect_line}" }

    puts output

    json_path = ENV["CI_METADATA_AUDIT_JSON"]
    if json_path && !json_path.empty?
      File.write(json_path, JSON.pretty_generate(
        "filter" => {
          "inclusion" => stringify(config.filter_manager.inclusions.rules),
          "exclusion" => stringify(config.filter_manager.exclusions.rules)
        },
        "groups" => snapshot_groups,
        "config_hooks" => config_hooks
      ))
      warn "CI_AUDIT| JSON snapshot written to #{json_path}"
    end
  rescue StandardError => error
    warn "CI_AUDIT| probe failed: #{error.class}: #{error.message}"
    warn error.backtrace.first(8).join("\n")
  end

  def tag_slice(metadata)
    TAG_KEYS.each_with_object({}) do |key, hash|
      hash[key.to_s] = metadata[key] if metadata.key?(key)
    end
  end

  def hook_entries(collections, owner)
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
        location = hook.block.source_location&.first(2)&.join(":")
        Entry.new(scope, owner.to_s, stringify(filter_metadata), hook.class.name, location)
      end
    end
  end

  def stringify(value)
    case value
    when Symbol then value.to_s
    when Module, Class then value.name.to_s
    when Hash then value.each_with_object({}) { |(key, val), hash| hash[key.to_s] = stringify(val) }
    when Array then value.map { |item| stringify(item) }
    else value
    end
  end

  Entry = Struct.new(:scope, :owner, :filter, :hook_class, :source_location) do
    def inspect_line
      "#{scope} owner=#{owner} filter=#{filter.inspect} class=#{hook_class} at=#{source_location}"
    end
  end
end

RSpec.configure do |config|
  config.before(:suite) { CiMetadataAudit.run }
end
