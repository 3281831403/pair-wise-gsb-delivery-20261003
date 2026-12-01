# frozen_string_literal: true

# Shared IO context: the second source of tags and hooks in the scenario.
#
# `RSpec.shared_context` metadata (`slow: true, io_ctx: true`) is stored on
# the SharedExampleGroupModule at registration time. When `include_context`
# evaluates the module's `included` callback,
# SharedExampleGroupModule#include_in calls
# ExampleGroup.update_inherited_metadata, merging these tags into the host
# group and recursively into already-defined examples/children. The block
# itself is then class_exec'd in the host group, which installs the hooks
# below as owned hooks of that group.

require_relative "diag_recorder" unless defined?(Diag)

Diag.record("context_registration", "shared_context_registered",
            name: "io_shared",
            metadata: { slow: true, io_ctx: true },
            file: __FILE__)

RSpec.shared_context "io_shared", slow: true, io_ctx: true do
  Diag.record("context_registration", "shared_context_block_evaluated",
              name: "io_shared",
              host_group: self.name)

  before(:context) do |group_instance|
    Diag.hook_fire("ctx:io:before_context", group_instance)
  end

  before(:each) do |example|
    Diag.hook_fire("ctx:io:before_each", example)
  end

  after(:each) do |example|
    Diag.hook_fire("ctx:io:after_each", example)
  end

  # Owned hook carrying its own tag filter. It lives on whatever group
  # includes the context and is matched against each example metadata.
  before(:each, io_ctx: true) do |example|
    Diag.hook_fire("ctx:io:tagged_io_ctx_before", example)
  end
end
