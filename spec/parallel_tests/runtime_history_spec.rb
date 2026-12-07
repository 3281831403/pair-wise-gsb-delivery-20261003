# frozen_string_literal: true

require 'spec_helper'
require 'parallel_tests/runtime_history'
require 'parallel_tests/test/runner'
require 'parallel_tests/cli'

History = ParallelTests::RuntimeHistory

describe ParallelTests::RuntimeHistory do
  let(:current_spec) { 'this-spec' }

  def write_history(path, content)
    FileUtils.mkdir_p(File.dirname(path))
    File.write(path, content)
    path
  end

  def scenario_jsonl
    <<~JSONL
      {"file":"spec/foo_spec.rb","duration":8,"status":"completed","spec":"this-spec","sample_id":"round-1"}
      {"file":"spec/foo_spec.rb","duration":12,"status":"completed","spec":"this-spec","sample_id":"round-2"}
      {"file":"spec/foo_spec.rb","duration":1,"status":"interrupted","spec":"this-spec","sample_id":"round-cancel"}
      {"file":"spec/foo_spec.rb","duration":30,"status":"completed","spec":"other-platform","sample_id":"ci-windows"}
    JSONL
  end

  around do |example|
    Dir.mktmpdir do |dir|
      Dir.chdir(dir, &example)
    end
  end

  after do
    ENV.delete(History::SPEC_ENV_VAR)
    ENV.delete(History::HISTORY_ENV_VAR)
  end

  describe 'the acceptance scenario' do
    let(:history_path) { write_history('history.jsonl', scenario_jsonl) }

    it 'keeps every record with its real status and run spec' do
      store = History::Store.load(history_path)
      expect(store.records.size).to eq(4)
      expect(store.records.select(&:completed?).map(&:duration)).to eq([8.0, 12.0, 30.0])
      interrupted = store.records.select(&:interrupted?)
      expect(interrupted.map(&:duration)).to eq([1.0])
      expect(interrupted.first.spec).to eq('this-spec')
    end

    it 'selects only matching, trustworthy data and estimates from complete same-spec samples' do
      plan = History.build_plan(['spec/foo_spec.rb'], runtime_log: history_path, runtime_spec: current_spec)

      expect(plan.runtimes).to eq('spec/foo_spec.rb' => 10.0)
      selection = plan.selections.first
      expect(selection.completed_records.map(&:duration)).to eq([8.0, 12.0])
      expect(selection.estimate).to eq(10.0)
      expect(selection.lower_bound).to eq(1.0)
      expect(selection.interrupted_records.size).to eq(1)
      expect(selection.foreign_records.map { |r| [r.spec, r.duration] }).to eq(
        [['other-platform', 30.0]]
      )
      expect(selection.reason).to be_nil
    end

    it 'does not let the interrupted lower bound or the foreign spec move the estimate' do
      selection = History.select(
        History::Store.load(history_path).records,
        files: ['spec/foo_spec.rb'],
        spec: current_spec
      )['spec/foo_spec.rb']
      expect(selection.estimate).to eq(10.0)
      expect(selection.value).to eq(10.0)
    end

    it 'hands the estimate (not a measured replay) to the Grouper' do
      FileUtils.mkdir_p('spec')
      File.write('spec/foo_spec.rb', "describe('foo') { it('works') { expect(true).to be true } }\n")

      pairs = ParallelTests::Test::Runner.tests_with_size(
        ['spec/foo_spec.rb'],
        group_by: :runtime,
        runtime_log: history_path,
        runtime_spec: current_spec
      )
      expect(pairs).to eq([['spec/foo_spec.rb', 10.0]])

      captured = nil
      allow(ParallelTests::Grouper).to receive(:in_even_groups_by_size).and_wrap_original do |original, items, *args|
        captured = items
        original.call(items, *args)
      end

      ParallelTests::Test::Runner.tests_in_groups(
        ['spec/foo_spec.rb'], 2,
        group_by: :runtime,
        runtime_log: history_path,
        runtime_spec: current_spec
      )
      expect(captured).to eq([['spec/foo_spec.rb', 10.0]])
    end

    it 'never writes the estimate back as a measured sample' do
      before = File.read(history_path)
      ParallelTests::Test::Runner.tests_in_groups(
        ['spec/foo_spec.rb'], 1,
        group_by: :runtime,
        runtime_log: history_path,
        runtime_spec: current_spec
      )
      expect(File.read(history_path)).to eq(before)
      expect(File.read(history_path)).not_to include('"duration":10')
      expect(History::Store.load(history_path).records.size).to eq(4)
    end

    it 'labels the aggregate as an estimate in verbose selection output' do
      output = capture_stdout do
        ParallelTests::Test::Runner.tests_with_size(
          ['spec/foo_spec.rb'],
          group_by: :runtime,
          runtime_log: history_path,
          runtime_spec: current_spec,
          verbose: true
        )
      end
      expect(output).to include('estimate 10')
      expect(output).to include('[8, 12]')
      expect(output).to include('lower bound')
      expect(output).to include('other-platform')
    end
  end

  describe 'fallback reasons' do
    let(:history_path) do
      write_history('history.jsonl', <<~JSONL)
        {"file":"spec/cancelled_spec.rb","duration":1,"status":"interrupted","spec":"this-spec"}
        {"file":"spec/cancelled_spec.rb","duration":30,"status":"completed","spec":"other-platform"}
      JSONL
    end

    before do
      FileUtils.mkdir_p('spec')
      File.write('spec/cancelled_spec.rb', "describe('cancelled') {}\n")
    end

    it 'explains why interrupted/foreign-only data cannot estimate and falls back to file size' do
      plan = History.build_plan(
        ['spec/cancelled_spec.rb'], runtime_log: history_path, runtime_spec: current_spec
      )
      expect(plan.runtimes).to eq({})
      reason = plan.selections.first.reason
      expect(reason).to include('interrupted')
      expect(reason).to include('lower bound')
      expect(reason).to include('other-platform')
      expect(plan.fallback_reason).to include('Falling back to file size')

      output = capture_stdout do
        groups = ParallelTests::Test::Runner.tests_in_groups(
          ['spec/cancelled_spec.rb'], 1,
          runtime_log: history_path, runtime_spec: current_spec
        )
        expect(groups.flatten).to eq(['spec/cancelled_spec.rb'])
      end
      expect(output).to include('Falling back to file size')
      expect(output).to include('lower bound')
    end

    it 'adds the readable reason to the runtime-too-small error' do
      expect do
        ParallelTests::Test::Runner.tests_in_groups(
          ['spec/cancelled_spec.rb'], 1,
          group_by: :runtime,
          runtime_log: history_path, runtime_spec: current_spec
        )
      end.to raise_error(ParallelTests::Test::Runner::RuntimeLogTooSmallError) do |error|
        expect(error.message).to include('cancelled_spec.rb')
        expect(error.message).to include('lower bound')
      end
    end

    it 'reports a reason for an empty configured history' do
      empty_path = write_history('empty.jsonl', '')
      output = capture_stdout do
        ParallelTests::Test::Runner.tests_in_groups(
          ['spec/cancelled_spec.rb'], 1,
          runtime_log: empty_path, runtime_spec: current_spec
        )
      end
      expect(output).to include('Falling back to file size')
    end
  end

  describe 'directory-qualified ownership' do
    it 'keeps same-basename files in different directories as distinct records' do
      FileUtils.mkdir_p('spec/a')
      FileUtils.mkdir_p('spec/b')
      File.write('spec/a/foo_spec.rb', "A = 1\n")
      File.write('spec/b/foo_spec.rb', "B = 2\n")
      history_path = write_history('dirs.jsonl', <<~JSONL)
        {"file":"spec/a/foo_spec.rb","duration":5,"status":"completed","spec":"this-spec"}
        {"file":"spec/b/foo_spec.rb","duration":50,"status":"completed","spec":"this-spec"}
        {"file":"spec/a/foo_spec.rb","duration":99,"status":"completed","spec":"other-spec"}
      JSONL

      plan = History.build_plan(
        ['spec/a/foo_spec.rb', 'spec/b/foo_spec.rb'],
        runtime_log: history_path, runtime_spec: current_spec
      )
      expect(plan.runtimes).to eq(
        'spec/a/foo_spec.rb' => 5.0,
        'spec/b/foo_spec.rb' => 50.0
      )
      expect(plan.selection_for('spec/a/foo_spec.rb').completed_records.map(&:duration)).to eq([5.0])
      expect(plan.selection_for('spec/b/foo_spec.rb').completed_records.map(&:duration)).to eq([50.0])

      groups = ParallelTests::Test::Runner.tests_in_groups(
        ['spec/a/foo_spec.rb', 'spec/b/foo_spec.rb'], 2,
        group_by: :runtime, runtime_log: history_path, runtime_spec: current_spec
      )
      expect(groups.reject(&:empty?).map(&:sort)).to eq(
        [['spec/b/foo_spec.rb'], ['spec/a/foo_spec.rb']]
      )
    end
  end

  describe 'retries and idempotent imports' do
    let(:sample_payload) do
      {
        'sample_id' => 'sample-1',
        'file' => 'spec/retry_spec.rb',
        'spec' => current_spec,
        'attempts' => [
          { 'attempt' => 1, 'duration' => 2, 'status' => 'interrupted' },
          { 'attempt' => 2, 'duration' => 8, 'status' => 'completed' },
          { 'attempt' => 3, 'duration' => 12, 'status' => 'completed' }
        ]
      }
    end

    it 'preserves every retry own status and duration' do
      store = History::Store.new
      store.import(sample_payload)
      expect(store.records.size).to eq(3)
      expect(store.records.sort_by(&:attempt).map { |r| [r.attempt, r.status, r.duration] }).to eq(
        [[1, 'interrupted', 2.0], [2, 'completed', 8.0], [3, 'completed', 12.0]]
      )
    end

    it 'does not shift the estimate when the same sample is imported repeatedly' do
      store = History::Store.new
      store.import(sample_payload)
      store.import(sample_payload)
      expect(store.records.size).to eq(3)

      selection = History::Selection.new(
        file: 'spec/retry_spec.rb', spec: current_spec, records: store.records
      )
      expect(selection.estimate).to eq(10.0)
      expect(selection.lower_bound).to eq(2.0)
    end

    it 'dedupes merged stores and survives a save/load round trip' do
      path = write_history('sample.json', JSON.generate(sample_payload))
      loaded = History::Store.load(path)
      expect(loaded.records.size).to eq(3)
      loaded.merge(History::Store.load(path))
      expect(loaded.records.size).to eq(3)

      saved = File.join(Dir.pwd, 'saved.jsonl')
      loaded.save(saved)
      reloaded = History::Store.load(saved)
      expect(reloaded.records.sort_by(&:attempt).map(&:status)).to eq(
        ['interrupted', 'completed', 'completed']
      )
    end

    it 'dedupes identical JSONL records imported more than once' do
      path = write_history('rounds.jsonl', <<~JSONL)
        {"file":"spec/retry_spec.rb","duration":8,"status":"completed","spec":"this-spec","id":"r1"}
        {"file":"spec/retry_spec.rb","duration":12,"status":"completed","spec":"this-spec","id":"r2"}
      JSONL
      store = History::Store.load(path)
      store.import(History::Store.load(path).records)
      expect(store.records.size).to eq(2)
      selection = History::Selection.new(
        file: 'spec/retry_spec.rb', spec: current_spec, records: store.records
      )
      expect(selection.estimate).to eq(10.0)
    end
  end

  describe 'legacy plain runtime files' do
    it 'still reads path:seconds logs as trusted measured data' do
      FileUtils.mkdir_p('spec')
      File.write('spec/legacy_spec.rb', "LEGACY = 1\n")
      path = write_history('parallel_runtime_test.log', "spec/legacy_spec.rb:7.5\nspec/colon[1:2:3]_spec.rb:3\n")

      plan = History.build_plan(
        ['spec/legacy_spec.rb', 'spec/colon[1:2:3]_spec.rb'], runtime_log: path
      )
      expect(plan.runtimes).to eq(
        'spec/legacy_spec.rb' => 7.5,
        'spec/colon[1:2:3]_spec.rb' => 3.0
      )

      pairs = ParallelTests::Test::Runner.tests_with_size(
        ['spec/legacy_spec.rb', 'spec/colon[1:2:3]_spec.rb'],
        group_by: :runtime, runtime_log: path
      )
      expect(pairs).to eq(
        [['spec/colon[1:2:3]_spec.rb', 3.0], ['spec/legacy_spec.rb', 7.5]]
      )
    end

    it 'understands the extended path:duration:status:spec line form' do
      path = write_history('extended.log', <<~LINES)
        spec/extended_spec.rb:9:completed:this-spec
        spec/extended_spec.rb:2:interrupted:this-spec
      LINES
      plan = History.build_plan(['spec/extended_spec.rb'], runtime_log: path, runtime_spec: current_spec)
      expect(plan.runtimes).to eq('spec/extended_spec.rb' => 9.0)
      expect(plan.selections.first.lower_bound).to eq(2.0)
    end
  end

  describe 'spec resolution' do
    it 'uses the runtime_spec option before the environment and platform default' do
      ENV[History::SPEC_ENV_VAR] = 'env-spec'
      expect(History.current_spec(runtime_spec: 'option-spec')).to eq('option-spec')
      expect(History.current_spec({})).to eq('env-spec')
      ENV.delete(History::SPEC_ENV_VAR)
      expect(History.current_spec({})).to eq(Gem::Platform.local.to_s)
    end

    it 'parses the new CLI flags' do
      options = ParallelTests::CLI.new.send(
        :parse_options!,
        ['test', '--runtime-spec', 'ci-linux', '--runtime-history', 'tmp/h.jsonl']
      )
      expect(options[:runtime_spec]).to eq('ci-linux')
      expect(options[:runtime_history]).to eq('tmp/h.jsonl')
    end
  end

  def capture_stdout
    original = $stdout
    io = StringIO.new
    $stdout = io
    yield
    io.string
  ensure
    $stdout = original
  end
end
