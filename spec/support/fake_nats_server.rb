# frozen_string_literal: true

require "json"
require "socket"

# A NATS server for specs that need a cluster topology without the
# nats-server binary: it listens on a free port of 127.0.0.1, sends an INFO,
# answers PING with PONG, records the CONNECT of every client, and can send
# further INFO lines on the established connections. It is enough of the
# protocol for a client to connect and learn servers from it.
class FakeNatsServer
  attr_reader :port, :connects

  # info: INFO fields, merged over the defaults, sent at connect and after
  # the first PONG when the version is 2.12 or later, as nats-server does.
  def initialize(info: {}, host: "127.0.0.1")
    @info = info
    @connects = []
    @established = []
    @accepted = 0
    @mutex = Mutex.new
    @cond = ConditionVariable.new
    @server = TCPServer.new(host, 0)
    @port = @server.addr[1]
    @thread = Thread.new { accept_loop }
  end

  def url
    "nats://127.0.0.1:#{@port}"
  end

  # The number of connections accepted so far.
  def accepted
    @mutex.synchronize { @accepted }
  end

  # The next CONNECT a client sent, or nil when none comes within the timeout.
  def next_connect(timeout = 5)
    @mutex.synchronize { @connects.shift } if wait_for(timeout) { @connects.any? }
  end

  # Waits up to timeout seconds until count connections were accepted.
  def wait_for_accepted(count, timeout = 5)
    wait_for(timeout) { @accepted >= count }
  end

  # The INFO fields that the server sends on the connections it accepts from
  # now on, which a client reads at connect.
  def info=(fields)
    @mutex.synchronize { @info = fields }
  end

  # Sends an INFO with the default fields and these over the established
  # connections.
  def send_info(fields = {})
    line = "INFO #{default_info.merge(fields).to_json}\r\n"
    @mutex.synchronize { @established.each { |io| io.write(line) } }
  end

  # Closes the connections accepted so far, as a server that goes away does.
  def drop_clients
    @mutex.synchronize { @established.dup.each { |io| close_quietly(io) } }
  end

  def shutdown
    @server.close
    drop_clients
    @thread.join(1)
  end

  private

  def wait_for(timeout)
    deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + timeout
    @mutex.synchronize do
      until yield
        left = deadline - Process.clock_gettime(Process::CLOCK_MONOTONIC)
        return false if left <= 0

        @cond.wait(@mutex, left)
      end
      true
    end
  end

  def accept_loop
    loop do
      sock = @server.accept
      @mutex.synchronize do
        @accepted += 1
        @cond.broadcast
      end
      Thread.new(sock) { |s| serve(s) }
    end
  rescue IOError, SystemCallError
    # The server socket was closed.
  end

  def serve(sock)
    sock.write(info_line)
    @mutex.synchronize { @established << sock }
    pings = 0
    while (line = sock.gets)
      case line
      when /\ACONNECT/
        @mutex.synchronize do
          @connects << JSON.parse($')
          @cond.broadcast
        end
      when "PING\r\n"
        pings += 1
        # The INFO that follows the first PONG on nats-server 2.12 and later.
        if pings == 1 && info_after_first_pong?
          sock.write("PONG\r\n#{info_line}")
        else
          sock.write("PONG\r\n")
        end
      end
    end
  rescue IOError, SystemCallError
    # The client went away.
  ensure
    @mutex.synchronize { @established.delete(sock) }
    close_quietly(sock)
  end

  def default_info
    {server_id: "FAKE", version: "2.11.0", proto: 1, headers: true, max_payload: 1_048_576}
  end

  def current_info
    @mutex.synchronize { default_info.merge(@info) }
  end

  def info_line
    "INFO #{current_info.to_json}\r\n"
  end

  def info_after_first_pong?
    Gem::Version.new(current_info[:version].to_s).release >= Gem::Version.new("2.12.0")
  rescue ArgumentError
    false
  end

  def close_quietly(io)
    io.close
  rescue IOError, SystemCallError
    # Already closed.
  end
end
