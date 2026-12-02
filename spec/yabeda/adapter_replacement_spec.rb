# frozen_string_literal: true

# Adapter that records every metric registration and reading for later inspection.
# It can be configured to fail registration of chosen metrics to simulate a replacement
# that cannot take over an already registered metric.
class RecordingAdapter < Yabeda::BaseAdapter
  attr_reader :registrations, :increments, :gauge_sets, :histogram_measures, :summary_observations

  def initialize(fail_on: [], history: nil)
    super()
    @fail_on = Array(fail_on)
    @history = history
    @registrations = []
    @increments = []
    @gauge_sets = []
    @histogram_measures = []
    @summary_observations = []
  end

  def register!(metric)
    raise "cannot register metric #{metric.inspect}" if @fail_on.include?(metric)

    @registrations << metric
    @history&.<< [:register, object_id, metric]
    super
  end

  def register_counter!(_metric); end

  def register_gauge!(_metric); end

  def register_histogram!(_metric); end

  def register_summary!(_metric); end

  def perform_counter_increment!(counter, tags, increment)
    @increments << [counter, tags, increment]
    @history&.<< [:increment, object_id, counter]
  end

  def perform_gauge_set!(gauge, tags, value)
    @gauge_sets << [gauge, tags, value]
  end

  def perform_histogram_measure!(histogram, tags, value)
    @histogram_measures << [histogram, tags, value]
  end

  def perform_summary_observe!(summary, tags, value)
    @summary_observations << [summary, tags, value]
  end

  def increment_count(metric)
    @increments.count { |counter, _tags, _increment| counter == metric }
  end
end

RSpec.describe "replacing an adapter" do
  let(:call_history) { [] }
  let(:ops_old) { RecordingAdapter.new(history: call_history) }
  let(:ops_new) { RecordingAdapter.new(history: call_history) }
  let(:mail_adapter) { RecordingAdapter.new(history: call_history) }

  let(:ops_counter) { Yabeda.ops_only_counter }
  let(:everywhere_counter) { Yabeda.everywhere_counter }
  let(:mail_counter) { Yabeda.mail_group.mail_only_counter }

  before do
    Yabeda.configure do
      counter :ops_only_counter, adapter: :ops
      counter :everywhere_counter

      group :mail_group do
        adapter :mail
        counter :mail_only_counter
      end
    end

    Yabeda.register_adapter(:ops, ops_old)
    Yabeda.register_adapter(:mail, mail_adapter)
    Yabeda.configure!
  end

  describe "successful replacement" do
    before do
      ops_counter.increment({}, by: 1)
      Yabeda.register_adapter(:ops, ops_new)
      ops_counter.increment({}, by: 1)
      everywhere_counter.increment({}, by: 1)
      mail_counter.increment({}, by: 1)
    end

    it "keeps already sent readings on the retired instance and does not replay them" do
      expect(ops_old.increment_count(ops_counter)).to eq(1)
    end

    it "registers every metric of the new instance before it receives readings" do
      expect(ops_new.registrations).to include(ops_counter, everywhere_counter)
      events = call_history.select { |_kind, oid, metric| oid == ops_new.object_id && metric == ops_counter }
      expect(events.map(&:first)).to eq(%i[register increment])
    end

    it "sends the next increment of the adapter-limited counter to the new instance" do
      expect(ops_new.increment_count(ops_counter)).to eq(1)
    end

    it "keeps sending metrics without adapter limitation to every currently registered adapter" do
      # The only everywhere increment happens after replacement, so the retired instance must not see it
      expect(ops_old.increment_count(everywhere_counter)).to eq(0)
      expect(ops_new.increment_count(everywhere_counter)).to eq(1)
      expect(mail_adapter.increment_count(everywhere_counter)).to eq(1)
    end

    it "keeps group-level adapter limitation and never routes the mail metric to ops adapters" do
      expect(mail_adapter.increment_count(mail_counter)).to eq(1)
      expect(ops_old.increment_count(mail_counter)).to eq(0)
      expect(ops_new.increment_count(mail_counter)).to eq(0)
    end

    it "does not make the replacement register metrics limited to other backends" do
      expect(ops_new.registrations).not_to include(mail_counter)
      expect(mail_adapter.registrations).to include(mail_counter)
    end

    it "preserves the group-level access through the named group" do
      expect(Yabeda.mail_group.mail_only_counter).to be(mail_counter)
    end
  end

  describe "failed replacement" do
    let(:ops_new) { RecordingAdapter.new(fail_on: everywhere_counter) }

    it "raises and keeps the old instance registered without partial switchover" do
      expect { Yabeda.register_adapter(:ops, ops_new) }.to raise_error(/cannot register metric/)

      expect(Yabeda.adapters[:ops]).to be(ops_old)
    end

    it "still sends every reading to the retired-but-active instance after the failed switch" do
      expect { Yabeda.register_adapter(:ops, ops_new) }.to raise_error(/cannot register metric/)

      ops_counter.increment({}, by: 1)
      everywhere_counter.increment({}, by: 1)

      aggregate_failures do
        expect(ops_old.increment_count(ops_counter)).to eq(1)
        expect(ops_old.increment_count(everywhere_counter)).to eq(1)
        expect(ops_new.increment_count(ops_counter)).to eq(0)
        expect(ops_new.increment_count(everywhere_counter)).to eq(0)
      end
    end

    it "can be retried with the same configuration once a healthy instance is provided" do
      expect { Yabeda.register_adapter(:ops, ops_new) }.to raise_error(/cannot register metric/)

      healthy = RecordingAdapter.new
      Yabeda.register_adapter(:ops, healthy)
      ops_counter.increment({}, by: 1)

      expect(Yabeda.adapters[:ops]).to be(healthy)
      expect(healthy.increment_count(ops_counter)).to eq(1)
      expect(ops_old.increment_count(ops_counter)).to eq(0)
    end
  end
end
