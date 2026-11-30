# frozen_string_literal: true

require "socket"
require "monitor"
require "json"

# FakeNatsBroker is a minimal, in-process NATS server used by specs that need
# deterministic control over the wire without a real nats-server.
#
# It speaks just enough of the NATS text protocol for a NATS::IO::Client to
# connect, subscribe and publish, and lets a spec inspect every published
# command as well as push replies into a specific reply inbox.
class FakeNatsBroker
  CR_LF = "\r\n"

  # A PUB/HPUB frame parsed from the client.
  Published = Struct.new(:subject, :reply, :data, :header, keyword_init: true)

  attr_reader :port, :published, :subscriptions, :commands

  def initialize(port: 0)
    @port = port
    @monitor = Monitor.new
    @condition = @monitor.new_cond
    @published = []
    @commands = []
    # subject -> { sid => socket }
    @subscriptions = Hash.new { |h, k| h[k] = {} }
    @sockets = []
    @stopped = false
  end

  def uri
    "nats://127.0.0.1:#{@port}"
  end

  def start
    @server = TCPServer.new("127.0.0.1", @port)
    @port = @server.addr[1]
    @accept_thread = Thread.new { accept_loop }
    self
  end

  def stop
    @monitor.synchronize do
      @stopped = true
      @condition.broadcast
    end
    @server&.close
    @accept_thread&.exit
    @sockets.each do |sock|
      sock.close
    rescue IOError, SystemCallError
      nil
    end
    @sockets.clear
  end

  # Waits until at least count publish commands have been observed.
  def wait_for_publishes(count, timeout: 5)
    deadline = monotonic_now + timeout
    @monitor.synchronize do
      loop do
        return if @published.size >= count

        remaining = deadline - monotonic_now
        raise "timed out waiting for #{count} publishes" if remaining <= 0

        @condition.wait(remaining)
      end
    end
  end

  # A consumer drains publishes in order, optionally filtered by subject,
  # without re-reading entries an earlier consumer already took. This lets a
  # responder ignore stale publishes (for example one whose request timed out)
  # and only answer the requests that follow it.
  def consumer(subject: nil, offset: 0)
    Consumer.new(self, subject, offset)
  end

  def take_next(cursor, subject, deadline)
    @monitor.synchronize do
      loop do
        while cursor < @published.size
          pub = @published[cursor]
          # Always advance: a filtered consumer skips entries for other
          # subjects instead of revisiting them on the next call.
          cursor += 1
          return [pub, cursor] if subject.nil? || pub.subject == subject
        end
        remaining = deadline - monotonic_now
        raise "timed out waiting for a publish" if remaining <= 0

        @condition.wait(remaining)
      end
    end
  end

  # Number of publishes recorded so far; useful as a consumer offset so a new
  # consumer only sees publishes that happen after this point.
  def publishes_count
    @monitor.synchronize { @published.size }
  end

  # Sequential, cursor-backed view over the recorded publishes.
  class Consumer
    def initialize(broker, subject, offset)
      @broker = broker
      @subject = subject
      @cursor = offset
    end

    def next_publish(timeout: 5)
      deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + timeout
      pub, @cursor = @broker.take_next(@cursor, @subject, deadline)
      pub
    end
  end

  def last_publish
    @monitor.synchronize { @published.last }
  end

  # Pushes a MSG/HMSG frame into every subscription currently matching subject.
  def deliver(subject, data, reply: "", header: nil)
    targets = @monitor.synchronize do
      @subscriptions.flat_map do |filter, map|
        map.map { |sid, sock| [sid, sock] } if subject_matches?(filter, subject)
      end.compact
    end
    targets.each do |sid, sock|
      sock.write(build_frame(subject, sid, data, reply, header))
    rescue IOError, SystemCallError
      nil
    end
  end

  private

  def accept_loop
    loop do
      sock = @server.accept
      @monitor.synchronize { @sockets << sock }
      Thread.new(sock) { |s| serve(s) }
    rescue IOError, SystemCallError
      break if @monitor.synchronize { @stopped }
    end
  end

  def serve(sock)
    # Server greeting; the connect-time PING is answered below.
    sock.write("INFO #{info_json}#{CR_LF}")
    buffer = +""
    loop do
      chunk = sock.readpartial(65_536)
      buffer << chunk
      buffer = handle_buffer(sock, buffer)
    rescue IOError, SystemCallError
      # EOFError is an IOError; either covers a clean client disconnect.
      break
    end
  end

  def handle_buffer(sock, buffer)
    loop do
      line, rest = read_line(buffer)
      return rest unless line

      buffer = rest
      case line
      when /\ACONNECT\s+/
        record_command(line)
      when /\APING/
        record_command("PING")
        sock.write("PONG#{CR_LF}")
      when /\APONG/
        record_command("PONG")
      when /\ASUB\s+(\S+)(?:\s+(\S+))?\s+(\d+)/
        subject = $1
        sid = $3.to_i
        @monitor.synchronize do
          @subscriptions[subject][sid] = sock
          @commands << line
        end
      when /\AUNSUB\s+(\d+)/
        sid = $1
        @monitor.synchronize do
          @subscriptions.each_value { |map| map.delete(sid) }
          @commands << line
        end
      when /\AHPUB\s+(\S+)(?:\s+(\S+))?\s+(\d+)\s+(\d+)/
        subject, reply, hdr_len, total = $1, ($2 || ""), $3.to_i, $4.to_i
        payload, buffer = read_payload(buffer, total)
        return buffer unless payload

        hdr = payload.byteslice(0, hdr_len)
        data = payload.byteslice(hdr_len, total - hdr_len)
        record_publish(subject, reply, data, parse_headers(hdr))
      when /\APUB\s+(\S+)(?:\s+(\S+))?\s+(\d+)/
        subject, reply, size = $1, ($2 || ""), $3.to_i
        payload, buffer = read_payload(buffer, size)
        return buffer unless payload

        record_publish(subject, reply, payload, nil)
      else
        record_command(line)
      end
    end
  end

  def record_publish(subject, reply, data, header)
    @monitor.synchronize do
      @published << Published.new(
        subject: subject,
        reply: reply.empty? ? nil : reply,
        data: data,
        header: header
      )
      @condition.broadcast
    end
  end

  def record_command(line)
    @monitor.synchronize { @commands << line }
  end

  def build_frame(subject, sid, data, reply, header)
    if header
      hdr = "NATS/1.0#{CR_LF}"
      header.each { |k, v| hdr << "#{k}: #{v}#{CR_LF}" }
      hdr << CR_LF
      total = hdr.bytesize + data.bytesize
      "HMSG #{subject} #{sid} #{reply} #{hdr.bytesize} #{total}#{CR_LF}#{hdr}#{data}#{CR_LF}"
    else
      "MSG #{subject} #{sid} #{reply} #{data.bytesize}#{CR_LF}#{data}#{CR_LF}"
    end
  end

  def read_line(buffer)
    idx = buffer.index(CR_LF)
    return [nil, buffer] unless idx

    [buffer.byteslice(0, idx), buffer.byteslice(idx + 2, buffer.bytesize)]
  end

  def read_payload(buffer, size)
    return [nil, buffer] if buffer.bytesize < size + 2

    payload = buffer.byteslice(0, size)
    [payload, buffer.byteslice(size + 2, buffer.bytesize)]
  end

  def parse_headers(raw)
    return nil if raw.nil? || raw.empty?

    headers = {}
    raw.split(CR_LF).each_with_index do |line, i|
      next if i.zero? && line.start_with?("NATS/1.0")
      next if line.empty?

      key, value = line.split(":", 2)
      headers[key] = value.to_s.strip
    end
    headers
  end

  def subject_matches?(filter, subject)
    f = filter.split(".")
    s = subject.split(".")
    i = 0
    loop do
      return true if f[i] == ">"
      return i == s.size if i >= f.size || i >= s.size

      return false if f[i] != "*" && f[i] != s[i]

      i += 1
    end
  end

  def info_json
    {
      server_id: "fake",
      version: "0.0.0",
      go: "ruby",
      host: "127.0.0.1",
      port: @port,
      headers: true,
      max_payload: 1_048_576,
      proto: 1
    }.to_json
  end

  def monotonic_now
    Process.clock_gettime(Process::CLOCK_MONOTONIC)
  end
end
