# frozen_string_literal: true

require "yabeda/base_adapter"

# Records every dispatch the public update entries send to an adapter so the
# exact resolved tags, values and call counts can be asserted.
class ByTagAcceptanceRecorder < Yabeda::BaseAdapter
  attr_reader :counter_increments, :gauge_sets, :gauge_increments, :registrations

  def initialize
    super
    @counter_increments = []
    @gauge_sets = []
    @gauge_increments = []
    @registrations = []
  end

  def register_counter!(metric)
    @registrations << [:counter, metric]
  end

  def register_gauge!(metric)
    @registrations << [:gauge, metric]
  end

  def perform_counter_increment!(counter, tags, increment)
    @counter_increments << { metric: counter, tags: tags, increment: increment }
  end

  def perform_gauge_set!(gauge, tags, value)
    @gauge_sets << { metric: gauge, tags: tags, value: value }
  end

  # Returning nil keeps the default "adapter does not implement native gauge
  # increment" behaviour, so Gauge falls back to perform_gauge_set!.
  def perform_gauge_increment!(gauge, tags, increment)
    @gauge_increments << { metric: gauge, tags: tags, increment: increment }
    nil
  end
end

RSpec.describe "`by` tag versus `increment(by:)` shortcut" do
  let(:recorder_one) { ByTagAcceptanceRecorder.new }
  let(:recorder_two) { ByTagAcceptanceRecorder.new }
  let(:default_tags) { { env: "acceptance", team: "core" } }
  let(:by_counter) { Yabeda.labeled.by_tagged_counter }
  let(:plain_counter) { Yabeda.labeled.plain_counter }
  let(:by_gauge) { Yabeda.labeled.by_tagged_gauge }

  before do
    Yabeda.reset!
    Yabeda.register_adapter(:recorder_one, recorder_one)
    Yabeda.register_adapter(:recorder_two, recorder_two)

    # Global configuration entry point: default tag for every metric.
    Yabeda.default_tag(:env, "acceptance")

    # Existing group + configuration entry points: group default tag and the
    # two counters (one declares a business `by` label, the other does not)
    # plus a gauge that also declares `by`.
    Yabeda.configure do
      group :labeled do
        default_tag :team, "core"

        counter :by_tagged_counter, tags: %i[by kind]
        counter :plain_counter, tags: %i[kind]
        gauge :by_tagged_gauge, tags: %i[by]
      end
    end
    Yabeda.configure!
  end

  after { Yabeda.reset! }

  def expect_counter_dispatch(recorder, metric, expected_tags, expected_increment)
    records = recorder.counter_increments.select { |record| record[:metric] == metric }
    expect(records.size).to eq(1)
    expect(records.first[:metric]).to eq(metric)
    expect(records.first[:tags]).to eq(expected_tags)
    expect(records.first[:increment]).to eq(expected_increment)
  end

  def expect_gauge_set_dispatch(recorder, metric, expected_tags, expected_value)
    records = recorder.gauge_sets.select { |record| record[:metric] == metric }
    expect(records.size).to eq(1)
    expect(records.first[:metric]).to eq(metric)
    expect(records.first[:tags]).to eq(expected_tags)
    expect(records.first[:value]).to eq(expected_value)
  end

  it "keeps the no-argument increment-by-one working for both counters" do
    expect(by_counter.increment).to eq(1)
    expect(plain_counter.increment).to eq(1)

    expected_tags = default_tags
    expect_counter_dispatch(recorder_one, by_counter, expected_tags, 1)
    expect_counter_dispatch(recorder_two, by_counter, expected_tags, 1)
    expect_counter_dispatch(recorder_one, plain_counter, expected_tags, 1)
    expect_counter_dispatch(recorder_two, plain_counter, expected_tags, 1)

    expect(by_counter.get(default_tags)).to eq(1)
    expect(plain_counter.get(default_tags)).to eq(1)
  end

  it "treats a lone by: hash as the increment shortcut when by is not a declared tag" do
    expect(plain_counter.increment(by: 5)).to eq(5)

    expect_counter_dispatch(recorder_one, plain_counter, default_tags, 5)
    expect_counter_dispatch(recorder_two, plain_counter, default_tags, 5)
    expect(plain_counter.get(default_tags)).to eq(5)
  end

  it "treats a lone by: hash as a business tag set when the counter declares by" do
    tags = { by: "reader", kind: "purchase" }
    expect(by_counter.increment(tags)).to eq(1)

    expected_tags = default_tags.merge(tags)
    expect_counter_dispatch(recorder_one, by_counter, expected_tags, 1)
    expect_counter_dispatch(recorder_two, by_counter, expected_tags, 1)
    expect(by_counter.get(tags)).to eq(1)
  end

  it "accepts an explicit numeric increment with an empty tags slot on the by-tag counter" do
    expect(by_counter.increment({}, by: 5)).to eq(5)

    expect_counter_dispatch(recorder_one, by_counter, default_tags, 5)
    expect_counter_dispatch(recorder_two, by_counter, default_tags, 5)
    expect(by_counter.get(default_tags)).to eq(5)
  end

  it "keeps an explicit by label and an explicit increment independent in the two-argument form" do
    labeled_tags = { by: "orders", kind: "checkout" }
    expect(by_counter.increment(labeled_tags, by: 7)).to eq(7)

    expected_labeled_tags = default_tags.merge(labeled_tags)
    expect_counter_dispatch(recorder_one, by_counter, expected_labeled_tags, 7)
    expect_counter_dispatch(recorder_two, by_counter, expected_labeled_tags, 7)
    expect(by_counter.get(labeled_tags)).to eq(7)

    plain_tags = { kind: "payments" }
    expect(plain_counter.increment(plain_tags, by: 3)).to eq(3)

    expected_plain_tags = default_tags.merge(plain_tags)
    expect_counter_dispatch(recorder_one, plain_counter, expected_plain_tags, 3)
    expect_counter_dispatch(recorder_two, plain_counter, expected_plain_tags, 3)
    expect(plain_counter.get(plain_tags)).to eq(3)
  end

  it "supports string-keyed by labels through the explicit tags slot symmetrically" do
    string_tags = { "by" => "reader" }
    expect(by_counter.increment(string_tags, by: 2)).to eq(2)
    expect(by_counter.get(string_tags)).to eq(2)

    expected_tags = default_tags.merge(string_tags)
    expect_counter_dispatch(recorder_one, by_counter, expected_tags, 2)
    expect_counter_dispatch(recorder_two, by_counter, expected_tags, 2)

    expect(by_gauge.decrement(string_tags, by: 2)).to eq(-2)
    expect(by_gauge.get(string_tags)).to eq(-2)
    expect(recorder_one.gauge_increments.first[:tags]).to eq(expected_tags)
    expect(recorder_one.gauge_increments.first[:increment]).to eq(-2)
    expect(recorder_one.gauge_sets.first[:tags]).to eq(expected_tags)
    expect(recorder_one.gauge_sets.first[:value]).to eq(-2)
    expect(recorder_two.gauge_increments.first[:increment]).to eq(-2)
    expect(recorder_two.gauge_sets.first[:value]).to eq(-2)
  end

  it "delivers default-merged tags and the gauge value to both recorders with one dispatch each" do
    call_tags = { by: "dashboard" }
    expect(by_gauge.set(call_tags, 42)).to eq(42)

    expected_tags = default_tags.merge(call_tags)
    expect_gauge_set_dispatch(recorder_one, by_gauge, expected_tags, 42)
    expect_gauge_set_dispatch(recorder_two, by_gauge, expected_tags, 42)
    expect(by_gauge.get(call_tags)).to eq(42)

    expect(recorder_one.registrations).to include([:gauge, by_gauge])
    expect(recorder_two.registrations).to include([:gauge, by_gauge])
  end

  it "lets call-time tags override group defaults while keeping untouched defaults" do
    call_tags = { team: "edge", by: "dashboard" }
    by_gauge.set(call_tags, 9)

    expected_tags = { env: "acceptance", team: "edge", by: "dashboard" }
    expect_gauge_set_dispatch(recorder_one, by_gauge, expected_tags, 9)
    expect_gauge_set_dispatch(recorder_two, by_gauge, expected_tags, 9)
    expect(by_gauge.get(call_tags)).to eq(9)
  end

  it "accepts a gauge set request built from the default tags and a value" do
    expect(by_gauge.set(default_tags, 7)).to eq(7)

    expect_gauge_set_dispatch(recorder_one, by_gauge, default_tags, 7)
    expect_gauge_set_dispatch(recorder_two, by_gauge, default_tags, 7)
    expect(recorder_one.gauge_sets.size).to eq(1)
    expect(recorder_two.gauge_sets.size).to eq(1)
    expect(by_gauge.get(default_tags)).to eq(7)
  end

  it "reports an ambiguous call before touching adapters and keeps delivered tags isolated from the borrowed hash" do
    borrowed_tags = { by: 5, kind: "checkout" }

    expect do
      plain_counter.increment(borrowed_tags)
    end.to raise_error(ArgumentError, /ambiguous increment arguments/)

    aggregate_failures do
      expect(recorder_one.counter_increments).to be_empty
      expect(recorder_two.counter_increments).to be_empty
      expect(recorder_one.gauge_sets).to be_empty
      expect(recorder_two.gauge_sets).to be_empty
      expect(plain_counter.get({ kind: "checkout" })).to be_nil
    end

    # Reuse the very same hash object after changing its content.
    borrowed_tags.delete(:by)
    borrowed_tags[:kind] = "purchase"

    expect(plain_counter.increment(borrowed_tags)).to eq(1)

    expected_tags = default_tags.merge(kind: "purchase")
    expect_counter_dispatch(recorder_one, plain_counter, expected_tags, 1)
    expect_counter_dispatch(recorder_two, plain_counter, expected_tags, 1)
    expect(plain_counter.get({ kind: "purchase" })).to eq(1)

    delivered_tags = recorder_one.counter_increments.first[:tags]
    expect(delivered_tags).not_to be(borrowed_tags)

    # Mutating the borrowed hash after delivery must not rewrite delivered data.
    borrowed_tags[:kind] = "mutated"
    borrowed_tags[:later] = "injected"

    expect(delivered_tags).to eq(default_tags.merge(kind: "purchase"))
    expect(delivered_tags).not_to have_key(:later)
    expect(recorder_two.counter_increments.first[:tags]).to eq(default_tags.merge(kind: "purchase"))
    expect(plain_counter.get({ kind: "purchase" })).to eq(1)
    expect(plain_counter.get({ kind: "mutated" })).to be_nil
  end

  it "raises on a non-numeric explicit increment without any adapter output" do
    expect do
      by_counter.increment({ by: "orders" }, by: "seven")
    end.to raise_error(ArgumentError, /increment value must be numeric/)

    expect(recorder_one.counter_increments).to be_empty
    expect(recorder_two.counter_increments).to be_empty
  end
end
