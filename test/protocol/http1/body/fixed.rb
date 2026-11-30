# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2026, by Samuel Williams.

require "protocol/http1/body/fixed"
require "protocol/http1/connection"

require "socket"

describe Protocol::HTTP1::Body::Fixed do
	let(:content) {"Hello World"}
	let(:buffer) {StringIO.new(content)}
	let(:connection) {Protocol::HTTP1::Connection.new(buffer, state: :open)}
	let(:body) {subject.new(connection, content.bytesize)}
	
	with "#inspect" do
		it "can be inspected" do
			expect(body.inspect).to be =~ /11 bytes, 11 remaining, reading/
		end
	end
	
	with "#as_json" do
		it "returns JSON representation" do
			expect(body.as_json).to have_keys(
				class: be == "Protocol::HTTP1::Body::Fixed",
				length: be == 11,
				stream: be == false,
				ready: be == false,
				empty: be == false,
				remaining: be == 11,
				state: be == "open"
			)
		end
		
		it "shows finished state when empty" do
			body.read # Read all data
			expect(body.as_json).to have_keys(
				remaining: be == 0,
				empty: be == true,
				state: be == "closed"
			)
		end
	end
	
	with "#empty?" do
		it "returns whether EOF was reached" do
			expect(body.empty?).to be == false
		end
	end
	
	with "#stop" do
		it "closes the stream" do
			body.close(EOFError)
			expect(buffer).to be(:closed?)
			
			expect(connection).to be(:half_closed_remote?)
		end
		
		it "doesn't close the stream when EOF was reached" do
			body.read
			body.close(EOFError)
			expect(buffer).not.to be(:closed?)
			
			expect(connection).to be(:half_closed_remote?)
		end
		
		it "causes #read to raise EOFError" do
			body.close
			
			expect do
				body.read
			end.to raise_exception(EOFError)
		end
	end
	
	with "#read" do
		it "retrieves chunks of content" do
			expect(body.read).to be == "Hello World"
			expect(body.read).to be == nil
			
			expect(connection).to be(:half_closed_remote?)
		end
		
		it "updates number of bytes retrieved" do
			body.read
			expect(body).to be(:empty?)
		end
		
		it "bounds the amount of data returned" do
			content = "x" * (subject::BLOCK_SIZE + 1)
			body = subject.new(Protocol::HTTP1::Connection.new(StringIO.new(content), state: :open), content.bytesize)
			
			expect(body.read.bytesize).to be == subject::BLOCK_SIZE
			expect(body.read.bytesize).to be == 1
			expect(body.read).to be_nil
		end
		
		with "length smaller than stream size" do
			let(:body) {subject.new(connection, 5)}
			
			it "retrieves content up to provided length" do
				expect(body.read).to be == "Hello"
				expect(body.read).to be == nil
				
				expect(connection).to be(:half_closed_remote?)
			end
			
			it "updates number of bytes retrieved" do
				expect(body).to have_attributes(remaining: be == body.length)
				
				body.read
				
				expect(body).to have_attributes(remaining: be == 0)
				expect(body).to be(:empty?)
				
				expect(connection).to be(:half_closed_remote?)
			end
		end
		
		with "length larger than stream size" do
			let(:body) {subject.new(connection, 20)}
			
			it "retrieves content up to provided length" do
				body.read
				
				expect do
					body.read
				end.to raise_exception(EOFError)
			end
		end
	end
	
	with "#join" do
		it "returns all content" do
			expect(body.join).to be == "Hello World"
		end
		
		it "updates number of bytes retrieved" do
			chunk = body.read
			
			expect(body).to be(:empty?)
			
			expect(body).to have_attributes(
				length: be == chunk.bytesize,
				remaining: be == 0
			)
			
			expect(connection).to be(:half_closed_remote?)
		end
	end
	
	with "#discard" do
		it "causes #read to return nil" do
			body.discard

			expect(body.read).to be == nil

			expect(connection).to be(:half_closed_remote?)
		end
	end

	with "#drain" do
		it "drains all remaining data without a budget" do
			expect(body.drain).to be == true

			expect(body).to be(:empty?)
			expect(buffer).not.to be(:closed?)

			expect(connection).to be(:half_closed_remote?)
			expect(connection).to be(:persistent)
		end

		it "drains immediately readable data within the time budget" do
			expect(body.drain(timeout: 0)).to be == true

			expect(connection).to be(:half_closed_remote?)
		end

		it "closes the read side of the connection when the budget is exhausted" do
			expect(body.drain(5)).to be == false

			expect(body).to have_attributes(remaining: be == 6)
			expect(buffer).to be(:closed?)

			expect(connection).to be(:half_closed_remote?)
			expect(connection).not.to be(:persistent)
		end

		it "reports reusable when the body is already fully read" do
			body.read

			expect(body.drain).to be == true
			expect(body.drain(0)).to be == true
		end

		it "emits the close notification only once when closed repeatedly" do
			expect(connection).to receive(:closed).once

			body.close
			body.close
			connection.close
		end

		with "half-closed read side" do
			it "cannot drain and keeps the existing close direction" do
				connection.close_read

				expect do
					body.drain
				end.to raise_exception(IOError)

				expect(connection).to be(:half_closed_remote?)
				expect(connection).not.to be(:persistent)
			end
		end

		with "half-closed local connection" do
			let(:connection) {Protocol::HTTP1::Connection.new(buffer, state: :half_closed_local)}

			it "emits the close notification only once when drained" do
				expect(connection).to receive(:closed).once

				expect(body.drain(1)).to be == false

				body.close
				connection.close
			end
		end

		with "pipelined responses" do
			let(:sockets) {Socket.pair(Socket::PF_UNIX, Socket::SOCK_STREAM)}
			let(:peer) {sockets.last}
			let(:connection) {Protocol::HTTP1::Connection.new(sockets.first, state: :half_closed_local)}
			let(:body) do
				peer.write("HTTP/1.1 200 OK\r\ncontent-length: 4\r\n\r\nHe")
				connection.read_response("GET").last
			end

			it "only discards the remaining bytes of the current response" do
				expect(body.read).to be == "He"

				# The peer sends the remaining 2 bytes of the current response and the next complete response in a single buffer:
				peer.write("llHTTP/1.1 200 OK\r\ncontent-length: 0\r\n\r\n")

				expect(body.drain(3)).to be == true
				expect(connection).to be(:persistent)

				# The connection can be reused to send the next request and read the next response:
				connection.write_request("localhost", "GET", "/next", "HTTP/1.1", {})
				connection.write_body("HTTP/1.1", nil)

				version, status, reason, headers, next_body = connection.read_response("GET")
				expect(status).to be == 200
				expect(next_body).to be_nil

				expect(connection).to be(:idle?)
			end

			it "does not report reuse when the budget is too small" do
				expect(body.read).to be == "He"

				peer.write("llHTTP/1.1 200 OK\r\ncontent-length: 0\r\n\r\n")

				expect(body.drain(1)).to be == false

				expect(connection).not.to be(:persistent)
				expect(connection).to be(:closed?)
			end

			it "raises an error with progress when the time budget expires" do
				expect(body.read).to be == "He"

				# The peer delivers the last two bytes separately, so the time budget expires after the first byte is read:
				peer.write("l")

				expect do
					body.drain(timeout: 0)
				end.to raise_exception(Protocol::HTTP1::DrainError).and(
					have_attributes(
						length: be == 4,
						remaining: be == 1,
						drained: be == 3,
						message: be =~ /1 remaining/
					)
				)

				expect(connection).not.to be(:persistent)
				expect(connection).to be(:closed?)
			end
		end
	end
end
