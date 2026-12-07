require 'spec_helper'

class CodexFixTransactionPartialFixPlugin < PuppetLint::CheckPlugin
  NAME = :codex_transactional_partial_fix

  def check
    tokens.each do |token|
      next unless token.type == :NAME && %w[good bad later].include?(token.value)

      notify(
        :warning,
        message: "fix #{token.value}",
        line: token.line,
        column: token.column,
        token:
      )
    end
  end

  def fix(problem)
    problem[:token].type = :SSTRING

    if problem[:token].value == 'bad'
      remove_token(problem[:token].next_token)
      raise PuppetLint::NoFix
    end
  end
end

class CodexFixTransactionRemoveTokenPlugin < PuppetLint::CheckPlugin
  NAME = :remove_token_fix

  def check
    token = tokens.find { |candidate| candidate.type == :NAME && candidate.value == 'remove_me' }
    return if token.nil?

    notify(:warning, message: 'remove token', line: token.line, column: token.column, token:)
  end

  def fix(problem)
    remove_token(problem[:token])
  end
end

class CodexFixTransactionBrokenTokenPlugin < PuppetLint::CheckPlugin
  NAME = :broken_token_fix

  def check
    token = tokens.find { |candidate| candidate.type == :NAME && candidate.value == 'remove_me' }
    return if token.nil?

    notify(:warning, message: 'change removed token', line: token.line, column: token.column, token:)
  end

  def fix(problem)
    problem[:token].value = 'changed'
  end
end

class CodexFixTransactionSharedTokenChangePlugin < PuppetLint::CheckPlugin
  NAME = :shared_token_change

  def check
    token = tokens.find { |candidate| candidate.type == :NAME && candidate.value == 'shared' }
    return if token.nil?

    notify(:warning, message: 'change shared token', line: token.line, column: token.column, token:)
  end

  def fix(problem)
    problem[:token].value = 'changed'
  end
end

class CodexFixTransactionSharedTokenExpectPlugin < PuppetLint::CheckPlugin
  NAME = :shared_token_expect

  def check
    token = tokens.find { |candidate| candidate.type == :NAME && candidate.value == 'shared' }
    return if token.nil?

    notify(:warning, message: 'expect shared token', line: token.line, column: token.column, token:)
  end

  def fix(problem)
    problem[:token].value = 'other'
  end
end

class CodexFixTransactionShiftThenUsePositionPlugin < PuppetLint::CheckPlugin
  NAME = :shift_then_use_position

  def check
    tokens.each do |token|
      next unless token.type == :NAME && %w[first second].include?(token.value)

      notify(:warning, message: "fix #{token.value}", line: token.line, column: token.column, token:)
    end
  end

  def fix(problem)
    if problem[:token].value == 'first'
      add_token(tokens.index(problem[:token]), PuppetLint::Lexer::Token.new(:NEWLINE, "\n", 0, 0))
      return
    end

    unless manifest_lines[problem[:line] - 1].include?('second')
      raise PuppetLint::NoFix
    end

    problem[:token].value = 'twice'
  end
end

class CodexFixTransactionUnreliableRollbackPlugin < PuppetLint::CheckPlugin
  NAME = :codex_transactional_unreliable

  def check
    token = tokens.find { |candidate| candidate.type == :NAME && candidate.value == 'unstable' }
    return if token.nil?

    notify(:warning, message: 'change unstable token', line: token.line, column: token.column, token:)
  end

  def fix(problem)
    problem[:token].value = 'partial'
    remove_token(problem[:token].next_token)
    raise PuppetLint::NoFix
  end
end

describe 'transactional fixing' do
  let(:checks) { PuppetLint::Checks.new }
  let(:code) { "notify { 'x': good => 1, bad => 2, later => 3 }" }

  before(:each) do
    checks.load_data('test.pp', code)
  end

  it 'rolls back a partial NoFix without discarding an earlier fix' do
    plugin = CodexFixTransactionPartialFixPlugin.new
    problems = plugin.run

    expect(problems.size).to eq(3)

    plugin.fix_problems

    expect(checks.manifest).to eq("notify { 'x': 'good' => 1, bad => 2, 'later' => 3 }")
    expect(problems[0][:kind]).to eq(:fixed)
    expect(problems[0][:fix_status]).to eq(:fixed)
    expect(problems[1][:kind]).to eq(:warning)
    expect(problems[1][:fix_status]).to eq(:not_fixed)
    expect(problems[1][:fix_error]).to eq('NoFix')
    expect(problems[2][:kind]).to eq(:fixed)
    expect(problems[2][:fix_status]).to eq(:fixed)

    bad = PuppetLint::Data.tokens.find { |token| token.type == :NAME && token.value == 'bad' }
    expect(bad.next_token.type).to eq(:WHITESPACE)
    expect(bad.next_token.next_token.type).to eq(:FARROW)
  end

  it 'reports a conflict when an earlier committed fix removed the token' do
    checks.load_data('test.pp', "notify { 'x': remove_me => 1, bad => 2 }")

    remover = CodexFixTransactionRemoveTokenPlugin.new
    broken = CodexFixTransactionBrokenTokenPlugin.new

    remover_problems = remover.run
    broken_problems = broken.run

    remover.fix_problems
    broken.fix_problems

    expect(checks.manifest).to eq("notify { 'x':  => 1, bad => 2 }")
    expect(remover_problems.first[:kind]).to eq(:fixed)
    expect(broken_problems.first[:kind]).to eq(:warning)
    expect(broken_problems.first[:fix_status]).to eq(:conflict)
    expect(broken_problems.first[:message]).to eq('change removed token')
    expect(broken_problems.first[:fix_actual]).to eq("notify { 'x':  => 1, bad => 2 }")
  end

  it 'keeps the normal Checks#run fix path' do
    PuppetLint.configuration.add_check(:codex_transactional_partial_fix, CodexFixTransactionPartialFixPlugin)
    allow(PuppetLint.configuration).to receive(:checks).and_return([:codex_transactional_partial_fix])
    allow(PuppetLint.configuration).to receive(:codex_transactional_partial_fix_enabled?).and_return(true)
    PuppetLint.configuration.fix = true

    problems = checks.run('test.pp', code)

    expect(problems.map { |problem| problem[:fix_status] }).to eq(%i[fixed not_fixed fixed])
    expect(checks.fixes_complete?).to be true
    expect(checks.manifest).to eq("notify { 'x': 'good' => 1, bad => 2, 'later' => 3 }")
  ensure
    PuppetLint.configuration.fix = false
    PuppetLint.configuration.check_object.delete(:codex_transactional_partial_fix)
  end

  it 'reports a conflict when an earlier committed fix changed the same token' do
    checks.load_data('test.pp', "notify { 'x': shared => 1 }")

    changer = CodexFixTransactionSharedTokenChangePlugin.new
    expecter = CodexFixTransactionSharedTokenExpectPlugin.new

    changer_problems = changer.run
    expecter_problems = expecter.run

    changer.fix_problems
    expecter.fix_problems

    expect(checks.manifest).to eq("notify { 'x': changed => 1 }")
    expect(changer_problems.first[:kind]).to eq(:fixed)
    expect(expecter_problems.first[:kind]).to eq(:warning)
    expect(expecter_problems.first[:fix_status]).to eq(:conflict)
    expect(expecter_problems.first[:fix_error]).to eq('the problem location was changed by an earlier fix')
    expect(expecter_problems.first[:fix_actual]).to eq("notify { 'x': changed => 1 }")
  end

  it 'relocates a later suggestion after an earlier fix shifts its line' do
    checks.load_data('test.pp', "notify { 'x': first => 1, second => 2 }")

    plugin = CodexFixTransactionShiftThenUsePositionPlugin.new
    problems = plugin.run
    plugin.fix_problems

    expect(problems.map { |problem| problem[:fix_status] }).to eq(%i[fixed fixed])
    expect(checks.manifest).to eq("notify { 'x': \nfirst => 1, twice => 2 }")
    expect(PuppetLint::Data.manifest_lines[1]).to eq('first => 1, twice => 2 }')
  end

  it 'reports an unreliable rollback instead of presenting a complete manifest' do
    original = "notify { 'x': unstable => 1 }"
    checks.load_data('test.pp', original)

    PuppetLint.configuration.add_check(:codex_transactional_unreliable, CodexFixTransactionUnreliableRollbackPlugin)
    allow(PuppetLint.configuration).to receive(:checks).and_return([:codex_transactional_unreliable])
    allow(PuppetLint.configuration).to receive(:codex_transactional_unreliable_enabled?).and_return(true)
    allow(PuppetLint::Data).to receive(:restore).and_raise(StandardError, 'cannot restore')
    PuppetLint.configuration.fix = true

    problems = checks.run('test.pp', original)

    expect(problems.first[:fix_status]).to eq(:failed)
    expect(problems.first[:fix_error]).to include('rollback failed')
    expect(checks.fixes_complete?).to be false
    expect(checks.manifest).to eq(original)
  ensure
    PuppetLint.configuration.fix = false
    PuppetLint.configuration.check_object.delete(:codex_transactional_unreliable)
  end
end
