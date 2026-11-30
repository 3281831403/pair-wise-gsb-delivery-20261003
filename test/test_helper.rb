require "bundler/setup"

require_relative "support/warnings"

require "fileutils"
require "socket"
require "tmpdir"

ENV["MT_NO_EXPECTATIONS"] = "1"

require "minitest"
require "minitest/spec"
require "minitest/pride"

# Mocha still references the old constant
MiniTest = Minitest unless defined?(MiniTest)
require "mocha/minitest"

# Helpers for tests that replay a complete local download and make the final
# move to the destination fail in a predictable way, as if the destination
# were held by another process.
module DownloadDestinationHelper
  # FileUtils.mv is prepended (instead of redefined per test) so that failures
  # can be injected without redefinition warnings. The state is thread-local,
  # so concurrent tests don't see each other's failures.
  module MoveProbe
    #: (String source, String destination, *untyped, **untyped) -> untyped
    def mv(source, destination, *args, **options)
      state = Thread.current[:down_move_state]

      if state
        state[:moves] << [source, destination]

        error = state[:failures][destination]
        raise error, destination if error
      end

      super
    end
  end

  FileUtils.singleton_class.prepend(MoveProbe)

  # Runs the block with the given destinations failing to be moved, recording
  # every attempted move in state[:moves].
  def with_move_state(failures: {})
    previous = Thread.current[:down_move_state]
    Thread.current[:down_move_state] = { failures: failures, moves: [] }

    yield Thread.current[:down_move_state]
  ensure
    Thread.current[:down_move_state] = previous
  end

  # Makes FileUtils.mv fail with the given system error (before moving
  # anything) when the destination matches one of the given paths. Any other
  # move is performed normally.
  def with_failing_move(*destinations, error: Errno::EACCES)
    failures = destinations.to_h { |destination| [destination, error] }

    with_move_state(failures: failures) do |state|
      yield state
    end
  end

  # Serves the given body from a local TCP server for each accepted
  # connection, and yields the URL and a callable returning how many requests
  # were received, so tests can verify nothing was downloaded again.
  def with_replay_server(body)
    server   = TCPServer.new("127.0.0.1", 0)
    requests = 0

    thread = Thread.new do
      loop do
        socket = server.accept
        requests += 1
        nil until [nil, "\r\n"].include?(socket.gets)
        socket.write("HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n" \
                     "Content-Length: #{body.bytesize}\r\nConnection: close\r\n\r\n#{body}")
        socket.close
      end
    rescue IOError, SystemCallError
      # server closed at the end of the test
    end

    yield "http://127.0.0.1:#{server.addr[1]}/", -> { requests }
  ensure
    thread&.kill
    thread&.join(2)
    server&.close
  end
end

Minitest::Spec.include(DownloadDestinationHelper)

require "http"
require "rack"

# On JRuby, http.rb parses responses with llhttp-ffi, whose callbacks can get
# garbage collected while the parser still calls them, which intermittently
# fails requests with "couldn't read response headers". Keep the callbacks
# referenced until it's fixed upstream (https://github.com/bryanp/llhttp/issues/42).
if RUBY_ENGINE == "jruby"
  require "llhttp"

  LLHttp::Callbacks.prepend(Module.new do
    def []=(name, value)
      if value.is_a?(Proc)
        signature = LLHttp::Parser::CALLBACKS.include?(name) ? [:int, []] : [:void, [:pointer, :size_t]]
        value = FFI::Function.new(*signature, &value)
        (@functions ||= []) << value
      end

      super
    end
  end)
end
require_relative "support/httpbin"

# Pick a random available port
sock = TCPServer.new("localhost", 0)
port = sock.addr[1]
sock.close

$httpbin = "http://localhost:#{port}"

# Start the httpbin Rack app on Puma in a background thread
puma = Puma::Server.new(Httpbin.new)
puma.add_tcp_listener("localhost", port)
puma.run

# Wait for the server to accept connections
30.times do
  begin
    HTTP.timeout(connect: 0.5, write: 0.5, read: 0.5).get($httpbin)
    break
  rescue HTTP::ConnectionError, HTTP::TimeoutError
    sleep 0.1
  end
end

Minitest.autorun
