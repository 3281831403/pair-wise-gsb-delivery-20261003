# frozen_string_literal: true
require 'net/pop'
require 'net/protocol'
require 'stringio'
require 'socket'
require 'test/unit'

class TestPOPByteCheck < Test::Unit::TestCase
  BODY = "Subject: hello\r\n.line starts with dot\r\nmiddle\r\nlast\r\n"
  WIRED = "Subject: hello\r\n..line starts with dot\r\nmiddle\r\nlast\r\n"

  def test_reader_separates_wire_canonical_and_delivered_bytes
    socket = message_socket(WIRED + ".\r\n")
    sink = Net::POPMail::StringSink.new

    status, wire_bytes, canonical_bytes =
      Net::POPMessageReader.new(socket, sink).run

    assert_equal :complete, status
    assert_equal WIRED.bytesize, wire_bytes
    assert_equal BODY.bytesize, canonical_bytes
    assert_equal BODY.bytesize, sink.delivered_bytes
    assert_equal BODY, sink.string
    assert_operator wire_bytes, :>, canonical_bytes
  end

  def test_lf_sink_keeps_canonical_count_and_reports_local_delivery
    socket = message_socket("a\r\nb\r\n.\r\n")
    delivered = +''
    sink = Net::POPMail::MessageSink.new(line_ending: :lf) do |chunk|
      delivered << chunk
    end

    status, wire_bytes, canonical_bytes =
      Net::POPMessageReader.new(socket, sink).run

    assert_equal :complete, status
    assert_equal "a\r\nb\r\n".bytesize, wire_bytes
    assert_equal "a\r\nb\r\n".bytesize, canonical_bytes
    assert_equal "a\nb\n", delivered
    assert_equal "a\nb\n".bytesize, sink.delivered_bytes
  end

  def test_truncated_stream_is_aborted_not_verified
    socket = message_socket("a\r\nb\r\ntruncated")
    sink = Net::POPMail::StringSink.new

    status, wire_bytes, canonical_bytes =
      Net::POPMessageReader.new(socket, sink).run

    assert_equal :aborted, status
    assert_equal "a\r\nb\r\ntruncated".bytesize, wire_bytes
    assert_equal wire_bytes, canonical_bytes
    assert_equal "a\r\nb\r\ntruncated", sink.string
  end

  def test_early_break_is_unverified
    socket = message_socket("a\r\nb\r\nc\r\n.\r\n")
    seen = 0
    sink = Net::POPMail::MessageSink.new do |_chunk|
      seen += 1
      break if seen == 1
    end

    status, _wire_bytes, _canonical_bytes =
      Net::POPMessageReader.new(socket, sink).run

    assert_equal :unverified, status
    assert_equal 1, seen
    assert_equal "a\r\n".bytesize, sink.delivered_bytes
  end

  def test_empty_message_is_complete_with_zero_bytes
    socket = message_socket(".\r\n")
    sink = Net::POPMail::StringSink.new

    status, wire_bytes, canonical_bytes =
      Net::POPMessageReader.new(socket, sink).run

    assert_equal :complete, status
    assert_equal 0, wire_bytes
    assert_equal 0, canonical_bytes
    assert_equal 0, sink.delivered_bytes
    assert_equal '', sink.string
  end

  def test_byte_report_verified_only_when_complete_and_list_matches
    matching = build_report(:complete, 30, 30, 29, 30)
    assert_predicate matching, :complete?
    assert_predicate matching, :list_match?
    assert_predicate matching, :verified?
    assert_equal 0, matching.list_difference

    differing = build_report(:complete, 31, 30, 29, 99)
    assert_predicate differing, :complete?
    assert_not_predicate differing, :list_match?
    assert_not_predicate differing, :verified?
    assert_equal(-69, differing.list_difference)

    aborted = build_report(:aborted, 30, 30, 30, 30)
    assert_predicate aborted, :aborted?
    assert_predicate aborted, :list_match?
    assert_not_predicate aborted, :verified?

    unverified = build_report(:unverified, 3, 3, 3, 3)
    assert_predicate unverified, :unverified?
    assert_not_predicate unverified, :verified?
  end

  def test_byte_report_without_list_size
    report = build_report(:complete, 31, 30, 29, nil)
    assert_nil report.expected_size
    assert_nil report.list_difference
    assert_not_predicate report, :list_match?
    assert_not_predicate report, :verified?
  end

  def test_invalid_sink_line_ending_is_rejected
    assert_raise ArgumentError do
      Net::POPMail::MessageSink.new(line_ending: :bogus) {}
    end
    assert_raise ArgumentError do
      Net::POPMail::MessageSink.new(line_ending: :lf)
    end
  end

  def test_pop_checked_matches_list_size
    mail = pop_mail(WIRED + ".\r\n", list_size: BODY.bytesize)

    report = mail.pop_checked

    assert_predicate report, :complete?
    assert_predicate report, :verified?
    assert_equal BODY.bytesize, report.canonical_bytes
    assert_equal WIRED.bytesize, report.wire_bytes
    assert_equal BODY.bytesize, report.delivered_bytes
    assert_equal BODY.bytesize, report.expected_size
  end

  def test_pop_checked_reports_unreliable_list_without_error
    mail = pop_mail(WIRED + ".\r\n", list_size: BODY.bytesize + 100)

    report = mail.pop_checked

    assert_predicate report, :complete?
    assert_not_predicate report, :verified?
    assert_equal(-100, report.list_difference)
  end

  def test_pop_checked_block_form_with_lf_line_ending
    mail = pop_mail("a\r\n..b\r\n.\r\n", list_size: "a\r\n.b\r\n".bytesize)
    delivered = +''

    report = mail.pop_checked(line_ending: :lf) do |chunk|
      delivered << chunk
    end

    assert_predicate report, :verified?
    assert_equal "a\n.b\n", delivered
    assert_equal "a\n.b\n".bytesize, report.delivered_bytes
    assert_equal "a\r\n.b\r\n".bytesize, report.canonical_bytes
  end

  def test_pop_checked_aborted_stream
    mail = pop_mail("a\r\nb\r\ntrunc", list_size: 4096)

    report = mail.pop_checked

    assert_predicate report, :aborted?
    assert_not_predicate report, :verified?
    assert_equal "a\r\nb\r\ntrunc".bytesize, report.canonical_bytes
  end

  def test_pop_checked_early_consumer_is_unverified
    mail = pop_mail("a\r\nb\r\nc\r\n.\r\n", list_size: 9)
    consumed = 0
    sink = Net::POPMail::MessageSink.new do |_chunk|
      consumed += 1
      break if consumed == 1
    end

    report = mail.pop_checked(sink: sink)

    assert_predicate report, :unverified?
    assert_not_predicate report, :verified?
    assert_equal 1, consumed
  end

  def test_original_retr_path_still_streams_through_same_reader
    command = command_for(WIRED + ".\r\n")
    chunks = []

    command.retr(1) { |chunk| chunks << chunk }

    assert_equal BODY.lines, chunks
  end

  def test_small_chunk_download_over_tcp
    raw = "+OK ready\r\n+OK message\r\n" + WIRED + ".\r\n"
    with_tiny_pop_server(raw) do |host, port|
      socket = Net::InternetMessageIO.new(TCPSocket.new(host, port))
      command = Net::POP3Command.new(socket)
      mail = Net::POPMail.new(1, BODY.bytesize, nil, command)

      delivered = +''
      report = mail.pop_checked(line_ending: :lf) { |chunk| delivered << chunk }

      assert_predicate report, :complete?
      assert_predicate report, :verified?
      assert_equal BODY.gsub("\r\n", "\n"), delivered
      assert_equal BODY.bytesize, report.canonical_bytes
      assert_equal WIRED.bytesize, report.wire_bytes
      assert_equal BODY.gsub("\r\n", "\n").bytesize,
                   report.delivered_bytes
    end
  end

  def test_small_chunk_abort_over_tcp
    raw = "+OK ready\r\n+OK message\r\na\r\nb\r\ntrunc"
    with_tiny_pop_server(raw) do |host, port|
      socket = Net::InternetMessageIO.new(TCPSocket.new(host, port))
      command = Net::POP3Command.new(socket)
      mail = Net::POPMail.new(1, 999, nil, command)

      report = mail.pop_checked

      assert_predicate report, :aborted?
      assert_not_predicate report, :verified?
    end
  end

  def test_streaming_does_not_buffer_the_message
    mail = pop_mail(WIRED + ".\r\n", list_size: BODY.bytesize)
    max_seen = 0
    sink = Net::POPMail::MessageSink.new do |chunk|
      max_seen = [max_seen, chunk.bytesize].max
    end

    report = mail.pop_checked(sink: sink)

    assert_predicate report, :verified?
    longest_line = BODY.lines.map(&:bytesize).max
    assert_operator max_seen, :<=, longest_line
  end

  private

  def message_socket(raw)
    Net::InternetMessageIO.new(StringIO.new(raw.b))
  end

  def command_for(wired_body)
    data = "+OK greeting\r\n+OK message follows\r\n" + wired_body
    Net::POP3Command.new(message_socket(data))
  end

  def pop_mail(wired_body, list_size:)
    Net::POPMail.new(1, list_size, nil, command_for(wired_body))
  end

  def build_report(status, wire_bytes, canonical_bytes,
                   delivered_bytes, expected_size)
    Net::POPMail::ByteReport.new(status: status,
                                 wire_bytes: wire_bytes,
                                 canonical_bytes: canonical_bytes,
                                 delivered_bytes: delivered_bytes,
                                 expected_size: expected_size)
  end

  def with_tiny_pop_server(raw, host: '127.0.0.1')
    server = TCPServer.new(host, 0)
    port = server.addr[1]
    ready = Queue.new
    thread = Thread.start do
      client = server.accept
      raw.each_char do |byte|
        client.write(byte)
        client.flush
      end
      client.close_write
      ready << :sent
    ensure
      client&.close
      server.close
    end
    begin
      yield host, port
    ensure
      ready.pop
      thread.join
    end
  end
end
