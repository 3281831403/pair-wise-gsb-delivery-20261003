# frozen_string_literal: true

# The single fixed fixture used by every filter entry and every timing round.
#
# Fixture tree:
#   RSpec.describe "Io work family", work: :io        <- Io parent (work -> derived slow)
#     include_context "io_shared" (parent mode)        <- context tag + hooks source
#     it "io-parent-direct example"
#     describe "plain Io subgroup"                      <- untagged Io child
#       it "plain io example one"
#       it "plain io example two"
#       include_context "io_shared" (late_child mode)  <- timing round 2
#     describe "slow-cancelled Io subgroup", slow: false  <- explicit opt-out
#       it "opted-out io example"
#   RSpec.describe "Cpu control family", work: :cpu    <- control group
#     describe "plain Cpu subgroup"
#       it "cpu example one"

require_relative "support/diag_recorder" unless defined?(Diag)

TIMING = ENV.fetch("DIAG_CONTEXT_TIMING", "parent")

Diag.record("spec_load", "spec_file_loaded", file: __FILE__, timing: TIMING)

RSpec.describe "Io work family", work: :io do
  if TIMING == "parent"
    # Round 1: context is registered via -r before spec load and included at
    # the top of the Io parent body, so its tags merge into the parent
    # metadata before any child group/example snapshot is built.
    include_context "io_shared"
  end

  it "io-parent-direct example" do |example|
    Diag.record("example_body", "example_executed",
                identity: "Io work family / io-parent-direct",
                tags: Diag.tag_slice(example.metadata))
    expect(1 + 1).to eq(2)
  end

  describe "plain Io subgroup" do
    it "plain io example one" do |example|
      Diag.record("example_body", "example_executed",
                  identity: "plain Io subgroup / one",
                  tags: Diag.tag_slice(example.metadata))
      expect(true).to be(true)
    end

    it "plain io example two" do |example|
      Diag.record("example_body", "example_executed",
                  identity: "plain Io subgroup / two",
                  tags: Diag.tag_slice(example.metadata))
      expect("io").to match(/io/)
    end

    if TIMING == "late_child"
      # Round 2: registration/inclusion timing moved to AFTER this subgroup's
      # example metadata snapshots were created. The context tag is merged
      # late (update_inherited_metadata) and only reaches this branch; the
      # derived slow tag still reaches every Io branch from the parent.
      include_context "io_shared"
    end
  end

  describe "slow-cancelled Io subgroup", slow: false do
    it "opted-out io example" do |example|
      Diag.record("example_body", "example_executed",
                  identity: "slow-cancelled Io subgroup / opted-out",
                  tags: Diag.tag_slice(example.metadata))
      expect(false).not_to be(true)
    end
  end

  if TIMING == "skip"
    # Timing probe: the context support file is loaded (so the name exists
    # in the registry) but inclusion never happens in this tree. The shared
    # block is therefore never evaluated and its hooks are never installed.
    Diag.record("context_registration", "context_inclusion_skipped",
                name: "io_shared", timing: TIMING)
  end
end

RSpec.describe "Cpu control family", work: :cpu do
  describe "plain Cpu subgroup" do
    it "cpu example one" do |example|
      Diag.record("example_body", "example_executed",
                  identity: "Cpu control family / one",
                  tags: Diag.tag_slice(example.metadata))
      expect(10 / 2).to eq(5)
    end
  end
end
