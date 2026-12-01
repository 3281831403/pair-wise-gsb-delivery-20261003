# frozen_string_literal: true

RSpec.describe RuboCop::CLI, 'multi-project result cache', :isolated_environment do
  include_context 'cli spec behavior'

  # Two checkouts that share a relative source path and a base config, but each
  # declare their own CacheRootDirectory and resolve a cop to a different result.
  let(:shared_config) do
    create_file('shared_base.yml', <<~YAML)
      AllCops:
        NewCops: disable
        DisabledByDefault: true
      Style/StringLiterals:
        Enabled: true
        EnforcedStyle: double_quotes
    YAML
  end
  let(:source) { "puts \"hello\"\n" }
  let(:cache_a) { File.expand_path('cache_a') }
  let(:cache_b) { File.expand_path('cache_b') }
  let(:override_root) { File.expand_path('override') }
  let(:file_a) { File.expand_path('project_a/lib/example.rb') }
  let(:file_b) { File.expand_path('project_b/lib/example.rb') }

  def cache_files(root)
    Dir.glob(File.join(root, 'rubocop_cache', '*', '*', '*')).select { |path| File.file?(path) }
  end

  def offense_count(file, extra = [])
    runner = described_class.new
    code = runner.run(['--format', 'emacs', '--cache', 'true', *extra, file])
    [code, $stdout.string.scan(/:\d+:\d+: ([CWE]): /).size]
  ensure
    $stdout.string.clear
    $stderr.string.clear
  end

  def cached?(file, extra = [])
    runner = described_class.new
    runner.run(['--debug', '--format', 'emacs', '--cache', 'true', *extra, file])
    hit = $stdout.string.include?('Loading cache from')
  ensure
    $stdout.string.clear
    $stderr.string.clear
    hit
  end

  before do
    shared_config

    create_file('project_a/.rubocop.yml', <<~YAML)
      inherit_from: #{shared_config.inspect}
      AllCops:
        CacheRootDirectory: #{cache_a}
    YAML
    create_file('project_b/.rubocop.yml', <<~YAML)
      inherit_from: #{shared_config.inspect}
      AllCops:
        CacheRootDirectory: #{cache_b}
      Style/StringLiterals:
        EnforcedStyle: single_quotes
    YAML

    create_file(file_a, source)
    create_file(file_b, source)
  end

  it 'keeps each project cache in its own configured root within one process' do
    # B -> A -> B
    _code, b_offenses = offense_count(file_b)
    _code, a_offenses = offense_count(file_a)
    _code, b_again = offense_count(file_b)

    expect(b_offenses).to eq(1)
    expect(a_offenses).to eq(0)
    expect(b_again).to eq(1)

    expect(cache_files(cache_a).size).to eq(1)
    expect(cache_files(cache_b).size).to eq(1)
    expect(cache_files(cache_a) & cache_files(cache_b)).to be_empty
  end

  it 'uses a global --cache-root override and restores per-project roots afterwards' do
    offense_count(file_b, ['--cache-root', override_root])
    offense_count(file_a, ['--cache-root', override_root])

    expect(cache_files(override_root).size).to eq(2)
    # The override must not write into the projects' own roots.
    expect(cache_files(cache_a)).to be_empty
    expect(cache_files(cache_b)).to be_empty

    # Populate the project roots, then override, then remove the override.
    offense_count(file_b)
    offense_count(file_b, ['--cache-root', override_root])
    _code, after = offense_count(file_b)

    expect(after).to eq(1)
    expect(cache_files(cache_b).size).to eq(1)
    expect(cached?(file_b)).to be(true)
  end

  it 'invalidates a changed config while the other project keeps using its cache' do
    offense_count(file_b)
    offense_count(file_a)

    create_file('project_a/.rubocop.yml', <<~YAML)
      inherit_from: #{shared_config.inspect}
      AllCops:
        CacheRootDirectory: #{cache_a}
      Style/StringLiterals:
        EnforcedStyle: single_quotes
    YAML

    _code, a_offenses = offense_count(file_a)
    _code, b_offenses = offense_count(file_b)

    expect(a_offenses).to eq(1)
    expect(b_offenses).to eq(1)
    # B's original cache entry is untouched and still serves a hit.
    expect(cache_files(cache_b).size).to eq(1)
    expect(cached?(file_b)).to be(true)
  end
end
