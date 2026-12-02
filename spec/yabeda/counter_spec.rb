# frozen_string_literal: true

RSpec.describe Yabeda::Counter do
  subject(:increment_counter) { counter.increment(tags, by: metric_value) }

  let(:tags) { { foo: "bar" } }
  let(:metric_value) { 10 }
  let(:adapter) { instance_double(Yabeda::BaseAdapter, perform_counter_increment!: true, register!: true) }
  let(:counter) { Yabeda.test_counter }

  before do
    Yabeda.register_adapter(:test_adapter, adapter)
    Yabeda.configure do
      counter :test_counter
    end
    Yabeda.configure! unless Yabeda.already_configured?
  end

  it { expect(increment_counter).to eq(metric_value) }

  it "increments counter with empty tags if tags are not provided" do
    expect { counter.increment }.to change { counter.get({}) || 0 }.by(1)
  end

  it "execute perform_counter_increment!" do
    increment_counter
    expect(adapter).to have_received(:perform_counter_increment!).with(counter, tags, metric_value)
  end

  it "is threadsafe" do
    aggregate_failures do
      threads = 20.times.map { Thread.new { 1000.times { counter.increment({}, by: 1) && sleep(0.0001) } } }
      threads.each(&:join)
      expect(counter.get({})).to eq(20_000)
    end
  end

  context "with adapter option" do
    let(:another_adapter) { instance_double(Yabeda::BaseAdapter, perform_counter_increment!: true, register!: true) }
    let(:counter) { Yabeda.counter_with_adapter }

    before do
      Yabeda.register_adapter(:another_adapter, another_adapter)

      Yabeda.configure do
        counter :counter_with_adapter, adapter: :test_adapter
      end
      Yabeda.configure! unless Yabeda.already_configured?
    end

    it "execute perform_counter_increment! with name :test_adapter" do
      increment_counter

      aggregate_failures do
        expect(adapter).to have_received(:perform_counter_increment!).with(counter, tags, metric_value)
        expect(another_adapter).not_to have_received(:perform_counter_increment!)
      end
    end
  end

  context "with call .adapter method" do
    let(:tags) { { type: "champignon" } }
    let(:counter) { Yabeda.mushrooms.champignon_counter }
    let(:basket_adapter) { instance_double(Yabeda::BaseAdapter, perform_counter_increment!: true, register!: true) }

    before do
      Yabeda.register_adapter(:basket_adapter, basket_adapter)
    end

    it "raises an error using include_group construction without adapter_names args" do
      expect do
        Yabeda.configure do
          group :mushrooms do
            counter :champignon_counter
          end

          adapter { include_group :mushrooms }
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end.to raise_error(Yabeda::ConfigurationError, "Adapter limitation can't be defined without adapter_names")
    end

    it "raises an error using adapter construction into the group block without adapter_names args" do
      expect do
        Yabeda.configure do
          group :mushrooms do
            adapter
            counter :champignon_counter
          end
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end.to raise_error(Yabeda::ConfigurationError, "Adapter limitation can't be defined without adapter_names")
    end

    context "when call .adapter method in outside of group" do
      before do
        Yabeda.configure do
          group :mushrooms do
            counter :champignon_counter
          end

          adapter :basket_adapter do
            include_group :mushrooms
          end
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end

      it "execute perform_counter_increment! with name :basket_adapter" do
        increment_counter

        aggregate_failures do
          expect(basket_adapter).to have_received(:perform_counter_increment!).with(counter, tags, metric_value)
          expect(adapter).not_to have_received(:perform_counter_increment!)
        end
      end
    end

    context "when call adapter method in inside of group" do
      before do
        Yabeda.configure do
          group :mushrooms do
            adapter :basket_adapter
            counter :champignon_counter
          end
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end

      it "execute perform_counter_increment! with name :basket_adapter" do
        increment_counter

        aggregate_failures do
          expect(basket_adapter).to have_received(:perform_counter_increment!).with(counter, tags, metric_value)
          expect(adapter).not_to have_received(:perform_counter_increment!)
        end
      end
    end
  end

  context "with mutable tag values" do
    let(:region) { "east".dup }
    let(:recorded_tags) { [] }
    let(:adapter) do
      collected_tags = recorded_tags
      Class.new(Yabeda::BaseAdapter) do
        def register_counter!(_metric); end

        define_method(:perform_counter_increment!) do |_counter, tags, _increment|
          collected_tags << tags
        end
      end.new
    end
    let(:mutating_adapter) do
      collected_tags = recorded_tags
      Class.new(Yabeda::BaseAdapter) do
        def register_counter!(_metric); end

        define_method(:perform_counter_increment!) do |_counter, tags, _increment|
          tags[:region].replace("mutated")
          collected_tags << tags
        end
      end.new
    end

    it "snapshots label values for metrics and adapters" do
      counter.increment(region: region)
      region.replace("west")
      counter.increment(region: region)

      aggregate_failures do
        expect(recorded_tags.map { |tags| tags[:region] }).to eq(%w[east west])
        expect(counter.get(region: "east".dup)).to eq(1)
        expect(counter.get(region: "west".dup)).to eq(1)
      end
    end

    it "accumulates into an existing series for equal independently created strings" do
      counter.increment(region: region)
      counter.increment(region: "east".dup)

      expect(counter.get(region: "east".dup)).to eq(2)
    end

    it "does not let adapters mutate labels seen by other adapters or the metric" do
      Yabeda.register_adapter(:mutating_adapter, mutating_adapter)

      counter.increment(region: "east".dup)

      aggregate_failures do
        expect(recorded_tags.map { |tags| tags[:region] }).to match_array(%w[east mutated])
        expect(counter.get(region: "east".dup)).to eq(1)
      end
    end
  end
end
