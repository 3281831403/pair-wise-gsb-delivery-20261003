# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "protocol/http1/connection"
require "protocol/http/body/buffered"
require "protocol/http/body/wrapper"

require "connection_context"

# A connection that counts send completions, to verify the send state advances exactly once per response:
class SendCompletionRecordingConnection < Protocol::HTTP1::Connection
	attr_reader :send_end_stream_count
	
	def initialize(...)
		super
		
		@send_end_stream_count = 0
	end
	
	def send_end_stream!
		@send_end_stream_count += 1
		
		super
	end
end

# A body wrapper whose close callback reads the current connection state, recording the state and the error it was closed with. It can be configured to raise an error, simulating a failing completion callback (e.g. `rack.response_finished`):
class StateCheckingBody < Protocol::HTTP::Body::Wrapper
	attr_reader :state_at_close, :error_at_close, :close_count
	
	def initialize(body, connection, close_error = nil)
		super(body)
		
		@connection = connection
		@close_error = close_error
		
		@close_count = 0
	end
	
	def close(error = nil)
		@close_count += 1
		@error_at_close = error
		@state_at_close = @connection.state
		
		super
		
		if @close_error
			raise @close_error
		end
	end
end

describe Protocol::HTTP1::Connection do
	include_context ConnectionContext
	
	let(:server) {SendCompletionRecordingConnection.new(sockets.last)}
	
	before do
		server.open!
		client.open!
	end
	
	with "#write_chunked_body" do
		it "delivers the complete response before a failing close callback and advances the send state once" do
			body = StateCheckingBody.new(
				Protocol::HTTP::Body::Buffered.new(["abc"]),
				server,
				IOError.new("completion callback failed"),
			)
			
			expect do
				server.write_chunked_body(body, false, {"etag" => "abcd"})
			end.to raise_exception(IOError, message: be =~ /completion callback failed/)
			
			# The send state advanced exactly once, before the close callback ran:
			expect(server.send_end_stream_count).to be == 1
			expect(body.state_at_close).to be == :half_closed_local
			expect(body.error_at_close).to be_nil
			
			# The connection is still persistent and can continue:
			expect(server).to be(:persistent)
			
			# The complete message, including the terminal chunk and trailer, was received by the client:
			headers = client.read_headers
			expect(headers).to be == [["transfer-encoding", "chunked"]]
			
			response_body = client.read_body(headers, false)
			expect(response_body.join).to be == "abc"
			expect(headers).to have_keys("etag" => be == "abcd")
			
			# The connection transitions back to idle, ready for the next response:
			server.receive_end_stream!
			expect(server).to be(:idle?)
		end
		
		it "reports the wire error when both the final write and the close callback fail" do
			body = StateCheckingBody.new(
				Protocol::HTTP::Body::Buffered.new(["abc"]),
				server,
				RuntimeError.new("cleanup failed"),
			)
			
			# The underlying stream fails while flushing the final bytes:
			expect(server.stream).to receive(:flush).and_raise(IOError.new("simulated flush failure"))
			
			expect do
				server.write_chunked_body(body, false)
			end.to raise_exception(IOError).and(
				have_attributes(
					message: be == "simulated flush failure",
					cause: be_a(RuntimeError) & have_attributes(message: be == "cleanup failed"),
				)
			)
			
			# The body was closed with the primary (wire) error:
			expect(body.error_at_close).to be_a(IOError)
			expect(body.error_at_close.message).to be == "simulated flush failure"
			
			# The send state did not advance, so the connection cannot continue as if the send succeeded:
			expect(server.send_end_stream_count).to be == 0
			expect(body.state_at_close).to be == :open
			expect(server).not.to be(:persistent)
			
			# The connection cannot be reused for the next response:
			server.close!
			expect(server).to be(:closed?)
		end
	end
	
	with "#write_fixed_length_body" do
		it "delivers the complete response before a failing close callback and advances the send state once" do
			body = StateCheckingBody.new(
				Protocol::HTTP::Body::Buffered.new(["abc"]),
				server,
				IOError.new("completion callback failed"),
			)
			
			expect do
				server.write_fixed_length_body(body, 3, false)
			end.to raise_exception(IOError, message: be =~ /completion callback failed/)
			
			# The send state advanced exactly once, before the close callback ran:
			expect(server.send_end_stream_count).to be == 1
			expect(body.state_at_close).to be == :half_closed_local
			expect(body.error_at_close).to be_nil
			
			# The connection is still persistent and can continue:
			expect(server).to be(:persistent)
			
			# The complete message was received by the client:
			headers = client.read_headers
			expect(headers).to be == [["content-length", "3"]]
			
			response_body = client.read_body(headers, false)
			expect(response_body.join).to be == "abc"
		end
		
		it "reports the wire error when both the final write and the close callback fail" do
			body = StateCheckingBody.new(
				Protocol::HTTP::Body::Buffered.new(["abc"]),
				server,
				RuntimeError.new("cleanup failed"),
			)
			
			# The underlying stream fails while flushing the final bytes:
			expect(server.stream).to receive(:flush).and_raise(IOError.new("simulated flush failure"))
			
			expect do
				server.write_fixed_length_body(body, 3, false)
			end.to raise_exception(IOError).and(
				have_attributes(
					message: be == "simulated flush failure",
					cause: be_a(RuntimeError) & have_attributes(message: be == "cleanup failed"),
				)
			)
			
			# The body was closed with the primary (wire) error:
			expect(body.error_at_close).to be_a(IOError)
			expect(body.error_at_close.message).to be == "simulated flush failure"
			
			# The send state did not advance, so the connection cannot continue as if the send succeeded:
			expect(server.send_end_stream_count).to be == 0
			expect(body.state_at_close).to be == :open
			expect(server).not.to be(:persistent)
			
			# The connection cannot be reused for the next response:
			server.close!
			expect(server).to be(:closed?)
		end
	end
	
	with "repeated upper-level cleanup" do
		it "does not send a second end-of-stream notification when the body is closed again" do
			body = StateCheckingBody.new(
				Protocol::HTTP::Body::Buffered.new(["abc"]),
				server,
			)
			
			server.write_chunked_body(body, false)
			
			expect(server.send_end_stream_count).to be == 1
			expect(body.state_at_close).to be == :half_closed_local
			
			# The upper layer closes the body again (e.g. from an ensure block) after the response already completed:
			body.close
			
			# No second end-of-stream notification is sent for the already completed response:
			expect(body.close_count).to be == 2
			expect(server.send_end_stream_count).to be == 1
			expect(server).to be(:half_closed_local?)
			
			# The complete message was received by the client:
			headers = client.read_headers
			response_body = client.read_body(headers, false)
			expect(response_body.join).to be == "abc"
		end
	end
end