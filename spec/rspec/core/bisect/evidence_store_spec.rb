require 'rspec/core/bisect/utilities'

module RSpec::Core
  RSpec.describe Bisect::EvidenceStore do
    let(:subset) { %w[1.rb[1:1]] }

    def outcome(verdict)
      results = Bisect::ExampleSetDescriptor.new(subset, [])
      Bisect::RunOutcome.new(verdict, results, nil)
    end

    it 'starts inconclusive until enough agreeing evidence is gathered' do
      store = described_class.new(100, 3)

      expect(store.verdict_for(subset)).to eq(:inconclusive)

      store.record(subset, outcome(:original_failure))
      expect(store.verdict_for(subset)).to eq(:inconclusive)

      store.record(subset, outcome(:original_failure))
      store.record(subset, outcome(:original_failure))
      expect(store.verdict_for(subset)).to eq(:confirmed_repro)
    end

    it 'treats a single original failure mixed with passes as inconclusive' do
      store = described_class.new(100, 3)
      store.record(subset, outcome(:original_failure))
      store.record(subset, outcome(:pass))
      store.record(subset, outcome(:pass))

      expect(store.verdict_for(subset)).to eq(:inconclusive)
      expect(store.confirmed?(subset)).to be(false)
    end

    it 'confirms no-repro only when every run agrees on a non-reproduction verdict' do
      store = described_class.new(100, 3)
      store.record(subset, outcome(:other_failure))
      store.record(subset, outcome(:pass))
      store.record(subset, outcome(:other_failure))

      expect(store.verdict_for(subset)).to eq(:inconclusive)

      agreeing = described_class.new(100, 3)
      3.times { agreeing.record(subset, outcome(:pass)) }
      expect(agreeing.verdict_for(subset)).to eq(:confirmed_no_repro)
    end

    it 'keeps unusable runs inconclusive instead of treating them as proof' do
      store = described_class.new(100, 3)
      store.record(subset, outcome(:inconsistent_order))
      store.record(subset, outcome(:inconsistent_order))
      store.record(subset, outcome(:inconsistent_order))

      expect(store.verdict_for(subset)).to eq(:inconclusive)
    end

    it 'never allows more than the configured attempts per subset' do
      store = described_class.new(100, 3)
      3.times { store.record(subset, outcome(:pass)) }

      expect(store.can_rerun?(subset)).to be(false)
    end

    it 'stops scheduling runs once the total budget is exhausted' do
      store = described_class.new(1, 3)
      store.record(subset, outcome(:pass))

      expect(store.budget_remaining?).to be(false)
      expect(store.can_rerun?(subset)).to be(false)
      expect(store.runs_used).to eq(1)
    end

    it 'stores each subset independently' do
      store = described_class.new(100, 3)
      other = %w[2.rb[1:1]]
      3.times { store.record(subset, outcome(:pass)) }
      3.times { store.record(other, outcome(:original_failure)) }

      expect(store.verdict_for(subset)).to eq(:confirmed_no_repro)
      expect(store.verdict_for(other)).to eq(:confirmed_repro)
    end
  end

  RSpec.describe Bisect::RunOutcome do
    it 'flags only the original failure as a reproduction' do
      expect(Bisect::RunOutcome.new(:original_failure, nil, nil)).to be_reproduced_original_failure
      expect(Bisect::RunOutcome.new(:other_failure, nil, nil)).not_to be_reproduced_original_failure
      expect(Bisect::RunOutcome.new(:pass, nil, nil)).not_to be_reproduced_original_failure
    end

    it 'treats ordering and runner problems as unusable evidence' do
      expect(Bisect::RunOutcome.new(:inconsistent_order, nil, nil)).not_to be_consistent
      expect(Bisect::RunOutcome.new(:runner_error, nil, nil)).not_to be_consistent
      expect(Bisect::RunOutcome.new(:pass, nil, nil)).to be_consistent
    end
  end
end
