# frozen_string_literal: true

# CI tag-derivation configuration under diagnosis.
#
# This is the "CI 筛选配置": it derives `slow` metadata for every group or
# example carrying `work: :io` via RSpec's public derived-metadata API.
#
# Precedence rule implemented here (the recommended write-back shape):
# an explicit `slow: false` in the user metadata wins over the derived
# value, because derived blocks run AFTER the group/example user metadata
# has been merged and this block skips keys the user already set to false.

require_relative "diag_recorder" unless defined?(Diag)

RSpec.configure do |config|
  config.define_derived_metadata do |metadata|
    work = metadata[:work]
    has_explicit_slow = metadata.key?(:slow)
    explicit_slow = metadata[:slow]

    Diag.record("derived", "derived_metadata_block_run",
                scope: metadata.key?(:example_group) ? "example" : "group",
                description: metadata[:full_description],
                work: work,
                slow_before: explicit_slow,
                explicit_slow_key: has_explicit_slow)

    next unless work == :io

    if has_explicit_slow && !explicit_slow
      Diag.record("derived", "slow_derivation_respects_explicit_false",
                  description: metadata[:full_description])
      next
    end

    metadata[:slow] = true
    Diag.record("derived", "slow_tag_derived_from_work_io",
                description: metadata[:full_description], slow_after: true)
  end

  # Global CI hooks filtered by the derived tag. They are registered once on
  # the configuration and copied into the top-level family group's hook
  # repository during configure_group; scheduling matches against the
  # RUNNING example's metadata snapshot.
  config.before(:each, slow: true) do |example|
    Diag.hook_fire("cfg:slow:before_each", example)
  end

  config.after(:each, slow: true) do |example|
    Diag.hook_fire("cfg:slow:after_each", example)
  end

  # A global hook filtered by the tag contributed by the shared context.
  # It is installed for every family but only scheduled for examples whose
  # own metadata actually carries io_ctx: true at execution time.
  config.before(:each, io_ctx: true) do |example|
    Diag.hook_fire("cfg:io_ctx:before_each", example)
  end

  # Context-scope variant: matching uses the GROUP metadata (live hash),
  # not the selected example snapshot.
  config.before(:context, slow: true) do |group_instance|
    Diag.hook_fire("cfg:slow:before_context", group_instance)
  end
end
