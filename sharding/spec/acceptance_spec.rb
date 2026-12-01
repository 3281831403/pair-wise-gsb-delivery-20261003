# End-to-end acceptance checks for the archivable/replayable shard plan.
#
# These run the CLI in real child processes (via `ruby bin/rspec-shard`) so the
# replay genuinely happens in a fresh process, exactly as CI would invoke it.
require 'json'
require 'fileutils'
require 'rbconfig'

SHARDING_ROOT = File.expand_path('..', __dir__)
DEMO_ROOT = File.join(SHARDING_ROOT, 'demo')
WORK_ROOT = File.join(SHARDING_ROOT, 'work')
REPO_ROOT = File.expand_path('..', SHARDING_ROOT)

RSPEC_LIBS = %w[
  rspec-core rspec-support rspec-expectations rspec-mocks
].map { |gem| File.join(REPO_ROOT, gem, 'lib') }

LOAD_PATH = ([File.join(SHARDING_ROOT, 'lib')] + RSPEC_LIBS).join(File::PATH_SEPARATOR)
CLI = File.join(SHARDING_ROOT, 'bin', 'rspec-shard')

RSpec.describe 'RSpec shard planning and replay' do
  before(:all) do
    # Every test starts from the same freshly generated baseline plan so the
    # suite does not depend on files left behind by an earlier example.
    plan_file = File.join(WORK_ROOT, 'acc_plan_full.json')
    FileUtils.rm_f(plan_file)
    output, status = run_cli('generate', '--plan', plan_file, '--shards', '2',
                             '--timing', File.join(WORK_ROOT, 'timing_full.json'),
                             '--', 'spec', '--require', 'spec_helper', '-t', 'shardable')
    raise "baseline plan generation failed: #{output}" unless status.zero?
  end

  def run_cli(*args, env: {})
    base_env = { 'RUBYLIB' => LOAD_PATH }
    capture = File.join(WORK_ROOT, "cli_capture_#{Process.pid}.log")
    File.open(capture, 'w') do |io|
      system(base_env.merge(env), RbConfig.ruby, CLI, *args,
             chdir: DEMO_ROOT, out: io, err: io)
    end
    [File.read(capture), $?.exitstatus]
  ensure
    FileUtils.rm_f(capture)
  end

  def write_work(name, contents)
    File.write(File.join(WORK_ROOT, name), contents)
  end

  def read_plan(name)
    JSON.parse(File.read(File.join(WORK_ROOT, name)))
  end

  let(:filter_args) { ['spec', '--require', 'spec_helper', '-t', 'shardable'] }
  let(:full_timing) { File.join(WORK_ROOT, 'timing_full.json') }

  it 'balances whole top-level groups into two shards (10s / 10s)' do
    plan_file = File.join(WORK_ROOT, 'acc_plan_full.json')
    _, status = run_cli('generate', '--plan', plan_file, '--shards', '2',
                        '--timing', full_timing, '--', *filter_args)
    expect(status).to eq(0)

    plan = JSON.parse(File.read(plan_file))
    totals = plan['shards'].map { |shard| shard['total_estimated_seconds'] }
    expect(totals).to eq([10.0, 10.0])

    # Group A is atomic: both its examples stay on the same shard.
    shard_for_a = plan['shards'].find { |s| s['group_ids'].include?('./spec/a_spec.rb[1]') }
    a_group = shard_for_a['groups'].find { |g| g['id'] == './spec/a_spec.rb[1]' }
    expect(a_group['example_ids']).to contain_exactly(
      './spec/a_spec.rb[1:1]', './spec/a_spec.rb[1:2]'
    )
  end

  it 'produces an identical partition when file load order is reversed' do
    first = File.join(WORK_ROOT, 'acc_order_a.json')
    second = File.join(WORK_ROOT, 'acc_order_b.json')

    run_cli('generate', '--plan', first, '--shards', '2', '--timing', full_timing,
            '--', *filter_args)
    reversed = ['spec/c_spec.rb', 'spec/b_spec.rb', 'spec/a_spec.rb',
                '--require', 'spec_helper', '-t', 'shardable']
    run_cli('generate', '--plan', second, '--shards', '2', '--timing', full_timing,
            '--', *reversed)

    a = JSON.parse(File.read(first))
    b = JSON.parse(File.read(second))
    [a, b].each { |plan| plan['generated_by'].delete('generated_at') }
    partitions = ->(plan) { plan['shards'].map { |s| s['group_ids'].sort } }
    expect(partitions.call(a)).to eq(partitions.call(b))
  end

  it 'falls back to a default estimate for a group with missing timing, keeping placement' do
    plan_file = File.join(WORK_ROOT, 'acc_plan_missing.json')
    run_cli('generate', '--plan', plan_file, '--shards', '2',
            '--timing', File.join(WORK_ROOT, 'timing_missing_c.json'), '--', *filter_args)

    plan = JSON.parse(File.read(plan_file))
    group_c = plan['shards'].flat_map { |s| s['groups'] }.find { |g| g['id'] == './spec/c_spec.rb[1]' }
    expect(group_c['estimated']).to be(true)
    expect(group_c['estimated_seconds']).to eq(1.0)

    full = read_plan('acc_plan_full.json')
    shard_of = lambda do |plan, id|
      plan['shards'].find { |s| s['group_ids'].include?(id) }['index']
    end
    expect(shard_of.call(plan, './spec/c_spec.rb[1]')).to eq(
      shard_of.call(full, './spec/c_spec.rb[1]')
    )
  end

  it 'replays each shard in a new process so every example runs exactly once' do
    plan_file = File.join(WORK_ROOT, 'acc_plan_full.json')
    log_file = File.join(WORK_ROOT, 'acc_run.log')
    FileUtils.rm_f(log_file)

    2.times do |shard_index|
      _output, status = run_cli('replay', '--plan', plan_file, '--shard', shard_index.to_s,
                                '--', *filter_args, env: { 'RSPEC_SHARD_LOG' => log_file })
      expect(status).to eq(0)
    end

    lines = File.readlines(log_file).map(&:chomp)
    examples = lines.select { |line| line.start_with?('example ') }
    expected = [
      'example ./spec/a_spec.rb[1:1]',
      'example ./spec/a_spec.rb[1:2]',
      'example ./spec/b_spec.rb[1:1]',
      'example ./spec/c_spec.rb[1:1]'
    ]
    expect(examples.sort).to eq(expected.sort)

    # Group A's context lifecycle runs once across the whole batch.
    expect(lines.count('A before-context')).to eq(1)
    expect(lines.count('A after-context')).to eq(1)
  end

  it 'refuses replay and reports concrete drift when a tag-controlled example disappears' do
    plan_file = File.join(WORK_ROOT, 'acc_plan_full.json')
    b_path = File.join(DEMO_ROOT, 'spec', 'b_spec.rb')
    original = File.read(b_path)

    stripped = <<~RUBY
      require_relative 'spec_helper'

      RSpec.describe 'Group B' do
        it 'B single' do
          expect('b'.upcase).to eq('B')
        end
      end
    RUBY

    begin
      File.write(b_path, stripped)
      output, status = run_cli('replay', '--plan', plan_file, '--shard', '1',
                               '--', *filter_args)
      expect(status).to eq(1)
      expect(output).to include('missing group (no longer a runnable candidate): ./spec/b_spec.rb[1]')
      expect(output).to include('No shard was executed')
    ensure
      File.write(b_path, original)
    end
  end

  it 'reports example-level drift when a group gains an unplanned example' do
    plan_file = File.join(WORK_ROOT, 'acc_plan_full.json')
    b_path = File.join(DEMO_ROOT, 'spec', 'b_spec.rb')
    original = File.read(b_path)

    augmented = <<~RUBY
      require_relative 'spec_helper'

      RSpec.describe 'Group B' do
        it 'B single', :shardable do
          expect('b'.upcase).to eq('B')
        end

        it 'B newly added', :shardable do
          expect(1).to eq(1)
        end
      end
    RUBY

    begin
      File.write(b_path, augmented)
      output, status = run_cli('replay', '--plan', plan_file, '--shard', '1',
                               '--', *filter_args)
      expect(status).to eq(1)
      expect(output).to include('unexpected example in ./spec/b_spec.rb[1]: ./spec/b_spec.rb[1:2]')
    ensure
      File.write(b_path, original)
    end
  end

  it 'keeps the ordinary filtered run behaviour outside of sharding' do
    base_env = { 'RUBYLIB' => RSPEC_LIBS.join(File::PATH_SEPARATOR) }
    capture = File.join(WORK_ROOT, "plain_capture_#{Process.pid}.log")
    File.open(capture, 'w') do |io|
      system(base_env, RbConfig.ruby,
             File.join(REPO_ROOT, 'rspec-core', 'exe', 'rspec'),
             'spec', '--require', 'spec_helper', '-t', 'shardable',
             '--format', 'progress', chdir: DEMO_ROOT, out: io, err: io)
    end
    stdout = File.read(capture)
    expect($?.exitstatus).to eq(0)
    expect(stdout).to include('4 examples, 0 failures')
  ensure
    FileUtils.rm_f(capture)
  end

  it 'exits non-zero when no candidates match the filter, writing no plan' do
    plan_file = File.join(WORK_ROOT, 'acc_none.json')
    FileUtils.rm_f(plan_file)
    _output, status = run_cli('generate', '--plan', plan_file, '--shards', '2',
                              '--', 'spec', '--require', 'spec_helper', '-t', 'no_such_tag')
    expect(status).to eq(1)
    expect(File.exist?(plan_file)).to be(false)
  end
end
