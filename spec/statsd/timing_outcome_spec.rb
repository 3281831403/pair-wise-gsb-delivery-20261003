require 'spec_helper'

describe Datadog::Statsd::TimingOutcome do
  describe '.build' do
    it 'returns nil when no explicit rule is given' do
      expect(described_class.build({})).to be_nil
      expect(described_class.build({ sample_rate: 0.5, tags: ['a:b'] })).to be_nil
      expect(described_class.build(nil)).to be_nil
    end

    it 'returns rules as soon as one explicit option is given' do
      expect(described_class.build(measure_on_error: :skip)).to be_a described_class
      expect(described_class.build(outcome_tag: 'outcome')).to be_a described_class
    end
  end

  describe 'measure_on_error' do
    it 'records by default' do
      expect(described_class.new({}).measure_on_error?).to be true
    end

    it 'can be disabled without any tagging rule' do
      outcome = described_class.new(measure_on_error: :skip)

      expect(outcome.measure_on_error?).to be false
      expect(outcome.tagged?).to be false
    end

    it 'rejects unknown policies' do
      expect do
        described_class.new(measure_on_error: :sometimes)
      end.to raise_error(ArgumentError, /measure_on_error/)
    end
  end

  describe '#category_for' do
    let(:outcome) do
      described_class.new(
        outcome_tag: 'outcome',
        error_outcomes: { ArgumentError => 'validation', 'IOError' => 'io' },
      )
    end

    it 'is bounded to the declared labels' do
      expect(outcome.category_for(nil)).to eq 'success'
      expect(outcome.category_for(ArgumentError.new)).to eq 'validation'
      expect(outcome.category_for(Class.new(ArgumentError).new)).to eq 'validation'
      expect(outcome.category_for(IOError.new)).to eq 'io'
      expect(outcome.category_for(KeyError.new)).to eq 'error'
    end

    it 'matches class names against subclasses' do
      expect(outcome.category_for(EOFError.new)).to eq 'io'
    end
  end

  describe '#emission_options' do
    let(:outcome) { described_class.new(outcome_tag: 'outcome', success_outcome: 'ok') }

    it 'strips the rule keys and appends the outcome tag' do
      options = outcome.emission_options({ outcome_tag: 'outcome', tags: %w[zone:a], sample_rate: 0.5 }, 'ok')

      expect(options).to eq(tags: %w[zone:a outcome:ok], sample_rate: 0.5)
      expect(options.keys).to contain_exactly(:tags, :sample_rate)
    end

    it 'does not tag when no category is claimed' do
      expect(outcome.emission_options({ outcome_tag: 'outcome' }, nil)).to eq({})
    end

    it 'does not mutate the caller options' do
      opts = { outcome_tag: 'outcome', tags: %w[zone:a] }

      outcome.emission_options(opts, 'ok')

      expect(opts).to eq(outcome_tag: 'outcome', tags: %w[zone:a])
    end

    it 'merges into hash tags' do
      options = outcome.emission_options({ outcome_tag: 'outcome', tags: { zone: 'a' } }, 'ok')

      expect(options[:tags]).to eq(zone: 'a', 'outcome' => 'ok')
    end
  end

  describe 'validation' do
    it 'requires outcome_tag for category options' do
      expect { described_class.new(error_outcomes: { ArgumentError => 'x' }) }
        .to raise_error(ArgumentError, /error_outcomes requires outcome_tag/)
      expect { described_class.new(default_error_outcome: 'x') }
        .to raise_error(ArgumentError, /default_error_outcome requires outcome_tag/)
      expect { described_class.new(success_outcome: 'x') }
        .to raise_error(ArgumentError, /success_outcome requires outcome_tag/)
    end

    it 'rejects unbounded categories' do
      expect do
        described_class.new(outcome_tag: 'outcome', error_outcomes: { ArgumentError => 'user 42 says hi' })
      end.to raise_error(ArgumentError, /bounded categories/)
    end

    it 'rejects categories of the wrong type' do
      expect { described_class.new(outcome_tag: 'outcome', success_outcome: 200) }
        .to raise_error(ArgumentError, /Strings or Symbols/)
    end

    it 'rejects an unbounded tag key' do
      expect { described_class.new(outcome_tag: 'outcome with spaces') }
        .to raise_error(ArgumentError, /bounded tag key/)
    end

    it 'rejects malformed error_outcomes' do
      expect { described_class.new(outcome_tag: 'outcome', error_outcomes: ['x']) }
        .to raise_error(ArgumentError, /must be a Hash/)
      expect { described_class.new(outcome_tag: 'outcome', error_outcomes: { 42 => 'x' }) }
        .to raise_error(ArgumentError, /exception classes/)
    end

    it 'rejects malformed tags' do
      expect { described_class.new(outcome_tag: 'outcome', tags: 'a:b') }
        .to raise_error(ArgumentError, /tags must be/)
    end
  end
end
