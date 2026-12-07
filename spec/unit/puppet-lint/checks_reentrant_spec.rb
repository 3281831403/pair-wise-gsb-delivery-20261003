require 'spec_helper'

# A check plugin that, while checking an outer manifest, lints a second
# associated manifest and then keeps working on the outer manifest.
class ReentrantCheckPlugin < PuppetLint::CheckPlugin
  NAME = :reentrant_check

  class << self
    attr_accessor :outer_path, :nested_path, :nested_code, :nested_checks, :nested_linter,
                  :last_instance, :indexes_before, :indexes_after
  end

  def check
    if path == self.class.outer_path
      self.class.last_instance = self
      self.class.indexes_before = resource_indexes

      self.class.nested_checks = PuppetLint::Checks.new
      self.class.nested_checks.run(self.class.nested_path, self.class.nested_code)

      nested = PuppetLint.new
      nested.path = self.class.nested_path
      nested.code = self.class.nested_code
      nested.run
      self.class.nested_linter = nested

      self.class.indexes_after = resource_indexes
    end

    notify :warning, {
      message: "first token of #{path} is '#{tokens.first&.value}'",
      line: 1,
      column: 1
    }
  end
end

describe 'reentrant lint runs' do
  before(:all) do
    PuppetLint.configuration.add_check(:reentrant_check, ReentrantCheckPlugin)
  end

  after(:all) do
    PuppetLint.configuration.check_object.delete(:reentrant_check)
  end

  let(:outer_code) { "notify { 'outer': }\n" }
  let(:nested_code) { "exec { 'nested': }\n" }

  let(:outer_checks) { PuppetLint::Checks.new }

  before(:each) do
    ReentrantCheckPlugin.outer_path = 'outer.pp'
    ReentrantCheckPlugin.nested_path = 'nested.pp'
    ReentrantCheckPlugin.nested_code = nested_code
    ReentrantCheckPlugin.nested_checks = nil
    ReentrantCheckPlugin.nested_linter = nil
    ReentrantCheckPlugin.last_instance = nil
  end

  let!(:outer_problems) { outer_checks.run('outer.pp', outer_code) }

  context 'when a check lints a second manifest mid-run' do
    it 'lets the outer plugin keep reading its own manifest data' do
      plugin = ReentrantCheckPlugin.last_instance

      expect(plugin.send(:tokens).first.value).to eq('notify')
      expect(plugin.send(:manifest_lines)).to eq(outer_code.split("\n", -1))
      expect(plugin.send(:path)).to eq('outer.pp')
    end

    it 'reports outer problems from the outer manifest after the nested run' do
      problem = outer_problems.find { |p| p[:check] == :reentrant_check }

      expect(problem[:message]).to eq("first token of outer.pp is 'notify'")
      expect(problem[:path]).to eq('outer.pp')
    end

    it 'reports nested problems against the nested file' do
      nested_problems = ReentrantCheckPlugin.nested_checks.problems

      expect(nested_problems).not_to be_empty
      expect(nested_problems.map { |p| p[:path] }.uniq).to eq(['nested.pp'])
    end

    it 'keeps the legacy class level API reading the most recently checked manifest' do
      expect(PuppetLint::Data.path).to eq('nested.pp')
      expect(PuppetLint::Data.tokens.first.value).to eq('exec')
    end

    it 'does not invalidate the position indexes of the outer manifest' do
      expect(ReentrantCheckPlugin.indexes_before).not_to be_empty
      expect(ReentrantCheckPlugin.indexes_after).to equal(ReentrantCheckPlugin.indexes_before)
    end
  end

  context 'when the nested manifest has a syntax error' do
    let(:nested_code) { "notify { 'nested: }\n" }

    it 'records the failure in the nested report only' do
      nested_problems = ReentrantCheckPlugin.nested_checks.problems
      syntax_problems = nested_problems.select { |p| p[:check] == :syntax }

      expect(syntax_problems.size).to eq(1)
      expect(syntax_problems.first[:path]).to eq('nested.pp')
    end

    it 'does not affect the problems already reported for the outer manifest' do
      problem = outer_problems.find { |p| p[:check] == :reentrant_check }

      expect(problem[:message]).to eq("first token of outer.pp is 'notify'")
      expect(outer_problems.select { |p| p[:check] == :syntax }).to be_empty
    end
  end

  context 'with a lint:ignore control comment only in the outer manifest' do
    let(:outer_code) { "\tnotify { 'outer': } # lint:ignore:hard_tabs outer reason\n" }
    let(:nested_code) { "\tnotify { 'nested': }\n" }

    it 'still applies the outer ignore with its reason after the nested run' do
      problem = outer_problems.find { |p| p[:check] == :hard_tabs }

      expect(problem[:kind]).to eq(:ignored)
      expect(problem[:reason]).to eq('outer reason')
    end

    it 'does not leak the ignore into the nested report' do
      nested_problem = ReentrantCheckPlugin.nested_checks.problems.find { |p| p[:check] == :hard_tabs }

      expect(nested_problem[:kind]).to eq(:error)
      expect(nested_problem[:reason]).to be_nil
    end
  end

  context 'when the nested run applies fixes' do
    let(:nested_code) { "\tnotify { 'nested': }\n" }

    around(:each) do |example|
      PuppetLint.configuration.fix = true
      example.run
    ensure
      PuppetLint.configuration.fix = false
    end

    it 'fixes the nested manifest' do
      expect(ReentrantCheckPlugin.nested_checks.manifest).to eq("  notify { 'nested': }\n")
    end

    it 'does not leak the modifications into the outer tokens' do
      expect(outer_checks.manifest).to eq(outer_code)
      expect(outer_checks.data.tokens.map(&:to_manifest).join).to eq(outer_code)
    end
  end

  context 'when reporting with context after a nested run' do
    let(:outer_code) { "\tnotify { 'outer': } # outer comment\n" }
    let(:nested_code) { "\tnotify { 'nested': } # nested comment\n" }

    it 'lets each report re-view its own file position' do
      outer_linter = PuppetLint.new
      outer_linter.path = 'outer.pp'
      outer_linter.code = outer_code
      outer_linter.run

      outer_problem = outer_linter.problems.find { |p| p[:check] == :hard_tabs }
      expect(outer_linter.get_context(outer_problem)).to eq("\tnotify { 'outer': } # outer comment".strip)

      nested_linter = ReentrantCheckPlugin.nested_linter
      nested_problem = nested_linter.problems.find { |p| p[:check] == :hard_tabs }
      expect(nested_linter.get_context(nested_problem)).to eq("\tnotify { 'nested': } # nested comment".strip)
    end
  end
end
