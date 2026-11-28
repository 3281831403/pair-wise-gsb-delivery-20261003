# frozen_string_literal: true

RSpec.describe "Loading components from neighbouring files with the same class name" do
  # Drives the same end-to-end scenario for both the default loader and the
  # autoloading (Zeitwerk) loader.
  def write(path, contents)
    Pathname.new(path).dirname.mkpath
    File.open(path, "wb") do |file|
      file.write(contents)
      file.flush
      file.fsync
    end
  end

  def attempt(container, key)
    container[key]
  rescue Exception => e # rubocop:disable Lint/RescueException
    e
  end

  after do
    %i[One Two].each do |mod|
      Object.send(:remove_const, mod) if Object.const_defined?(mod, false)
    end
  end

  shared_examples "a loader that tracks load origin" do
    let(:one_file) { @dir.join("lib/one/client.rb").to_s }
    let(:two_file) { @dir.join("lib/two/client.rb").to_s }

    it "rejects a same-named constant from a neighbour, then resolves each to its own class" do
      # First round: the first plugin's file only creates the outer module and
      # then raises. The second plugin keeps working with the same class name.
      write one_file, <<~RUBY
        module One
        end
        raise "initialization interrupted"
      RUBY
      write two_file, <<~RUBY
        module Two
          class Client
          end
        end
      RUBY

      failure = attempt(container, "one.client")
      expect(failure).to be_a Dry::System::ComponentNotLoadableError
      expect(failure.message).to include("'one.client'")
      expect(failure.message).to include(one_file)
      expect(failure.load_error).to be_a RuntimeError
      expect(failure.load_error.message).to eq "initialization interrupted"

      expect(container["two.client"]).to be_an_instance_of Two::Client

      # Fix the original file and retry.
      write one_file, <<~RUBY
        module One
          class Client
          end
        end
      RUBY

      one = container["one.client"]
      two = container["two.client"]

      expect(one).to be_an_instance_of One::Client
      expect(two).to be_an_instance_of Two::Client
      expect(one.class).not_to be two.class
      expect(Object.const_source_location("One::Client").first).to eql one_file
      expect(Object.const_source_location("Two::Client").first).to eql two_file
    end
  end

  context "with the default loader" do
    let(:container) {
      root = @dir

      Class.new(Dry::System::Container) do
        configure do |config|
          config.root = root
          config.component_dirs.add "lib"
        end
      end
    }

    before :context do
      @dir = make_tmp_directory
    end

    it_behaves_like "a loader that tracks load origin"
  end

  context "with the Zeitwerk plugin" do
    let(:container) {
      root = @dir

      Class.new(Dry::System::Container) do
        use :zeitwerk

        configure do |config|
          config.root = root
          config.component_dirs.add "lib"
        end
      end
    }

    before do
      allow(Zeitwerk::Loader).to receive(:new).and_return(ZeitwerkLoaderRegistry.new_loader)
    end

    after { ZeitwerkLoaderRegistry.clear }

    before :context do
      @dir = make_tmp_directory
    end

    it_behaves_like "a loader that tracks load origin"
  end
end
