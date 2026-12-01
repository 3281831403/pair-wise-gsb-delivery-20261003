# frozen_string_literal: true

# Extreme timing failure probe: this file includes "io_shared" while the
# shared-context support file is NOT passed via -r, so the registry has no
# such context at inclusion time. RSpec raises
# ArgumentError "Could not find shared context" while loading spec files;
# none of the context hooks can ever be installed. The runner expects a
# non-zero exit and captures console.log as the evidence.

require_relative "support/diag_recorder" unless defined?(Diag)

Diag.record("spec_load", "missing_context_spec_loaded", file: __FILE__)

RSpec.describe "Timing probe: context included before registration" do
  include_context "io_shared"

  it "cannot run because the context lookup fails at load time" do
    expect(true).to be(true)
  end
end
