# frozen_string_literal: true

# Copyright 2026 The NATS Authors
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

require "nats-pure"

# A client standing in for the socket layer: it runs the real
# NATS::IO::Client#publish and #publish_msg framing, but records the
# protocol commands instead of writing them to a server, so the reply
# addressing can be asserted on the wire without a nats-server.
class ProtocolCaptureClient < NATS::IO::Client
  attr_reader :commands

  def initialize
    super
    @commands = []
    @fail_header_publishes = 0
    # The real publish path kicks the flush queue; give it the same sized
    # queue a connected client has, without starting its flusher thread.
    @flush_queue = SizedQueue.new(NATS::IO::MAX_FLUSH_KICK_SIZE)
  end

  def fail_next_header_publish!(times = 1)
    @fail_header_publishes = times
  end

  def send_command(command)
    if command.start_with?("HPUB") && @fail_header_publishes.positive?
      @fail_header_publishes -= 1
      raise NATS::IO::ConnectionClosedError, "simulated send failure"
    end
    @commands << command
  end
end

describe "NATS::Msg reply addressing" do
  let(:nc) { ProtocolCaptureClient.new }
  let(:mailbox) { "_INBOX.ops.mailbox" }

  # A request received from ops: it carries an X-Trace header and the
  # reply inbox the response has to go back to.
  let(:request) do
    NATS::Msg.new(
      subject: "ops",
      reply: mailbox,
      data: "ping",
      header: {"X-Trace" => "trace-1"},
      nc: nc
    )
  end

  def wire_header_size(header, data)
    block = NATS::IO::Client::NATS_HDR_LINE.dup
    header.each { |k, v| block << "#{k}: #{v}#{NATS::IO::Client::CR_LF}" }
    block << NATS::IO::Client::CR_LF
    [block.bytesize, block.bytesize + data.bytesize]
  end

  it "sends headed and headerless #respond to the request reply inbox" do
    # a: header publish path, because the request carries headers.
    request.respond("a")
    # b: plain publish path, on a headerless copy of the same request.
    headerless = request.dup
    headerless.header = nil
    headerless.respond("b")

    expect(nc.commands.size).to eql(2)

    hpub, pub = nc.commands
    hdr_len, total_len = wire_header_size(request.header, "a")

    expect(hpub).to start_with("HPUB #{mailbox}  ")
    expect(hpub.split("\r\n", 2).first).to eql(
      "HPUB #{mailbox}  #{hdr_len} #{total_len}"
    )
    expect(hpub).to include("X-Trace: trace-1")
    expect(hpub).to end_with("a\r\n")

    expect(pub).to eql("PUB #{mailbox}  1\r\nb\r\n")

    # The request is left intact for another consumer or a later resend.
    expect(request).to have_attributes(
      subject: "ops",
      reply: mailbox,
      data: "ping",
      header: {"X-Trace" => "trace-1"}
    )
  end

  it "keeps the reply-to given on a #respond_msg message, but addresses it to the request inbox" do
    # c: a response Msg with its own subject, reply-to and headers.
    response = NATS::Msg.new(
      subject: "some.other.subject",
      reply: "_INBOX.caller.next-hop",
      data: "c",
      header: {"X-Trace" => "trace-1", "X-Response" => "c"}
    )
    request.respond_msg(response)

    expect(nc.commands.size).to eql(1)
    command = nc.commands.first

    expect(command).to start_with("HPUB #{mailbox} _INBOX.caller.next-hop ")
    expect(command).to include("X-Trace: trace-1")
    expect(command).to include("X-Response: c")
    expect(command).to end_with("c\r\n")

    # The template message is not mutated: its own subject, reply and header
    # stay available to other consumers and to another send.
    expect(response).to have_attributes(
      subject: "some.other.subject",
      reply: "_INBOX.caller.next-hop",
      data: "c",
      header: {"X-Trace" => "trace-1", "X-Response" => "c"}
    )
  end

  it "sends a headerless respond_msg with an empty reply-to when the template gives none" do
    response = NATS::Msg.new(subject: "some.other.subject", data: "d")
    request.respond_msg(response)

    expect(nc.commands.size).to eql(1)
    expect(nc.commands.first).to eql("PUB #{mailbox}  1\r\nd\r\n")
    expect(response.subject).to eql("some.other.subject")
  end

  it "retries a failed headed response over the plain path to the same request inbox" do
    nc.fail_next_header_publish!

    # The first, headed send raises from the local protocol layer before
    # anything is captured.
    expect do
      request.respond("a")
    end.to raise_error(NATS::IO::ConnectionClosedError)
    expect(nc.commands).to be_empty

    # The same response object, handed to the plain send path, still reaches
    # the reply inbox of the original request.
    retry_msg = NATS::Msg.new(data: "a")
    expect do
      request.respond_msg(retry_msg)
    end.to_not raise_error

    expect(nc.commands.size).to eql(1)
    expect(nc.commands.first).to eql("PUB #{mailbox}  1\r\na\r\n")

    # The template keeps its own subject, reply and header for other
    # consumers, and the request still points at its original inbox.
    expect(retry_msg).to have_attributes(subject: nil, reply: nil, data: "a", header: nil)
    expect(request).to have_attributes(
      subject: "ops",
      reply: mailbox,
      data: "ping",
      header: {"X-Trace" => "trace-1"}
    )
  end

  it "raises TypeError from respond_msg for a non-Msg argument" do
    expect do
      request.respond_msg("not a message")
    end.to raise_error(TypeError, /expected NATS::Msg/)
    expect(nc.commands).to be_empty
  end

  it "keeps the old no-reply-inbox behavior" do
    fire_and_forget = NATS::Msg.new(
      subject: "ops",
      reply: nil,
      data: "ping",
      nc: nc
    )

    expect do
      fire_and_forget.respond("x")
    end.to raise_error(NATS::IO::BadSubject)

    expect do
      fire_and_forget.respond_msg(NATS::Msg.new(data: "x"))
    end.to raise_error(NATS::IO::BadSubject)

    expect(nc.commands).to be_empty
  end

  it "does nothing without a client" do
    orphan = NATS::Msg.new(subject: "ops", reply: mailbox, data: "ping")
    expect(orphan.respond("a")).to be_nil
    expect(orphan.respond_msg(NATS::Msg.new(data: "a"))).to be_nil
    expect(nc.commands).to be_empty
  end

  it "lets a service error response use the same delegation to the request inbox" do
    service_request = NATS::Service::Request.from_msg(Object.new, request)

    service_request.respond_with_error(StandardError.new("boom"))

    expect(nc.commands.size).to eql(1)
    command = nc.commands.first
    expect(command).to start_with("HPUB #{mailbox}  ")
    expect(command).to include("Nats-Service-Error: boom")
    expect(command).to include("Nats-Service-Error-Code: 500")
  end
end
