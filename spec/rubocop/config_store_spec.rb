# frozen_string_literal: true

RSpec.describe RuboCop::ConfigStore do
  include FileHelper

  subject(:config_store) { described_class.new }

  before do
    allow(RuboCop::ConfigLoader).to receive(:configuration_file_for) do |arg|
      # File tree:
      # file1
      # dir/.rubocop.yml
      # dir/file2
      # dir/subdir/file3
      "#{arg.include?('dir') ? 'dir' : '.'}/.rubocop.yml"
    end
    allow(RuboCop::ConfigLoader).to receive(:configuration_from_file) { |arg| arg }
    allow(RuboCop::ConfigLoader).to receive(:load_file) { |arg| RuboCop::Config.new(arg) }
    allow(RuboCop::ConfigLoader)
      .to receive(:merge_with_default) { |config| "merged #{config.to_h}" }
    allow(RuboCop::ConfigLoader).to receive(:default_configuration).and_return('default config')
    allow(RuboCop::ConfigLoader).to receive(:apply_default_overrides) { |arg| arg }
  end

  describe '.for' do
    it 'always uses config specified in command line' do
      config = { options_config: true }
      config_store.options_config = config
      expect(config_store.for('file1')).to eq("merged #{config}")
    end

    context 'when no config specified in command line' do
      it 'gets config path and config from cache if available' do
        expect(RuboCop::ConfigLoader).to receive(:configuration_file_for).with('dir').once
        expect(RuboCop::ConfigLoader).to receive(:configuration_file_for).with('dir/subdir').once
        # The stub returns the same config path for dir and dir/subdir.
        expect(RuboCop::ConfigLoader)
          .to receive(:configuration_from_file)
          .with('dir/.rubocop.yml', check: true).once

        config_store.for('dir/file2')
        config_store.for('dir/file2')
        config_store.for('dir/subdir/file3')
      end

      it 'searches for config path if not available in cache' do
        expect(RuboCop::ConfigLoader).to receive(:configuration_file_for).once
        expect(RuboCop::ConfigLoader).to receive(:configuration_from_file).once

        config_store.for('file1')
      end

      context 'when --force-default-config option is specified' do
        it 'uses default config without searching for config path' do
          expect(RuboCop::ConfigLoader).not_to receive(:configuration_file_for)
          expect(RuboCop::ConfigLoader).not_to receive(:configuration_from_file)

          config_store.force_default_config!

          expect(config_store.for('file1')).to eq('default config')
        end
      end
    end
  end

  describe '#refresh', :isolated_environment do
    let(:root) { File.realpath(Dir.pwd) }
    let(:shared_config) { File.join(root, 'shared.yml') }
    let(:new_shared_config) { File.join(root, 'new-shared.yml') }
    let(:project_a_config) { File.join(root, 'a', '.rubocop.yml') }
    let(:project_b_config) { File.join(root, 'b', '.rubocop.yml') }
    let(:project_c_config) { File.join(root, 'c', '.rubocop.yml') }
    let(:file_a) { File.join(root, 'a', 'example.rb') }
    let(:file_b) { File.join(root, 'b', 'example.rb') }
    let(:file_c) { File.join(root, 'c', 'example.rb') }
    let(:parse_counts) { Hash.new(0) }
    let(:read_files) { [] }

    before do
      allow(RuboCop::ConfigLoader)
        .to receive(:configuration_from_file)
        .and_wrap_original do |original, path, **options|
          parse_counts[File.expand_path(path)] += 1
          original.call(path, **options)
        end
      allow(RuboCop::ConfigLoader)
        .to receive(:load_yaml_configuration)
        .and_wrap_original do |original, path|
          read_files << File.expand_path(path)
          original.call(path)
        end

      create_file(shared_config, <<~YAML)
        Layout/LineLength:
          Max: 80
        Layout/IndentationWidth:
          Width: 4
      YAML
      create_file(project_a_config, 'inherit_from: ../shared.yml')
      create_file(project_b_config, <<~YAML)
        inherit_from: ../shared.yml
        Layout/LineLength:
          Max: 100
      YAML
      create_file(project_c_config, <<~YAML)
        Layout/LineLength:
          Max: 60
      YAML
    end

    def cop_setting(config, cop_name, key)
      config.for_cop(cop_name)[key]
    end

    it 'refreshes only affected projects and retains the last usable configuration on failure',
       :aggregate_failures do
      max_for = ->(file) { cop_setting(config_store.for_file(file), 'Layout/LineLength', 'Max') }
      width_for = lambda do |file|
        cop_setting(config_store.for_file(file), 'Layout/IndentationWidth', 'Width')
      end

      expect(max_for.call(file_a)).to eq(80)
      expect(max_for.call(file_b)).to eq(100)
      expect(width_for.call(file_b)).to eq(4)
      expect(max_for.call(file_c)).to eq(60)

      create_file(shared_config, <<~YAML)
        Layout/LineLength:
          Max: 90
        Layout/IndentationWidth:
          Width: 3
      YAML
      parse_counts.clear

      result = config_store.refresh(shared_config)

      expect(result).to be_success
      expect(result.updated_paths).to contain_exactly(project_a_config, project_b_config)
      expect(parse_counts).to eq(project_a_config => 1, project_b_config => 1)
      expect(max_for.call(file_a)).to eq(90)
      expect(max_for.call(file_b)).to eq(100)
      expect(width_for.call(file_a)).to eq(3)
      expect(width_for.call(file_b)).to eq(3)
      expect(max_for.call(file_c)).to eq(60)

      create_file(project_a_config, 'inherit_from: new-shared.yml')
      create_file(new_shared_config, 'Layout/LineLength: [')
      parse_counts.clear
      read_files.clear

      result = config_store.refresh(project_a_config)

      expect(result).to be_failure
      expect(result.stale_paths).to eq([project_a_config])
      expect(config_store.status_for_file(file_a)).to eq(:stale)
      expect(parse_counts).to eq(project_a_config => 1)
      expect(read_files).to include(project_a_config, new_shared_config)
      expect(config_store.dependencies_for_file(file_a))
        .to include(project_a_config, new_shared_config)
      expect(config_store.dependencies_for_file(file_a)).not_to include(shared_config)
      expect(max_for.call(file_a)).to eq(90)
      expect(width_for.call(file_a)).to eq(3)
      expect(max_for.call(file_b)).to eq(100)
      expect(width_for.call(file_b)).to eq(3)

      create_file(shared_config, <<~YAML)
        Layout/LineLength:
          Max: 95
        Layout/IndentationWidth:
          Width: 2
      YAML
      parse_counts.clear

      result = config_store.refresh(shared_config)

      expect(result.updated_paths).to eq([project_b_config])
      expect(parse_counts).to eq(project_b_config => 1)
      expect(width_for.call(file_a)).to eq(3)
      expect(width_for.call(file_b)).to eq(2)

      create_file(new_shared_config, <<~YAML)
        Layout/LineLength:
          Max: 120
        Layout/IndentationWidth:
          Width: 2
      YAML
      parse_counts.clear

      result = config_store.refresh(new_shared_config)

      expect(result).to be_success
      expect(result.updated_paths).to eq([project_a_config])
      expect(parse_counts).to eq(project_a_config => 1)
      expect(config_store.status_for_file(file_a)).to eq(:fresh)
      expect(max_for.call(file_a)).to eq(120)
      expect(width_for.call(file_a)).to eq(2)

      create_file(shared_config, <<~YAML)
        Layout/LineLength:
          Max: 95
        Layout/IndentationWidth:
          Width: 1
      YAML
      parse_counts.clear

      result = config_store.refresh(shared_config)

      expect(result.updated_paths).to eq([project_b_config])
      expect(parse_counts).to eq(project_b_config => 1)
      expect(width_for.call(file_a)).to eq(2)
      expect(width_for.call(file_b)).to eq(1)
    end

    it 'does not change regular reads until refresh is requested' do
      expect(cop_setting(config_store.for_file(file_c), 'Layout/LineLength', 'Max')).to eq(60)

      create_file(project_c_config, <<~YAML)
        Layout/LineLength:
          Max: 70
      YAML

      expect(cop_setting(config_store.for_file(file_c), 'Layout/LineLength', 'Max')).to eq(60)

      config_store.refresh(project_c_config)

      expect(cop_setting(config_store.for_file(file_c), 'Layout/LineLength', 'Max')).to eq(70)
    end

    it 're-resolves directories when a nearer config is created or removed' do
      nested_dir = File.join(root, 'a', 'nested')
      nested_config = File.join(nested_dir, '.rubocop.yml')
      nested_file = File.join(nested_dir, 'example.rb')

      expect(cop_setting(config_store.for_file(nested_file), 'Layout/LineLength', 'Max')).to eq(80)

      create_file(nested_config, <<~YAML)
        Layout/LineLength:
          Max: 70
      YAML

      config_store.refresh(nested_config)

      expect(cop_setting(config_store.for_file(nested_file), 'Layout/LineLength', 'Max')).to eq(70)

      FileUtils.rm(nested_config)
      config_store.refresh(nested_config)

      expect(cop_setting(config_store.for_file(nested_file), 'Layout/LineLength', 'Max')).to eq(80)
    end
  end
end
