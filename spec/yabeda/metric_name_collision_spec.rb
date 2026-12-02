# frozen_string_literal: true

RSpec.describe "Metric shortcut name collisions" do
  let(:adapter) { Yabeda::TestAdapter.instance }

  before do
    Yabeda.register_adapter(:test, adapter)
    adapter.reset!
  end

  shared_examples "colliding group metrics" do
    it "keeps both metrics accessible through their groups" do
      expect(Yabeda.job_io.done).to be_a(Yabeda::Counter)
      expect(Yabeda.job.io_done).to be_a(Yabeda::Counter)
      expect(Yabeda.job_io.done).not_to equal(Yabeda.job.io_done)
    end

    it "keeps both identities in the metrics registry" do
      expect(Yabeda.metrics[[:job_io, :done]]).to equal(Yabeda.job_io.done)
      expect(Yabeda.metrics[[:job, :io_done]]).to equal(Yabeda.job.io_done)
    end

    it "raises an error naming the ambiguity and the involved groups on shortcut access" do
      expect { Yabeda.job_io_done }.to raise_error(Yabeda::AmbiguousMetricNameError) do |error|
        expect(error.message).to include("job_io.done").and include("job.io_done")
      end
    end

    it "reports values of both metrics to the adapter as separate objects" do
      Yabeda.job_io.done.increment({}, by: 2)
      Yabeda.job.io_done.increment({}, by: 5)

      aggregate_failures do
        expect(Yabeda.job_io.done.get).to eq(2)
        expect(Yabeda.job.io_done.get).to eq(5)
        expect(adapter.counters[Yabeda.job_io.done][{}]).to eq(2)
        expect(adapter.counters[Yabeda.job.io_done][{}]).to eq(5)
      end
    end

    it "registers both metrics in adapters as separate objects" do
      expect(adapter.counters.keys).to include(Yabeda.job_io.done, Yabeda.job.io_done)
    end
  end

  context "when group name and metric name collide with another group and metric" do
    context "with job_io/done declared before job/io_done" do
      before do
        Yabeda.configure do
          group(:job_io) { counter :done }
          group(:job) { counter :io_done }
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end

      include_examples "colliding group metrics"
    end

    context "with job/io_done declared before job_io/done" do
      before do
        Yabeda.configure do
          group(:job) { counter :io_done }
          group(:job_io) { counter :done }
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end

      include_examples "colliding group metrics"
    end
  end

  context "when the same metric is legitimately redeclared within the same group" do
    before do
      Yabeda.configure do
        group(:job_io) { counter :done }
        group(:job_io) { counter :done }
      end
    end

    it "does not raise an error" do
      expect { Yabeda.configure! }.not_to raise_error
    end

    it "keeps the shortcut and group accessors working" do
      Yabeda.configure! unless Yabeda.already_configured?
      Yabeda.job_io_done.increment({}, by: 2)

      expect(Yabeda.job_io.done.get).to eq(2)
    end
  end

  context "when the shortcut name is already taken by a top-level metric" do
    before do
      Yabeda.configure do
        counter :job_io_done
        group(:job_io) { counter :done }
      end
      Yabeda.configure! unless Yabeda.already_configured?
    end

    it "raises an error mentioning the top-level metric and the group on shortcut access" do
      expect { Yabeda.job_io_done }.to raise_error(Yabeda::AmbiguousMetricNameError) do |error|
        expect(error.message).to include("top-level").and include("job_io")
      end
    end

    it "keeps both identities in the metrics registry" do
      expect(Yabeda.metrics[[nil, :job_io_done]]).to be_a(Yabeda::Counter)
      expect(Yabeda.metrics[[:job_io, :done]]).to be_a(Yabeda::Counter)
    end

    it "keeps the grouped metric working through its group" do
      Yabeda.job_io.done.increment({}, by: 2)

      aggregate_failures do
        expect(Yabeda.job_io.done.get).to eq(2)
        expect(adapter.counters[Yabeda.job_io.done][{}]).to eq(2)
      end
    end
  end

  context "with a metric that never collided" do
    before do
      Yabeda.configure do
        group(:job) { counter :finished }
      end
      Yabeda.configure! unless Yabeda.already_configured?
    end

    it "is accessible through the shortcut, the group, and the registry" do
      aggregate_failures do
        expect(Yabeda.job_finished).to equal(Yabeda.job.finished)
        expect(Yabeda.metrics[[:job, :finished]]).to equal(Yabeda.job_finished)
      end
    end

    it "reports values to the adapter under the same object" do
      Yabeda.job_finished.increment({}, by: 2)

      aggregate_failures do
        expect(Yabeda.job.finished.get).to eq(2)
        expect(adapter.counters[Yabeda.job.finished][{}]).to eq(2)
      end
    end
  end
end
