# frozen_string_literal: true

RSpec.describe Dry::System::ProviderRestart do
  describe ".Event" do
    subject(:event) {
      described_class::Event.new(
        phase: :start, provider: :db, status: :failed, details: {error: "IOError"}
      )
    }

    it "renders as a single parseable line" do
      expect(event.to_s).to eq "provider=db phase=start status=failed error=IOError"
    end

    it "keeps values free of whitespace so the line stays splittable" do
      event = described_class::Event.new(
        phase: :start, provider: :db, status: :blocked,
        details: {blocked_by: "db, cache", note: "two words"}
      )

      expect(event.to_s.split).to eq %w[
        provider=db phase=start status=blocked blocked_by=db,_cache note=two_words
      ]
    end

    it "compares by phase, provider and status" do
      expect(event).to eq described_class::Event.new(phase: :start, provider: :db, status: :failed)
    end
  end

  describe ".Result" do
    let(:plan) {
      described_class::Plan.new(
        requested: [:db],
        stop_order: [:reporting, :db],
        start_order: [:db, :reporting],
        untouched: [:logger]
      )
    }

    let(:error) { IOError.new("connection refused") }

    subject(:result) {
      described_class::Result.new(
        plan: plan,
        events: [
          described_class::Event.new(phase: :stop, provider: :reporting, status: :ok),
          described_class::Event.new(phase: :stop, provider: :db, status: :ok),
          described_class::Event.new(phase: :start, provider: :db, status: :failed),
          described_class::Event.new(
            phase: :start, provider: :reporting, status: :blocked, details: {blocked_by: "db"}
          )
        ],
        failures: [described_class::Failure.new(provider: :db, phase: :start, error: error)],
        stopped: %i[reporting db],
        started: [],
        blocked: [:reporting],
        available: [:logger]
      )
    }

    it "is not successful and exposes the failing phase and provider" do
      expect(result).to be_failure
      expect(result.failure_phase).to eq :start
      expect(result.failed_provider).to eq :db
      expect(result.error).to eq error
    end

    it "delegates the ordering to its plan" do
      expect(result.stop_order).to eq %i[reporting db]
      expect(result.start_order).to eq %i[db reporting]
      expect(result.untouched).to eq [:logger]
    end

    it "groups the executed transitions per provider" do
      expect(result.trail).to eq(
        reporting: [[:stop, :ok], [:start, :blocked]],
        db: [[:stop, :ok], [:start, :failed]]
      )
    end

    it "reports which providers are still usable" do
      expect(result.available).to eq [:logger]
      expect(result.available?(:logger)).to be true
      expect(result.available?(:db)).to be false
    end
  end

  describe ".Plan" do
    subject(:plan) {
      described_class::Plan.new(
        requested: [:db],
        stop_order: %i[reporting db],
        start_order: %i[db reporting],
        untouched: [:logger]
      )
    }

    it "is enumerable through its start order" do
      expect(plan.providers).to eq %i[db reporting]
      expect(plan.include?("reporting")).to be true
      expect(plan.include?(:logger)).to be false
    end
  end
end