# frozen_string_literal: true

RSpec.describe RuboCop::Formatter::JSONDisplayBudget do
  describe '.coerce' do
    it 'returns nil when no budget is configured' do
      expect(described_class.coerce(nil)).to be_nil
      expect(described_class.coerce(false)).to be_nil
    end

    it 'returns the same budget instance' do
      budget = described_class.new({ 'CopA' => 1 }, 5)
      expect(described_class.coerce(budget)).to be(budget)
    end

    it 'builds a uniform budget from an integer' do
      budget = described_class.coerce(0)
      expect(budget.limit_for('Any/Cop')).to eq(0)
      expect(budget.to_h).to eq('default' => 0)
    end

    it 'builds from a spec string with per-cop and default entries' do
      budget = described_class.coerce('CopA:1,CopB:0,default:5')
      expect(budget.limit_for('CopA')).to eq(1)
      expect(budget.limit_for('CopB')).to eq(0)
      expect(budget.limit_for('Other/Cop')).to eq(5)
    end

    it 'builds from a hash' do
      budget = described_class.coerce({ 'CopA' => 1, 'default' => 2 })
      expect(budget.limit_for('CopA')).to eq(1)
      expect(budget.limit_for('CopB')).to eq(2)
      expect(budget.to_h).to eq('CopA' => 1, 'default' => 2)
    end
  end

  describe '.parse' do
    it 'accepts a non-negative integer as a uniform budget' do
      budget = described_class.parse('3')
      expect(budget.to_h).to eq('default' => 3)
    end

    it 'accepts zero as a uniform budget' do
      budget = described_class.parse('0')
      expect(budget.limit_for('Cop')).to eq(0)
      expect(budget.to_h).to eq('default' => 0)
    end

    it 'parses qualified cop names, short names and the wildcard default key' do
      budget = described_class.parse('Layout/TrailingWhitespace:1,Style/StringLiterals:0,*:7')
      expect(budget.limit_for('Layout/TrailingWhitespace')).to eq(1)
      expect(budget.limit_for('TrailingWhitespace')).to eq(1)
      expect(budget.limit_for('Style/StringLiterals')).to eq(0)
      expect(budget.limit_for('Layout/SpaceAroundOperators')).to eq(7)
      expect(budget.to_h).to include(
        'Layout/TrailingWhitespace' => 1,
        'Style/StringLiterals' => 0,
        'default' => 7
      )
    end

    it 'leaves unmatched cops unlimited when no default is given' do
      budget = described_class.parse('CopA:1')
      expect(budget.limit_for('CopA')).to eq(1)
      expect(budget.limit_for('CopB')).to be_nil
      expect(budget.to_h).not_to have_key('default')
    end

    it 'accepts whitespace around entries' do
      budget = described_class.parse(' CopA : 2 , CopB : 0 ')
      expect(budget.limit_for('CopA')).to eq(2)
      expect(budget.limit_for('CopB')).to eq(0)
    end

    ['', 'abc', '-1', '1.5', 'CopA', 'CopA:', ':1', 'CopA:-1', 'CopA:1.5'].each do |spec|
      it "rejects #{spec.inspect}" do
        expect { described_class.parse(spec) }.to raise_error(ArgumentError)
      end
    end
  end

  describe '#limit_for' do
    it 'prefers an exact qualified match over the short name and default' do
      budget = described_class.new(
        { 'Layout/TrailingWhitespace' => 2, 'TrailingWhitespace' => 3 }, 9
      )
      expect(budget.limit_for('Layout/TrailingWhitespace')).to eq(2)
      expect(budget.limit_for('Other/TrailingWhitespace')).to eq(3)
      expect(budget.limit_for('Style/Other')).to eq(9)
    end

    it 'treats an explicit zero as a real budget that hides every entry' do
      budget = described_class.new({ 'CopB' => 0, 'CopA' => 1 }, 5)
      expect(budget.limit_for('CopB')).to eq(0)
      expect(budget.limit_for('CopA')).to eq(1)
      expect(budget.limit_for('CopC')).to eq(5)
    end
  end

  describe '#select' do
    def candidate(id, cop, path, line, column)
      described_class::Candidate.new(
        id: id,
        cop: cop,
        order_key: [path, line, column, line, column, 1]
      )
    end

    it 'keeps the canonical prefix per cop and reports the hidden counts' do
      budget = described_class.new({ 'CopA' => 1, 'CopB' => 0 }, 5)
      candidates = [
        candidate([0, 0], 'CopA', '/z.rb', 9, 1),
        candidate([1, 0], 'CopA', '/a.rb', 2, 1),
        candidate([0, 1], 'CopA', '/a.rb', 1, 1),
        candidate([2, 0], 'CopB', '/b.rb', 1, 1),
        candidate([2, 1], 'CopB', '/b.rb', 2, 1),
        candidate([3, 0], 'CopC', '/c.rb', 1, 1)
      ]

      result = budget.select(candidates)

      expect(result[:selected].to_a).to contain_exactly([0, 1], [3, 0])
      expect(result[:per_cop]).to eq(
        'CopA' => { budget: 1, total: 3, shown: 1, unshown: 2 },
        'CopB' => { budget: 0, total: 2, shown: 0, unshown: 2 },
        'CopC' => { budget: 5, total: 1, shown: 1, unshown: 0 }
      )
    end

    it 'is independent of the order candidates are offered' do
      budget = described_class.new('CopA' => 1)
      ordered = [
        candidate([0, 0], 'CopA', '/a.rb', 1, 1),
        candidate([1, 0], 'CopA', '/b.rb', 1, 1),
        candidate([2, 0], 'CopA', '/a.rb', 2, 1)
      ]
      shuffled = [ordered[1], ordered[2], ordered[0]]

      first = budget.select(ordered)
      second = budget.select(shuffled)

      expect(first[:selected]).to eq(second[:selected])
      expect(first[:per_cop]['CopA']).to eq(
        budget: 1, total: 3, shown: 1, unshown: 2
      )
    end

    it 'shows every offense when the default budget is unlimited' do
      budget = described_class.new({})
      candidates = 3.times.map { |index| candidate([index, 0], 'CopA', '/a.rb', index + 1, 1) }
      result = budget.select(candidates)
      expect(result[:selected].size).to eq(3)
      expect(result[:per_cop]['CopA'][:budget]).to be_nil
      expect(result[:per_cop]['CopA'][:unshown]).to eq(0)
    end
  end

  describe '.order_key' do
    it 'uses the report location fields in precedence order' do
      offense = instance_double(RuboCop::Cop::Offense,
                                line: 3, real_column: 5, last_line: 4,
                                real_last_column: 9,
                                location: instance_double(Parser::Source::Range, length: 12))
      expect(described_class.order_key('a.rb', offense)).to eq(['a.rb', 3, 5, 4, 9, 12])
    end
  end
end
