# frozen_string_literal: true

RSpec.describe "Providers / Restarting" do
  # A small system matching the maintenance scenario: two providers share a
  # connection, a third only writes to a log, and the replacement connection is
  # configured to fail the first time it is tried.
  #
  # `events` records every lifecycle action in order so the stop and start
  # sequences can be compared against the reported plan. `log` collects the lines
  # the log-only provider writes; it must stay append-only for the whole
  # maintenance window.
  let(:events) { [] }
  let(:log) { [] }
  let(:connection_attempts) { [] }
  let(:fail_first_replacement) { true }

  let(:container) {
    events = self.events
    log = self.log
    connection_attempts = self.connection_attempts
    fail_first_replacement = self.fail_first_replacement

    Class.new(Dry::System::Container) do
      register_provider(:logger) do
        start do
          register(:logger, ->(message) { log << message })
        end

        stop { events << :logger_stop }
      end

      register_provider(:db) do
        setting :url, default: "postgres://old/db"

        start do
          events << :db_start
          connection_attempts << config.url

          if fail_first_replacement && config.url.include?("new") && connection_attempts.count { |url| url.include?("new") } == 1
            events << :db_start_raised
            raise IOError, "replacement connection refused"
          end

          register(:conn, {url: config.url, closed: false})
        end

        stop do
          events << :db_stop
          target_container["conn"][:closed] = true
        end
      end

      register_provider(:billing) do
        start do
          events << :billing_start
          register(:billing, {conn: target_container["conn"]})
        end

        stop do
          events << :billing_stop
        end
      end

      register_provider(:notifications) do
        start do
          events << :notifications_start
          register(:notifications, {stream: "live"})
        end

        stop do
          events << :notifications_stop
        end
      end
    end
  }

  before do
    container.finalize!
    events.clear
    connection_attempts.clear
  end

  def switch_url(container, url)
    container.providers[:db].source.config.url = url
  end

  describe "restart plan" do
    it "restarts the requested provider and the started providers depending on it" do
      plan = container.restart_plan(:db)

      expect(plan.requested).to eq [:db]
      expect(plan.providers).to contain_exactly(:db, :billing)
      expect(plan.untouched).to contain_exactly(:logger, :notifications)
    end

    it "stops dependents before their dependencies and starts them in reverse" do
      plan = container.restart_plan(:db)

      expect(plan.stop_order).to eq [:billing, :db]
      expect(plan.start_order).to eq [:db, :billing]
    end

    it "leaves providers that only use the logger alone" do
      expect(container.restart_plan(:db).providers).not_to include(:notifications, :logger)
    end
  end

  describe "a successful restart" do
    before do
      switch_url(container, "postgres://new/db")
    end

    let(:fail_first_replacement) { false }

    it "stops dependents first, then starts dependencies first" do
      result = container.restart(:db)

      expect(result).to be_success
      expect(events).to eq %i[billing_stop db_stop db_start billing_start]
      expect(result.stopped).to eq %i[billing db]
      expect(result.started).to eq %i[db billing]
    end

    it "uses the replacement connection for every dependent provider" do
      container.restart(:db)

      expect(container["conn"][:url]).to eq "postgres://new/db"
      expect(container["billing"][:conn][:url]).to eq "postgres://new/db"
    end

    it "does not touch independent providers" do
      result = container.restart(:db)

      expect(events).not_to include(:logger_stop, :notifications_stop)
      expect(result.untouched).to contain_exactly(:logger, :notifications)
    end
  end

  describe "a restart whose replacement connection fails to start" do
    before do
      switch_url(container, "postgres://new/db")
    end

    let(:replacement_failure) { container.restart(:db) }

    it "reports which phase and provider failed" do
      expect(replacement_failure).to be_failure
      expect(replacement_failure.failure_phase).to eq :start
      expect(replacement_failure.failed_provider).to eq :db
      expect(replacement_failure.error).to be_an(IOError)
    end

    it "blocks providers depending on the failed provider" do
      expect(replacement_failure.blocked).to eq [:billing]
      expect(replacement_failure.available).to contain_exactly(:logger, :notifications)
    end

    it "keeps independent providers running and logging" do
      expect { container["logger"].("maintenance ongoing") }.not_to raise_error
      expect(container.providers[:notifications]).to be_running
      expect(container["notifications"]).to eq(stream: "live")
      expect(log).to eq ["maintenance ongoing"]
      expect(replacement_failure.untouched).to contain_exactly(:logger, :notifications)
    end

    it "leaves the connection components of the failed provider withdrawn" do
      replacement_failure

      expect(container.registered?("conn")).to be false
      expect(container.providers[:db]).not_to be_running
      expect(container.providers[:billing]).not_to be_running
    end

    it "records every stop and start action in a parseable form" do
      trail = replacement_failure.log

      expect(trail).to eq [
        "provider=billing phase=stop status=ok",
        "provider=db phase=stop status=ok",
        "provider=db phase=start status=failed error=IOError",
        "provider=billing phase=start status=blocked blocked_by=db"
      ]
    end
  end

  describe "the maintenance log" do
    let(:stream) { [] }

    it "stays parseable line by line throughout the restart" do
      switch_url(container, "postgres://new/db")

      container.restart(:db, on_event: -> event { stream << event.to_s })

      expect(stream.length).to eq 4
      stream.each do |line|
        expect(line).to match(/\Aprovider=\S+ phase=(stop|start) status=\S+( \S+=\S+)*\z/)
      end
    end

    it "keeps the log-only provider writing while events stream" do
      switch_url(container, "postgres://new/db")

      container.restart(:db, on_event: -> _event { container["logger"].("event received") })

      expect(log.length).to eq 4
      expect(log).to all(eq "event received")
    end
  end

  describe "components already in use" do
    let(:fail_first_replacement) { false }

    it "keeps the stopped provider's components registered until the replacement starts" do
      # Sample the container right as each lifecycle step runs. The connection must still
      # be resolvable throughout the stop phase, and only be replaced in the start phase.
      samples = []

      db = container.providers[:db]
      billing = container.providers[:billing]

      db.source.before(:start) { samples << [:db_start, target_container.registered?("conn")] }
      db.source.before(:stop) { samples << [:db_stop, target_container.registered?("conn")] }

      old_conn = container["conn"]

      container.restart(:db)

      expect(samples).to eq [[:db_stop, true], [:db_start, false]]
      expect(old_conn[:closed]).to be true
      expect(container["conn"]).not_to be old_conn
      expect(billing).to be_running
    end
  end

  describe "recovering after a failed restart" do
    it "starts previously blocked providers once their dependency starts again" do
      switch_url(container, "postgres://new/db")

      expect(container.restart(:db)).to be_failure

      switch_url(container, "postgres://replacement/db")
      result = container.restart(:db)

      expect(result).to be_success
      expect(result.providers).to contain_exactly(:db, :billing)
      expect(container.providers[:billing]).to be_running
      expect(container["billing"][:conn][:url]).to eq "postgres://replacement/db"
    end
  end

  describe "unknown providers" do
    it "raises the usual provider lookup error" do
      expect { container.restart(:missing) }
        .to raise_error(Dry::System::ProviderNotFoundError, /missing/)
    end
  end
end