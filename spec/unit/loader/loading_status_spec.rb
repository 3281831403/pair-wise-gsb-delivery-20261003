# frozen_string_literal: true

require "dry/system/loader"

require "dry/system/component"
require "dry/system/config/namespace"
require "dry/system/identifier"
require "fileutils"
require "pathname"
require "tmpdir"

RSpec.describe Dry::System::Loader, "loading status and origin" do
  # A component whose source file is `plugins/<dir>/client.rb` within a container
  # rooted at `root`, with the given key and expected constant namespace.
  def component_for(dir, key:, const:, root:)
    Dry::System::Component.new(
      Dry::System::Identifier.new(key),
      file_path: root.join("plugins", dir, "client.rb").to_s,
      namespace: Dry::System::Config::Namespace.new(
        path: dir,
        key: dir,
        const: const
      ),
      root: root
    )
  end

  def write(path, contents)
    FileUtils.mkdir_p(File.dirname(path))
    File.open(path, "wb") do |file|
      file.write(contents)
      file.flush
      file.fsync
    end
  end

  around do |example|
    load_path = $LOAD_PATH.dup

    Dir.mktmpdir do |dir|
      @root = Pathname(dir)
      $LOAD_PATH.unshift(@root.join("plugins").to_s)
      example.run
    end
  ensure
    $LOAD_PATH.replace(load_path)
  end

  after do
    %i[One Two Client].each do |mod|
      Object.send(:remove_const, mod) if Object.const_defined?(mod, false)
    end
  end

  let(:file_one) { @root.join("plugins/one/client.rb").to_s }
  let(:file_two) { @root.join("plugins/two/client.rb").to_s }

  describe "#load! with distinct constant namespaces" do
    let(:component_one) { component_for("one", key: "one.client", const: "one", root: @root) }
    let(:component_two) { component_for("two", key: "two.client", const: "two", root: @root) }

    it "returns the constant provided by the component's own file" do
      write(file_one, "module One\n  class Client\n  end\nend\n")

      expect(described_class.load!(component_one)).to be One::Client
    end

    it "returns each component's own class, even with identical class names" do
      write(file_one, "module One\n  class Client\n  end\nend\n")
      write(file_two, "module Two\n  class Client\n  end\nend\n")

      expect(described_class.load!(component_one)).to be One::Client
      expect(described_class.load!(component_two)).to be Two::Client
      expect(One::Client).not_to be Two::Client
    end

    context "when the file only establishes the outer namespace and then raises" do
      before do
        write(file_one, "module One\nend\nraise 'initialization interrupted'\n")
        write(file_two, "module Two\n  class Client\n  end\nend\n")
      end

      it "reports the failure against the original component" do
        described_class.load!(component_two)

        expect { described_class.load!(component_one) }
          .to raise_error(Dry::System::ComponentNotLoadableError) { |error|
            expect(error.message).to include("'one.client'")
            expect(error.load_error).to be_a(RuntimeError)
            expect(error.load_error.message).to eq "initialization interrupted"
            expect(error.cause).to be error.load_error
          }
      end

      it "does not mark the component as loaded" do
        described_class.load!(component_two)

        expect { described_class.load!(component_one) }
          .to raise_error(Dry::System::ComponentNotLoadableError)

        expect(described_class.loaded_in?(component_one)).to be false
      end

      it "leaves the neighbouring plugin working with its own class" do
        expect(described_class.load!(component_two)).to be Two::Client

        expect { described_class.load!(component_one) }
          .to raise_error(Dry::System::ComponentNotLoadableError)

        expect(described_class.load!(component_two)).to be Two::Client
      end

      it "retries after the file is fixed, resolving each to its own namespace" do
        expect { described_class.load!(component_one) }
          .to raise_error(Dry::System::ComponentNotLoadableError)

        write(file_one, "module One\n  class Client\n  end\nend\n")

        expect(described_class.load!(component_one)).to be One::Client
        expect(described_class.load!(component_two)).to be Two::Client
        expect(described_class.source_file(component_one)).to eq file_one
        expect(described_class.source_file(component_two)).to eq file_two
      end
    end

    context "when the file defines its constant and then raises" do
      it "surfaces the file's own error rather than a loader error" do
        write(file_one, <<~RUBY)
          module One
            class Client
            end
          end
          raise "boom"
        RUBY

        expect { described_class.load!(component_one) }
          .to raise_error(RuntimeError, "boom")
      end
    end
  end

  describe "#load! with a shared (top-level) constant namespace" do
    let(:component_one) { component_for("one", key: "one.client", const: nil, root: @root) }
    let(:component_two) { component_for("two", key: "two.client", const: nil, root: @root) }

    before do
      # The first component's file loads successfully but defines no Client; the
      # neighbour provides the top-level Client the first component would expect.
      write(file_one, "module One\nend\n")
      write(file_two, "class Client\nend\n")
    end

    it "does not accept the neighbouring component's same-named constant" do
      expect(described_class.load!(component_two)).to be Client

      expect { described_class.load!(component_one) }
        .to raise_error(Dry::System::ComponentNotLoadableError) { |error|
          expect(error.message).to include("'one.client'")
          expect(error.message).to include("Looking for Client.")
          expect(error.defined_in).to eq file_two
        }
    end

    it "reports the foreign constant's origin through source_file / loaded_in?" do
      described_class.load!(component_two)

      expect(described_class.source_file(component_one)).to eq file_two
      expect(described_class.loaded_in?(component_one)).to be false
    end

    context "after the failing file defines its own constant" do
      # A top-level constant can only be defined once, so this verifies the retry
      # path rejects the stale neighbour-provided definition rather than silently
      # accepting it.
      it "keeps rejecting a constant that still comes from the neighbour" do
        described_class.load!(component_two)

        expect { described_class.load!(component_one) }
          .to raise_error(Dry::System::ComponentNotLoadableError)

        expect(described_class.loaded_in?(component_one)).to be false
      end
    end
  end

  describe "#source_location / #source_file / #loaded_in?" do
    let(:component_one) { component_for("one", key: "one.client", const: "one", root: @root) }
    let(:component_two) { component_for("two", key: "two.client", const: "two", root: @root) }

    before do
      write(file_one, "module One\n  class Client\n  end\nend\n")
      write(file_two, "module Two\n  class Client\n  end\nend\n")
    end

    it "reports where each component's constant actually comes from" do
      described_class.load!(component_one)
      described_class.load!(component_two)

      expect(described_class.source_file(component_one)).to eq file_one
      expect(described_class.source_file(component_two)).to eq file_two
      expect(described_class.loaded_in?(component_one)).to be true
      expect(described_class.loaded_in?(component_two)).to be true
    end

    it "returns nil for a constant that is not defined" do
      component = component_for("three", key: "three.client", const: "three", root: @root)

      expect(described_class.source_location(component)).to be nil
      expect(described_class.source_file(component)).to be nil
      expect(described_class.loaded_in?(component)).to be false
    end
  end
end

