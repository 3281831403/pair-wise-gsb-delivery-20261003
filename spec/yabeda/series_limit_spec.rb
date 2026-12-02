# frozen_string_literal: true

class SeriesLimitRecordingAdapter < Yabeda::BaseAdapter
  attr_reader :events

  def initialize
    super
    @events = []
  end

  def register_counter!(_metric); end

  def perform_counter_increment!(counter, tags, increment)
    @events << [counter, tags.dup, increment]
  end
end

RSpec.describe "counter series limit" do
  let(:first_adapter) { SeriesLimitRecordingAdapter.new }
  let(:second_adapter) { SeriesLimitRecordingAdapter.new }
  let(:counter) { Yabeda.shop_purchases }

  before do
    Yabeda.register_adapter(:first, first_adapter)
    Yabeda.register_adapter(:second, second_adapter)

    Yabeda.configure do
      group :shop do
        default_tag :shard, "west"
        counter :purchases, tags: %i[user shard], series_limit: 2
      end
    end
    Yabeda.configure! unless Yabeda.already_configured?
  end

  let(:west_a) { { shard: "west", user: "a" } }
  let(:west_b) { { shard: "west", user: "b" } }
  let(:west_c) { { shard: "west", user: "c" } }

  it "keeps accumulating already accepted label sets" do
    expect(counter.increment({ user: "a" }, by: 1)).to eq(1)
    expect(counter.increment({ user: "a" }, by: 1)).to eq(2)
    expect(counter.get(west_a)).to eq(2)
  end

  it "rejects a new series beyond the limit with a checkable result" do
    counter.increment({ user: "a" })
    counter.increment({ user: "b" })
    result = counter.increment({ user: "c" })

    expect(result).to be_a(Yabeda::Counter::RejectedIncrement)
    expect(result).to be_rejected
    expect(result).not_to be_accepted
    expect(result.tags).to eq(west_c)
    expect(result.series_limit).to eq(2)
  end

  it "does not store the rejected series locally" do
    counter.increment({ user: "a" })
    counter.increment({ user: "b" })
    counter.increment({ user: "c" })

    expect(counter.get(west_c)).to be_nil
    expect(counter.values.keys).to match_array([west_a, west_b])
  end

  it "does not notify any adapter about the rejected series" do
    counter.increment({ user: "a" })
    counter.increment({ user: "b" })
    counter.increment({ user: "c" })
    counter.increment({ user: "a" })

    [first_adapter, second_adapter].each do |adapter|
      tags = adapter.events.map { |_metric, label_set, _increment| label_set }
      expect(tags).to contain_exactly(west_a, west_b, west_a)
      expect(tags).not_to include(west_c)
    end
  end

  it "bases the quota on the fully resolved tags, honoring label precedence" do
    expect(counter.increment({ shard: "west", user: "b" })).to eq(1)

    Yabeda.with_tags(shard: "east") do
      result = counter.increment({ user: "b" })
      expect(result).to be_a(Yabeda::Counter::RejectedIncrement)
      expect(result.tags).to eq(shard: "east", user: "b")
    end
  end

  it "treats explicit tags given in a different key order as the same series" do
    counter.increment({ user: "b" })
    result = counter.increment({ shard: "west", user: "b" }, by: 1)

    expect(result).to eq(2)
    expect(counter.values.size).to eq(1)
  end

  context "without a configured limit" do
    let(:counter) { Yabeda.shop_unbounded }

    before do
      Yabeda.configure do
        group :shop do
          counter :unbounded, tags: %i[user]
        end
      end
      Yabeda.configure! unless Yabeda.already_configured?
    end

    it "accepts any number of distinct series and returns values" do
      results = Array.new(3) { |index| counter.increment({ user: "user#{index}" }) }

      expect(results).to eq([1, 1, 1])
      expect(counter.values.size).to eq(3)
    end
  end

  context "when two new combos race for the last available slot" do
    let(:counter) { Yabeda.shop_race }

    before do
      Yabeda.configure do
        group :shop do
          counter :race, tags: %i[user], series_limit: 2
        end
      end
      Yabeda.configure! unless Yabeda.already_configured?

      counter.increment({ user: "first" }) # leaves exactly one slot
    end

    it "accepts only one of them and explicitly rejects the other" do
      barrier = Queue.new
      outcomes = []
      mutex = Mutex.new
      threads = %w[second third].map do |user|
        Thread.new do
          barrier.pop
          mutex.synchronize { outcomes << counter.increment({ user: user }) }
        end
      end
      2.times { barrier.push(:go) }
      threads.each(&:join)

      accepted = outcomes.reject { |result| result.is_a?(Yabeda::Counter::RejectedIncrement) }
      rejected = outcomes.select { |result| result.is_a?(Yabeda::Counter::RejectedIncrement) }
      expect(accepted.size).to eq(1)
      expect(rejected.size).to eq(1)
      expect(counter.values.size).to eq(2)
    end
  end
end
