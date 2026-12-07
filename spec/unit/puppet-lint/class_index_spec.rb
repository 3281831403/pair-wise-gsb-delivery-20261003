require 'spec_helper'
require 'tempfile'
require 'fileutils'

describe PuppetLint::ClassIndex do
  let(:red_root) { '/environments/red' }
  let(:blue_root) { '/environments/blue' }

  let(:red_base) do
    {
      root: red_root,
      path: "#{red_root}/worker/manifests/base.pp",
      code: "class worker::base {\n}\n"
    }
  end

  let(:blue_base) do
    {
      root: blue_root,
      path: "#{blue_root}/worker/manifests/base.pp",
      code: "class worker::base {\n}\n"
    }
  end

  let(:red_site) do
    {
      root: red_root,
      path: "#{red_root}/manifests/site.pp",
      code: "include worker::base\n"
    }
  end

  describe '.resolve' do
    context 'with two roots defining the same class' do
      subject(:report) do
        described_class.resolve([red_base, blue_base, red_site], roots: [red_root, blue_root])
      end

      it 'reports both declared roots as available' do
        expect(report[:roots]).to contain_exactly(
          a_hash_including(root: red_root, available: true),
          a_hash_including(root: blue_root, available: true)
        )
      end

      it 'resolves the red reference only against the red root' do
        reference = report[:references].first
        expect(reference[:name]).to eq('worker::base')
        expect(reference[:root]).to eq(red_root)
        expect(reference[:status]).to eq(:resolved)
        expect(reference[:resolved][:root]).to eq(red_root)
      end

      it 'never offers the blue definition as a candidate for the red reference' do
        candidate_roots = report[:references].first[:candidates].map { |candidate| candidate[:root] }
        expect(candidate_roots).to all(eq(red_root))
        expect(candidate_roots).not_to include(blue_root)
      end

      it 'keeps the blue definition as a distinct file rather than merging it with red' do
        blue_definition = report[:definitions]['worker::base'].find do |definition|
          definition[:root] == blue_root
        end
        red_definition = report[:definitions]['worker::base'].find do |definition|
          definition[:root] == red_root
        end

        expect(blue_definition[:path]).to eq(blue_base[:path])
        expect(red_definition[:path]).to eq(red_base[:path])
        expect(blue_definition[:path]).not_to eq(red_definition[:path])
      end

      it 'pairs the chosen token with its actual file name and location' do
        resolved = report[:references].first[:resolved]
        expect(resolved[:relative_path]).to eq('worker/manifests/base.pp')
        expect(resolved[:line]).to eq(1)
        expect(resolved[:column]).to eq(7)
        expect(resolved[:keyword]).to eq('class')
      end
    end

    context 'when the active root contains two same-named definitions' do
      let(:red_alt) do
        {
          root: red_root,
          path: "#{red_root}/worker/manifests/alt.pp",
          code: "class worker::base {\n}\n"
        }
      end

      subject(:report) do
        described_class.resolve([red_base, red_alt, blue_base, red_site], roots: [red_root, blue_root])
      end

      it 'exposes both real candidates from the active root' do
        reference = report[:references].first
        expect(reference[:status]).to eq(:ambiguous)
        expect(reference[:candidates].length).to eq(2)
        expect(reference[:candidates].map { |candidate| candidate[:relative_path] })
          .to contain_exactly('worker/manifests/base.pp', 'worker/manifests/alt.pp')
      end

      it 'still excludes the same-named definition from the other root' do
        reference = report[:references].first
        expect(reference[:candidates].map { |candidate| candidate[:root] }).to all(eq(red_root))
      end

      it 'keeps a deterministic primary selection' do
        expect(report[:references].first[:resolved][:relative_path])
          .to eq('worker/manifests/alt.pp')
      end
    end

    context 'when the traversal order is rearranged' do
      let(:manifests) { [red_base, blue_base, red_site] }

      it 'produces the same report regardless of input order' do
        first = described_class.resolve(manifests, roots: [red_root, blue_root])
        second = described_class.resolve(manifests.reverse, roots: [blue_root, red_root])

        expect(second).to eq(first)
      end
    end

    context 'when a class name is chosen dynamically' do
      let(:dynamic_site) do
        {
          root: red_root,
          path: "#{red_root}/manifests/dynamic.pp",
          code: "$klass = 'worker::base'\ninclude $klass\n"
        }
      end

      subject(:report) do
        described_class.resolve([red_base, dynamic_site], roots: [red_root])
      end

      it 'keeps the reference uncertain instead of guessing' do
        reference = report[:references].first
        expect(reference[:dynamic]).to be(true)
        expect(reference[:status]).to eq(:dynamic)
        expect(reference[:name]).to be_nil
        expect(reference[:candidates]).to be_empty
        expect(reference[:message]).to include('runtime')
      end
    end

    context 'when a reference has no definition in its root' do
      let(:missing_site) do
        {
          root: red_root,
          path: "#{red_root}/manifests/missing.pp",
          code: "include worker::absent\n"
        }
      end

      subject(:report) do
        described_class.resolve([missing_site], roots: [red_root])
      end

      it 'reports the unresolved boundary and what is missing' do
        reference = report[:references].first
        expect(reference[:status]).to eq(:unresolved)
        expect(reference[:resolved]).to be_nil
        expect(reference[:candidates]).to be_empty
        expect(reference[:message])
          .to eq("no definition of worker::absent found in search root #{red_root.inspect}")
      end
    end

    context 'when defined types are used as definitions' do
      let(:defined_type) do
        {
          root: red_root,
          path: "#{red_root}/worker/manifests/thing.pp",
          code: "define worker::thing() {\n}\n"
        }
      end

      let(:usage) do
        {
          root: red_root,
          path: "#{red_root}/manifests/use.pp",
          code: "include worker::thing\n"
        }
      end

      subject(:report) do
        described_class.resolve([defined_type, usage], roots: [red_root])
      end

      it 'indexes defined type definitions and records the define keyword' do
        resolved = report[:references].first[:resolved]
        expect(resolved[:name]).to eq('worker::thing')
        expect(resolved[:keyword]).to eq('define')
      end
    end
  end

  describe '.resolve_files' do
    around do |example|
      Dir.mktmpdir do |directory|
        @tmp = directory
        example.run
      end
    end

    let(:readable_root) { File.join(@tmp, 'red') }
    let(:missing_root) { File.join(@tmp, 'green') }

    let(:readable_file) do
      path = File.join(readable_root, 'worker', 'manifests', 'base.pp')
      FileUtils.mkdir_p(File.dirname(path))
      File.write(path, "class worker::base {\n}\n")
      { root: readable_root, path: path }
    end

    let(:site_file) do
      path = File.join(readable_root, 'manifests', 'site.pp')
      FileUtils.mkdir_p(File.dirname(path))
      File.write(path, "include worker::base\n")
      { root: readable_root, path: path }
    end

    let(:missing_file) do
      { root: missing_root, path: File.join(missing_root, 'manifests', 'site.pp') }
    end

    it 'still delivers confirmed definitions when one root cannot be read' do
      report = described_class.resolve_files(
        [readable_file, site_file, missing_file],
        roots: [readable_root, missing_root]
      )

      expect(report[:roots]).to contain_exactly(
        a_hash_including(root: readable_root, available: true),
        a_hash_including(root: missing_root, available: false, error: include('unable to read'))
      )

      resolved = report[:references].find { |reference| reference[:name] == 'worker::base' }
      expect(resolved[:status]).to eq(:resolved)
      expect(resolved[:resolved][:path]).to eq(readable_file[:path])
    end

    it 'allows a later retry to replace the earlier missing state' do
      described_class.resolve_files([missing_file], roots: [missing_root])

      retried_path = File.join(missing_root, 'worker', 'manifests', 'base.pp')
      FileUtils.mkdir_p(File.dirname(retried_path))
      File.write(retried_path, "class worker::base {\n}\n")
      retried_site = File.join(missing_root, 'manifests', 'site.pp')
      FileUtils.mkdir_p(File.dirname(retried_site))
      File.write(retried_site, "include worker::base\n")

      retry_report = described_class.resolve_files(
        [{ root: missing_root, path: retried_path }, { root: missing_root, path: retried_site }],
        roots: [missing_root]
      )

      expect(retry_report[:roots]).to contain_exactly(
        a_hash_including(root: missing_root, available: true)
      )
      expect(retry_report[:references].first[:status]).to eq(:resolved)
    end
  end

  describe 'backwards compatibility' do
    it 'leaves the single file PuppetLint entry point working' do
      linter = PuppetLint.new
      linter.path = 'spec/fixtures/test/manifests/init.pp'
      linter.code = File.read('spec/fixtures/test/manifests/init.pp')
      linter.run

      expect(linter.problems).to eq([])
    end
  end
end
