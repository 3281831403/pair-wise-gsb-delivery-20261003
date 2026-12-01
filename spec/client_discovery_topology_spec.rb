# frozen_string_literal: true

describe "Client - discovery topology" do
  # A client that is connected to a server, as far as the handling of INFO
  # goes: the pool and the current URI, but no socket. A server that learns
  # of the rest of the cluster sends INFO lines on the established
  # connection, which is what these examples replay.
  def client(current_uri, servers = [])
    NATS::IO::Client.new.tap do |nats|
      nats.instance_variable_set(:@uri, URI.parse(current_uri))
      nats.instance_variable_set(:@options, {dont_randomize_servers: true, reconnect_time_wait: 0})
      nats.instance_variable_set(:@server_pool, servers)
    end
  end

  def pool(nats)
    nats.instance_variable_get(:@server_pool)
  end

  def pool_urls(nats)
    pool(nats).map { |srv| srv[:uri].to_s }
  end

  def announce(nats, urls)
    nats.send(:process_info, {connect_urls: urls}.to_json)
  end

  # A discovered candidate that a failed attempt left in the pool.
  def failed_candidate(url)
    {uri: URI.parse(url), hostname: URI.parse(url).hostname, discovered: true,
     reconnect_attempts: 1, was_connected: true}
  end

  it "keeps one candidate for an endpoint that an INFO names more than once" do
    nats = client("nats://host:4222")

    announce(nats, %w[other:4222 other:4222 other:5222])

    expect(pool_urls(nats)).to eql(["nats://other:4222", "nats://other:5222"])
  end

  it "keeps one candidate for an endpoint that a later INFO names again" do
    nats = client("nats://host:4222")

    announce(nats, %w[other:4222 other:4222 other:5222])
    announce(nats, %w[other:4222 other:4222 other:5222])

    expect(pool_urls(nats)).to eql(["nats://other:4222", "nats://other:5222"])
    expect(nats.discovered_servers.count).to eql(2)
  end

  it "keeps a failed candidate where it is, with the attempts it has made" do
    failed = failed_candidate("nats://other:4222")
    nats = client("nats://host:4222", [failed])

    announce(nats, %w[other:4222 other:4222 other:5222])

    expect(pool(nats).first).to be(failed)
    expect(failed[:reconnect_attempts]).to eql(1)
    expect(failed[:was_connected]).to eql(true)
    expect(pool_urls(nats)).to eql(["nats://other:4222", "nats://other:5222"])
  end

  it "does not add the server that listed the endpoint" do
    nats = client("nats://host:4222")

    announce(nats, %w[host:4222 other:4222 host:4222])

    expect(pool_urls(nats)).to eql(["nats://other:4222"])
  end

  it "does not change the attempt already under way when a new INFO arrives" do
    nats = client("nats://host:4222")
    announce(nats, %w[other:4222 other:5222])

    picked = nats.send(:select_next_server)
    announce(nats, %w[other:4222 other:4222 other:5222 other:6222])

    expect(nats.uri).to be(picked[:uri])
    expect(picked[:reconnect_attempts]).to eql(1)
    expect(pool_urls(nats)).to eql(["nats://other:5222", "nats://other:6222"])
  end

  it "keeps servers of one host on different ports apart" do
    nats = client("nats://host:4222")

    announce(nats, %w[other:4222 other:5222 other:4222 other:5222])

    expect(pool_urls(nats)).to eql(["nats://other:4222", "nats://other:5222"])
  end

  it "takes addresses that parse alike as one endpoint" do
    configured = {uri: URI.parse("nats://other:4222"), hostname: "other"}
    nats = client("nats://host:4222", [configured])

    announce(nats, %w[other:4222 nats://other:4222 other:4222])

    expect(pool(nats)).to eql([configured])
  end

  it "keeps the settings of a configured candidate that an INFO names again" do
    configured = {uri: URI.parse("nats://alice:secret@other:4222"), hostname: "other"}
    nats = client("nats://host:4222", [configured])

    announce(nats, %w[other other:4222 other:5222 other:4222])

    expect(pool(nats).first).to be(configured)
    expect(configured[:uri].user).to eql("alice")
    expect(configured[:uri].password).to eql("secret")
    expect(pool_urls(nats)).to eql(["nats://alice:secret@other:4222", "nats://other:5222"])
  end

  it "does not dial a failed candidate twice in a row for one announcement" do
    failed = failed_candidate("nats://other:4222")
    nats = client("nats://host:4222", [failed, {uri: URI.parse("nats://other:5222"), hostname: "other"}])

    announce(nats, %w[other:4222 other:4222 other:5222])

    expect(pool_urls(nats)).to eql(["nats://other:4222", "nats://other:5222"])
    expect(pool(nats).uniq { |srv| srv[:uri].to_s }.count).to eql(2)
    expect(failed[:reconnect_attempts]).to eql(1)
  end

  it "keeps one configured candidate for an endpoint that is given twice" do
    nats = NATS::IO::Client.new
    nats.instance_variable_set(:@initial_options,
      {servers: ["nats://other", "nats://other:4222", "nats://other:5222"], dont_randomize_servers: true})

    nats.send(:parse_and_validate_options)

    # The portless entry is dialed on the default port of its scheme, as a
    # server given without a port is when connecting.
    expect(pool_urls(nats)).to eql(["nats://other:4222", "nats://other:5222"])
  end

  context "with servers a client reconnects to" do
    let(:servers) { [] }

    after do
      servers.each(&:shutdown)
    end

    def fake_server(**opts)
      FakeNatsServer.new(**opts).tap { |s| servers << s }
    end

    # A port that nothing listens on: a candidate that a dial fails on.
    def dead_port
      @dead_port ||= begin
        server = TCPServer.new("127.0.0.1", 0)
        port = server.addr[1]
        server.close
        port
      end
    end

    it "reconnects to each announced endpoint once, keeping the failed one's attempts" do
      seed = fake_server
      other = fake_server
      third = fake_server

      # The seed lists the dead candidate twice, and other twice.
      seed.info = {connect_urls: [
        "127.0.0.1:#{dead_port}",
        "127.0.0.1:#{dead_port}",
        "127.0.0.1:#{other.port}",
        "127.0.0.1:#{other.port}"
      ]}

      nats = NATS::IO::Client.new
      errors = []
      nats.on_error { |e| errors << e }
      nats.connect(servers: [seed.url], dont_randomize_servers: true, reconnect_time_wait: 0.1,
        max_reconnect_attempts: 2, connect_timeout: 0.3)
      expect(pool_urls(nats)).to eql([
        "nats://127.0.0.1:#{dead_port}",
        "nats://127.0.0.1:#{other.port}",
        seed.url
      ])

      # The seed goes away and other, once the client is on it, repeats the
      # list and adds a third server.
      other.info = {connect_urls: [
        "127.0.0.1:#{dead_port}",
        "127.0.0.1:#{dead_port}",
        "127.0.0.1:#{other.port}",
        "127.0.0.1:#{other.port}",
        "127.0.0.1:#{third.port}"
      ]}

      seed.shutdown
      wait_until(description: "a connection to the other server") { nats.connected_server.to_s == other.url }
      wait_until(description: "the third server in the pool") { pool_urls(nats).include?("nats://127.0.0.1:#{third.port}") }

      urls = pool_urls(nats)
      expect(urls.count("nats://127.0.0.1:#{dead_port}")).to eql(1)
      expect(urls.count(other.url)).to eql(1)
      expect(urls.count("nats://127.0.0.1:#{third.port}")).to eql(1)

      dead = pool(nats).find { |srv| srv[:uri].port == dead_port }
      expect(dead[:reconnect_attempts]).to be >= 1

      nats.close
    end
  end
end
