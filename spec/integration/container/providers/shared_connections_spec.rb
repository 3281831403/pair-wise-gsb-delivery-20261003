# frozen_string_literal: true

RSpec.describe "Providers / Shared connections across importing containers" do
  before do
    module Test
      # A stand-in for an external directory client. Every time the provider starts, a new
      # connection is opened (and counted); every stop closes the current connection.
      class DirectoryConnection
        class << self
          attr_accessor :opened_count, :active_connection
        end

        self.opened_count = 0

        def self.open
          new.tap do |conn|
            self.opened_count += 1
            self.active_connection = conn
          end
        end

        attr_reader :id

        def initialize
          @id = self.class.opened_count + 1
          @closed = false
        end

        def close
          @closed = true
        end

        def closed?
          @closed
        end

        def usable?
          !closed?
        end
      end

      # The export-only service does not touch the directory connection through a provider
      # of its own and therefore must not contribute to the directory connection's
      # reference count.
      class ExportService
        def initialize(connection)
          @connection = connection
        end

        attr_reader :connection
      end
    end
  end

  # The source container hosts two providers:
  #
  # - `:directory` opens the shared directory connection (the connection under test)
  # - `:export` only serves exports, reusing the directory connection without acquiring it
  let(:source_container) do
    Class.new(Dry::System::Container) do
      register_provider(:directory) do
        start do
          register("directory.connection", Test::DirectoryConnection.open)
        end

        stop do
          target["directory.connection"].close
        end
      end

      register_provider(:export) do
        start do
          target.start(:directory)

          register("export.service", Test::ExportService.new(target["directory.connection"]))
        end
      end
    end
  end

  let(:directory_provider) { source_container.providers[:directory] }
  let(:export_provider) { source_container.providers[:export] }

  def importing_container(keys:)
    source = source_container

    Class.new(Dry::System::Container) do
      import from: source, as: :source, keys: keys
    end
  end

  specify "the connection stays open until the final using container shuts down" do
    # Two containers are permitted to import the directory connection.
    container_a = importing_container(keys: %w[directory.connection])
    container_b = importing_container(keys: %w[directory.connection])

    # A third container only asks for a key the source does not make available.
    container_c = importing_container(keys: %w[directory.unauthorized])

    # The first two containers each resolve the shared directory connection.
    connection_a = container_a["source.directory.connection"]
    connection_b = container_b["source.directory.connection"]

    expect(connection_a).to be(connection_b)
    expect(connection_a).to be_usable

    # Each successful user holds one reference. The export provider does not add to the
    # directory connection's hold count.
    expect(directory_provider.reference_count).to eq(2)
    expect(export_provider.reference_count).to eq(0)

    # The third container cannot obtain the unauthorized key, and its failed attempt does
    # not hold the directory connection.
    expect(container_c.key?("source.directory.unauthorized")).to be(false)
    expect(directory_provider.reference_count).to eq(2)

    expect { container_c.shutdown! }.not_to raise_error
    expect(directory_provider.reference_count).to eq(2)

    # Shutting down the first user releases only its own reference. The shared connection
    # must remain open because the second user is still using it.
    container_a.shutdown!

    expect(directory_provider.reference_count).to eq(1)
    expect(connection_b).to be_usable
    expect(directory_provider).to be_started

    # The export-only provider never counted as a holder of the directory connection.
    expect(export_provider.reference_count).to eq(0)

    # A later container can still resolve the same running connection.
    container_d = importing_container(keys: %w[directory.connection])
    connection_d = container_d["source.directory.connection"]

    expect(connection_d).to be(connection_b)
    expect(directory_provider.reference_count).to eq(2)

    # Shutting down the second user leaves the later container as the sole user, so the
    # connection is still not closed.
    container_b.shutdown!

    expect(directory_provider.reference_count).to eq(1)
    expect(connection_d).to be_usable

    # When the last user shuts down, the connection is stopped exactly once.
    opened_before_shutdown = Test::DirectoryConnection.opened_count

    container_d.shutdown!

    expect(directory_provider.reference_count).to eq(0)
    expect(directory_provider).to be_stopped
    expect(connection_d).to be_closed
    expect(Test::DirectoryConnection.opened_count).to eq(opened_before_shutdown)

    # Starting the provider again provides a brand new, usable connection.
    restarted_connection = source_container["directory.connection"]

    expect(restarted_connection).not_to be(connection_d)
    expect(restarted_connection).to be_usable
    expect(Test::DirectoryConnection.opened_count).to eq(opened_before_shutdown + 1)
  end

  specify "resolving the export service does not increase the directory connection count" do
    container = importing_container(keys: %w[export.service])

    export_service = container["source.export.service"]

    expect(export_service).to be_a(Test::ExportService)
    expect(export_provider.reference_count).to eq(1)
    expect(directory_provider.reference_count).to eq(0)

    container.shutdown!

    expect(export_provider.reference_count).to eq(0)
    expect(directory_provider.reference_count).to eq(0)
  end
end
