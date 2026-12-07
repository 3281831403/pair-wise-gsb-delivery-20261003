# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2024-2025, by Samuel Williams.

require "protocol/http2/priority_update_frame"

require "protocol/http2/a_frame"
require "protocol/http2/connection_context"

describe Protocol::HTTP2::PriorityUpdateFrame do
	let(:frame) {subject.new}
	
	it_behaves_like Protocol::HTTP2::AFrame do
		before do
			frame.pack 1, "u=1, i"
		end
		
		it "applies to the connection" do
			expect(frame).to be(:connection?)
		end
	end
	
	with "client/server connection" do
		include_context Protocol::HTTP2::ConnectionContext
		
		def before
			client.open!
			server.open!
			
			super
		end
		
		let(:request_headers) {[[":method", "GET"], [":path", "/"], [":authority", "localhost"]]}
		
		it "fails with protocol error if stream id is not zero" do
			# This isn't a valid for the frame stream_id:
			frame.stream_id = 1
			
			# This is a valid stream payload:
			frame.pack stream.id, "u=1, i"
			
			expect do
				frame.apply(server)
			end.to raise_exception(Protocol::HTTP2::ProtocolError)
		end
		
		let(:stream) {client.create_stream}
		
		it "updates the priority of a stream" do
			stream.send_headers [["content-type", "text/plain"]]
			server.read_frame
			
			expect(server).to receive(:receive_priority_update)
			expect(stream.priority).to be_nil
			
			frame.pack stream.id, "u=1, i"
			client.write_frame(frame)
			
			inform server.read_frame
			
			server_stream = server.streams[stream.id]
			expect(server_stream).not.to be_nil
			
			expect(server_stream.priority).to be == ["u=1", "i"]
		end
		
		it "reports :applied when the stream is active" do
			stream.send_headers(request_headers)
			server.read_frame
			
			frame.pack stream.id, "u=1, i"
			
			expect(server.receive_priority_update(frame)).to be == :applied
			expect(server.streams[stream.id].priority).to be == ["u=1", "i"]
		end
		
		it "reports :deferred when the stream is idle and adopts the last update when the stream is created" do
			frame.pack 3, "u=1, i"
			expect(server.receive_priority_update(frame)).to be == :deferred
			
			# A second update for the same stream replaces the first one:
			frame.pack 3, "u=7"
			expect(server.receive_priority_update(frame)).to be == :deferred
			
			expect(server.pending_priority_updates.keys).to be == [3]
			
			# The client opens stream 3:
			client.create_stream
			stream = client.create_stream
			expect(stream.id).to be == 3
			
			stream.send_headers(request_headers)
			server.read_frame
			
			# The last update received before the stream was created is adopted as its initial priority:
			expect(server.streams[3].priority).to be == ["u=7"]
			expect(server.pending_priority_updates).to be(:empty?)
		end
		
		it "reports :ignored when the stream is already closed and does not retain the update" do
			stream.send_headers(request_headers)
			server.read_frame
			
			stream.send_reset_stream(Protocol::HTTP2::CANCEL)
			server.read_frame
			
			expect(server.streams[stream.id]).to be_nil
			
			frame.pack stream.id, "u=1, i"
			
			# Updates for a closed stream are discarded, so they cannot accumulate indefinitely:
			3.times do
				expect(server.receive_priority_update(frame)).to be == :ignored
			end
			
			expect(server.pending_priority_updates).to be(:empty?)
		end
		
		it "reports :ignored when the connection is closed" do
			server.close!
			
			frame.pack 3, "u=1, i"
			
			expect(server.receive_priority_update(frame)).to be == :ignored
			expect(server.pending_priority_updates).to be(:empty?)
		end
		
		it "reclaims the retained update when the stream can no longer be created" do
			frame.pack 1, "u=1, i"
			expect(server.receive_priority_update(frame)).to be == :deferred
			
			# The client opens stream 3 directly, moving past stream 1 which can now never be created:
			client.create_stream
			stream = client.create_stream
			stream.send_headers(request_headers)
			server.read_frame
			
			expect(server.pending_priority_updates).to be(:empty?)
		end
		
		it "reclaims retained updates when the connection is closed" do
			frame.pack 3, "u=1, i"
			expect(server.receive_priority_update(frame)).to be == :deferred
			
			server.close!
			
			expect(server.pending_priority_updates).to be(:empty?)
		end
		
		it "evicts the oldest retained update when the limit is exceeded" do
			server.pending_priority_updates_limit = 2
			
			frame.pack 1, "u=1"
			expect(server.receive_priority_update(frame)).to be == :deferred
			
			frame.pack 3, "u=3"
			expect(server.receive_priority_update(frame)).to be == :deferred
			
			frame.pack 5, "u=5"
			expect(server.receive_priority_update(frame)).to be == :deferred
			
			expect(server.pending_priority_updates.keys).to be == [3, 5]
		end
		
		it "fails with protocol error if the prioritized stream id is zero" do
			frame.pack 0, "u=1, i"
			
			expect do
				server.receive_priority_update(frame)
			end.to raise_exception(Protocol::HTTP2::ProtocolError, message: be =~ /Cannot update priority of stream 0/)
		end
	end
	
	with "two connections" do
		let(:sockets) {Socket.pair(Socket::PF_UNIX, Socket::SOCK_STREAM)}
		let(:client) {Protocol::HTTP2::Client.new(Protocol::HTTP2::Framer.new(sockets.first))}
		let(:server) {Protocol::HTTP2::Server.new(Protocol::HTTP2::Framer.new(sockets.last))}
		
		let(:other_sockets) {Socket.pair(Socket::PF_UNIX, Socket::SOCK_STREAM)}
		let(:other_client) {Protocol::HTTP2::Client.new(Protocol::HTTP2::Framer.new(other_sockets.first))}
		let(:other_server) {Protocol::HTTP2::Server.new(Protocol::HTTP2::Framer.new(other_sockets.last))}
		
		let(:request_headers) {[[":method", "GET"], [":path", "/"], [":authority", "localhost"]]}
		
		def before
			client.open!
			server.open!
			
			other_client.open!
			other_server.open!
			
			super
		end
		
		it "does not carry retained priority updates over to a new connection" do
			# The first connection receives two priority updates for stream 3 before it is opened:
			frame.pack 3, "u=1, i"
			expect(server.receive_priority_update(frame)).to be == :deferred
			
			frame.pack 3, "u=7"
			expect(server.receive_priority_update(frame)).to be == :deferred
			
			# Both connections open stream 3:
			client.create_stream
			stream = client.create_stream
			stream.send_headers(request_headers)
			server.read_frame
			
			other_client.create_stream
			other_stream = other_client.create_stream
			other_stream.send_headers(request_headers)
			other_server.read_frame
			
			# The first connection's stream is established with the last confirmed update:
			expect(server.streams[3].priority).to be == ["u=7"]
			
			# The second connection's stream uses the default priority, even though it has the same stream id:
			expect(other_server.streams[3].priority).to be_nil
			expect(other_server.pending_priority_updates).to be(:empty?)
		end
	end
end
