# frozen_string_literal: true

RSpec.describe "Providers / Restart edge cases" do
  def build_container(&block)
    Class.new(Dry::System::Container, &block)
  end

  describe "dependency cycles" do
    it "refuses to order a restart when observed dependencies form a cycle" do
      container = build_container do
        register_provider(:a) do
          start { register(:a, 1) }
          stop { }
        end

        register_provider(:b) do
          start do
            register(:b, 2)
          end
          stop { }
        end
      end

      container.finalize!

      # Introduce the cycle after the fact, the way mutually-recursive providers would.
      container.providers[:a].add_dependency(:b)
      container.providers[:b].add_dependency(:a)
      container.providers[:a].commit_dependencies
      container.providers[:b].commit_dependencies

      expect { container.restart_plan(:a) }
        .to raise_error(Dry::System::ProviderRestartOrderError, /cycle/)
    end
  end

  describe "a provider that fails to stop" do
    it "does not start it again and does not start its dependents" do
      container = build_container do
        register_provider(:db) do
          start { register(:db, "db") }
          stop { raise IOError, "cannot close" }
        end

        register_provider(:billing) do
          start { register(:billing, target_container["db"]) }
          stop { }
        end
      end

      container.finalize!

      result = container.restart(:db)

      expect(result).to be_failure
      expect(result.failure_phase).to eq :stop
      expect(result.failed_provider).to eq :db
      expect(result.started).to be_empty
      expect(result.blocked).to eq [:billing]
      expect(result.trail).to eq(
        billing: [[:stop, :ok], [:start, :blocked]],
        db: [[:stop, :failed], [:start, :skipped]]
      )
    end
  end

  describe "providers that were never started" do
    it "are not pulled into a restart of their dependency" do
      container = build_container do
        register_provider(:db) { start { register(:db, "db") } }
        register_provider(:reporting) { start { register(:reporting, target_container["db"]) } }
      end

      container.start(:db)

      expect(container.restart_plan(:db).providers).to eq [:db]
      expect(container.restart_plan(:db).untouched).to eq [:reporting]
    end
  end

  describe "dependencies discovered from explicit provider starts" do
    it "treats a provider started via `target.start` as a dependency" do
      container = build_container do
        register_provider(:logger) { start { register(:logger, "logger") } }
        register_provider(:client) do
          start do
            target.start(:logger)
            register(:client, {logger: target_container["logger"]})
          end
        end
      end

      container.finalize!

      expect(container.providers[:client].observed_dependencies).to eq [:logger]
      expect(container.restart_plan(:logger).stop_order).to eq %i[client logger]
      expect(container.restart_plan(:logger).start_order).to eq %i[logger client]

      expect(container.restart(:logger)).to be_success
      expect(container["client"][:logger]).to eq "logger"
    end
  end

  describe "namespaced providers" do
    it "withdraws and replaces components under their namespaced keys" do
      container = build_container do
        register_provider(:db, namespace: true) do
          setting :url, default: "one"
          start { register(:conn, config.url) }
        end

        register_provider(:reporting) do
          start { register(:reporting, target_container["db.conn"]) }
        end
      end

      container.finalize!

      container.providers[:db].source.config.url = "two"
      expect(container.restart(:db)).to be_success

      expect(container["db.conn"]).to eq "two"
      expect(container["reporting"]).to eq "two"
      expect(container.providers[:db].applied_keys).to eq ["db.conn"]
    end
  end

  describe "repeated restarts" do
    it "rolls the dependencies back into the stopped set each time" do
      container = build_container do
        register_provider(:db) do
          setting :url, default: "one"
          start { register(:db, config.url) }
        end
        register_provider(:reporting) { start { register(:reporting, target_container["db"]) } }
      end

      container.finalize!

      container.providers[:db].source.config.url = "two"
      expect(container.restart(:db)).to be_success

      container.providers[:db].source.config.url = "three"
      expect(container.restart(:db)).to be_success

      expect(container["db"]).to eq "three"
      expect(container["reporting"]).to eq "three"
      expect(container.providers[:reporting].observed_dependencies).to eq [:db]
    end
  end

  describe "Dry::System::Provider#reset" do
    it "withdraws only the components it still owns" do
      container = build_container do
        register_provider(:db) { start { register(:db, "db") } }
      end

      container.finalize!
      provider = container.providers[:db]

      provider.reset

      expect(container.registered?("db")).to be false
      expect(provider.statuses).to be_empty
    end

    it "leaves a key alone when another registration replaced it" do
      container = build_container do
        register_provider(:db) { start { register(:db, "db") } }
      end

      container.finalize!
      provider = container.providers[:db]

      # Simulate a later owner of the same key (registration outside a restart is
      # rejected once the container is frozen, so swap the item directly).
      container._container["db"] = container._container["db"].map(->(_) { "someone else" })

      provider.reset

      expect(container["db"]).to eq "someone else"
    end
  end
end