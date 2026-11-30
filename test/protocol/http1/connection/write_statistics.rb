# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "protocol/http1/connection"
require "protocol/http/body/buffered"
require "protocol/http/body/readable"

require "connection_context"

# A stream wrapper that records exactly the bytes the connection hands to the transport, and which can be configured to accept only a limited number of bytes per write (a short write) and/or to fail at a chosen point.
class RecordingStream
	# Raised when the stream is configured to fail.
	class Failure < IOError
	end
	
	# One recorded call to `write`. `data` is the bytes the transport accepted, `requested` is how many bytes the connection asked it to write, `accepted` is how many it actually took, and `error` is set if the call failed outright.
	Record = Struct.new(:data, :requested, :accepted, :error)
	
	# @returns [Boolean] whether any single write was short (accepted fewer bytes than requested).
	def short_write?
		@records.any?{|record| record.accepted < record.requested}
	end
	
	attr_reader :records
	
	def initialize(fail_after: nil, accept: nil, fail_flush: false, fail_with: Failure)
		@records = []
		# Total number of bytes the transport will accept before failing:
		@fail_after = fail_after
		# Maximum number of bytes accepted by a single write call:
		@accept = accept
		@fail_flush = fail_flush
		# The exception class raised on failure:
		@fail_with = fail_with
		@written = 0
	end
	
	# @attribute [String] everything that the transport accepted.
	def output
		@records.map(&:data).join
	end
	
	# @attribute [Integer] the total number of bytes the transport accepted.
	def accepted_size
		@records.sum(&:accepted)
	end
	
	def write(data)
		if @fail_after and @written >= @fail_after
			record = Record.new("", data.bytesize, 0, @fail_with.new("Stream failed!"))
			@records << record
			raise record.error
		end
		
		limit = data.bytesize
		limit = [limit, @accept].min if @accept
		limit = [limit, @fail_after - @written].min if @fail_after
		
		@written += limit
		@records << Record.new(data.byteslice(0, limit), data.bytesize, limit, nil)
		
		return limit
	end
	
	def flush
		if @fail_flush
			raise Failure, "Flush failed!"
		end
	end
	
	def close_write
	end
	
	def close
	end
end

# A stream wrapper around a real socket that records exactly the bytes the connection writes, while delegating reads/flush/etc to the underlying stream.
class CapturingStream
	attr_reader :output
	
	def initialize(stream)
		@stream = stream
		@output = +"".b
	end
	
	def write(data)
		written = @stream.write(data)
		@output << data.byteslice(0, written)
		return written
	end
	
	def method_missing(name, *arguments, &block)
		if @stream.respond_to?(name)
			@stream.public_send(name, *arguments, &block)
		else
			super
		end
	end
	
	def respond_to_missing?(name, include_private = false)
		@stream.respond_to?(name, include_private) || super
	end
end

# A body whose length is unknown, so `write_body` selects chunked encoding.
class StreamingBody < Protocol::HTTP::Body::Readable
	def initialize(chunks)
		@chunks = chunks
		@index = 0
	end
	
	# Unknown length triggers chunked encoding:
	def length
		nil
	end
	
	def empty?
		@index >= @chunks.length
	end
	
	def read
		if chunk = @chunks[@index]
			@index += 1
			return chunk
		end
	end
end

describe Protocol::HTTP1::Connection do
	include_context ConnectionContext
	
	# Split locally captured bytes into payload and framing, using the exact chunked framing produced by the connection.
	#
	# The headers (up to the first blank line) are framing, as is every chunk length line, chunk terminator, the terminal chunk and the trailer section.
	def split_chunked(data)
		data = data.b
		header_end = data.index("\r\n\r\n") + 4
		framing = header_end
		
		payload = 0
		offset = header_end
		
		while offset < data.bytesize
			line_end = data.index("\r\n", offset)
			line = data.byteslice(offset, line_end - offset)
			offset = line_end + 2
			
			length = Integer(line, 16)
			framing += line.bytesize + 2
			
			if length == 0
				# The remainder of the message is the trailer section:
				framing += data.bytesize - offset
				offset = data.bytesize
			else
				payload += length
				offset += length
				# The chunk terminator:
				framing += 2
				offset += 2
			end
		end
		
		return payload, framing
	end
	
	# Split a fixed length message into payload and framing. The headers are framing, the rest is the payload.
	def split_fixed(data)
		data = data.b
		header_end = data.index("\r\n\r\n") + 4
		return data.bytesize - header_end, header_end
	end
	
	with "chunked then fixed length on a shared connection" do
		it "reports payload and framing per message, matching locally captured bytes" do
			capturing = CapturingStream.new(sockets.last)
			server = Protocol::HTTP1::Connection.new(capturing)
			client = Protocol::HTTP1::Connection.new(sockets.first)
			
			# --- First exchange: chunked response ---
			client.write_request("localhost", "GET", "/first", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)
			
			authority, method, path, version, headers, body = server.read_request
			expect(method).to be == "GET"
			expect(body).to be_nil
			
			chunked_statistics = Protocol::HTTP1::WriteStatistics.new
			server.write_response("HTTP/1.1", 200, {}, nil, chunked_statistics)
			server.write_body("HTTP/1.1", StreamingBody.new(["中", "", "x"]), false, {"x-end" => "yes"}, false, chunked_statistics)
			
			# The connection is reusable after a fully written response:
			expect(server).to be(:idle?)
			expect(chunked_statistics).to be(:complete?)
			
			# The exact bytes captured at the receiving end of the socket:
			captured = capturing.output.dup
			chunked_capture = captured.byteslice(0, captured.bytesize)
			
			expect(chunked_capture).to be == "HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n3\r\n中\r\n1\r\nx\r\n0\r\nx-end: yes\r\n\r\n"
			
			payload, framing = split_chunked(chunked_capture)
			
			# "中" is three bytes, "x" is one byte, and the empty chunk contributes nothing:
			expect(payload).to be == 4
			expect(chunked_statistics.payload_size).to be == 4
			
			expect(framing).to be == chunked_capture.bytesize - 4
			expect(chunked_statistics.framing_size).to be == chunked_capture.bytesize - 4
			expect(chunked_statistics.total_size).to be == chunked_capture.bytesize
			
			# The empty chunk did not add any segment overhead: the wire is exactly payload + framing.
			expect(chunked_statistics.framing_size + chunked_statistics.payload_size).to be == chunked_capture.bytesize
			
			# The wire bytes are still a valid chunked response:
			client_version, status, reason, response_headers, response_body = client.read_response("GET")
			expect(status).to be == 200
			expect(response_body.join).to be == "中x".b
			expect(response_headers["x-end"]).to be == ["yes"]
			expect(client).to be(:idle?)
			
			# --- Second exchange on the same connection: fixed-length response ---
			offset = captured.bytesize
			client.write_request("localhost", "GET", "/second", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)
			
			server.read_request
			
			fixed_statistics = Protocol::HTTP1::WriteStatistics.new
			fixed_body = Protocol::HTTP::Body::Buffered.new(["yz"])
			server.write_response("HTTP/1.1", 200, {}, nil, fixed_statistics)
			server.write_fixed_length_body(fixed_body, 2, false, fixed_statistics)
			
			expect(server).to be(:idle?)
			
			fixed_capture = capturing.output.byteslice(offset, capturing.output.bytesize - offset)
			expect(fixed_capture).to be == "HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nyz"
			
			fixed_payload, fixed_framing = split_fixed(fixed_capture)
			expect(fixed_payload).to be == 2
			expect(fixed_framing).to be == fixed_capture.bytesize - 2
			
			# Each message's statistics start from zero and are independent:
			expect(fixed_statistics.payload_size).to be == 2
			expect(fixed_statistics.framing_size).to be == fixed_capture.bytesize - 2
			expect(fixed_statistics.total_size).to be == fixed_capture.bytesize
			expect(fixed_statistics).to be(:complete?)
			
			expect(chunked_statistics.payload_size).to be == 4
			expect(chunked_statistics.framing_size).to be == chunked_capture.bytesize - 4
			
			# The second response is parseable too:
			client_version, status, reason, response_headers, response_body = client.read_response("GET")
			expect(status).to be == 200
			expect(response_body.join).to be == "yz"
		end
	end
	
	with "observation disabled" do
		it "writes exactly the same bytes as when observation is enabled" do
			# Write the same chunked message twice, once observed and once not, and compare.
			plain = RecordingStream.new
			plain_connection = Protocol::HTTP1::Connection.new(plain, state: :open)
			plain_connection.write_chunked_body(Protocol::HTTP::Body::Buffered.new(["中", "", "x"]), false, {"x-end" => "yes"})
			
			observed = RecordingStream.new
			observed_connection = Protocol::HTTP1::Connection.new(observed, state: :open)
			observed_connection.write_chunked_body(
				Protocol::HTTP::Body::Buffered.new(["中", "", "x"]), false, {"x-end" => "yes"},
				Protocol::HTTP1::WriteStatistics.new
			)
			
			expect(observed.output).to be == plain.output
		end
		
		it "uses a single stream write per piece when not observing" do
			plain = RecordingStream.new
			connection = Protocol::HTTP1::Connection.new(plain, state: :open)
			connection.write_chunked_body(Protocol::HTTP::Body::Buffered.new(["x"]), false)
			
			# header, "1\r\n", "x", "\r\n", "0\r\n\r\n" — each handed to the transport as one piece:
			expect(plain.records.map(&:data)).to be == [
				"transfer-encoding: chunked\r\n\r\n",
				"1\r\n",
				"x",
				"\r\n",
				"0\r\n\r\n",
			]
		end
	end
	
	with "a short write in the middle of a chunk body" do
		# Accepts only one byte of the chunk body, then the transport fails on the retry.
		# header(30) + "3\r\n"(3) + 1 byte of "中" = 34 bytes accepted before failure.
		let(:stream) {RecordingStream.new(fail_after: 34)}
		let(:connection) {Protocol::HTTP1::Connection.new(stream, state: :open)}
		let(:statistics) {Protocol::HTTP1::WriteStatistics.new}
		
		it "reports the determined bytes, the acknowledged lower bound, and the unacknowledged remainder" do
			expect do
				connection.write_chunked_body(
					Protocol::HTTP::Body::Buffered.new(["中", "", "x"]), false, nil,
					statistics
				)
			end.to raise_exception(RecordingStream::Failure)
			
			# The length line ("3\r\n") and the whole 3-byte chunk were encoded and handed to the transport,
			# so they are fully counted as determined bytes:
			expect(statistics.framing_size).to be == "transfer-encoding: chunked\r\n\r\n3\r\n".bytesize
			expect(statistics.payload_size).to be == "中".bytesize
			expect(statistics.total_size).to be == "transfer-encoding: chunked\r\n\r\n3\r\n中".bytesize
			
			# The transport only confirmed 34 bytes (header + length line + one body byte):
			expect(statistics.acknowledged_size).to be == 34
			expect(statistics.acknowledged_size).to be == stream.accepted_size
			
			# The rest of the encoded chunk body is the unacknowledged part:
			expect(statistics.unacknowledged_size).to be == statistics.total_size - 34
			expect(statistics.unacknowledged_size).to be == "中".bytesize - 1
			
			# The message was never finished, so the counters are not reportable as complete:
			expect(statistics.finished?).to be == false
			expect(statistics).not.to be(:complete?)
		end
		
		it "closes the body with the write error, preserving the existing error contract" do
			body = Protocol::HTTP::Body::Buffered.new(["中", "", "x"])
			
			expect do
				connection.write_chunked_body(body, false, nil, statistics)
			end.to raise_exception(RecordingStream::Failure)
			
			# The body was closed, and the stream was never asked to flush (the failure preceded it):
			expect(stream.records.last.error).to be_a(RecordingStream::Failure)
		end
	end
	
	with "a body that raises while being read" do
		class ExplodingBody < Protocol::HTTP::Body::Readable
			def initialize(chunks, explode_at)
				@chunks = chunks
				@explode_at = explode_at
				@index = 0
			end
			
			def length
				nil
			end
			
			def empty?
				false
			end
			
			def read
				if @index >= @explode_at
					raise IOError, "Body exploded!"
				end
				
				if chunk = @chunks[@index]
					@index += 1
					return chunk
				end
			end
		end
		
		it "propagates the body error and does not report a complete message" do
			stream = RecordingStream.new
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			statistics = Protocol::HTTP1::WriteStatistics.new
			
			expect do
				connection.write_chunked_body(ExplodingBody.new(["a", "b", "c"], 2), false, nil, statistics)
			end.to raise_exception(IOError, message: be == "Body exploded!")
			
			# The two chunks that were read were fully encoded before the body raised:
			expect(statistics.payload_size).to be == 2
			expect(statistics.framing_size).to be == "transfer-encoding: chunked\r\n\r\n1\r\n\r\n1\r\n\r\n".bytesize
			expect(statistics).not.to be(:complete?)
			
			# The partial message was flushed to the transport, but the terminal chunk was never written:
			expect(stream.output).to be == "transfer-encoding: chunked\r\n\r\n1\r\na\r\n1\r\nb\r\n"
		end
	end
	
	with "fully written but the final flush fails" do
		it "reports the counters as complete, because the underlying boundary is the write acknowledgement" do
			stream = RecordingStream.new(fail_flush: true)
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			statistics = Protocol::HTTP1::WriteStatistics.new
			
			expect do
				connection.write_chunked_body(
					Protocol::HTTP::Body::Buffered.new(["中", "", "x"]), false, {"x-end" => "yes"},
					statistics
				)
			end.to raise_exception(RecordingStream::Failure, message: be == "Flush failed!")
			
			# Every encoded byte was handed to and acknowledged by the transport; only the flush failed,
			# and flushing adds no bytes, so the counters are still exact:
			expected = "transfer-encoding: chunked\r\n\r\n3\r\n中\r\n1\r\nx\r\n0\r\nx-end: yes\r\n\r\n"
			expect(stream.output).to be == expected
			expect(statistics.payload_size).to be == 4
			expect(statistics.framing_size).to be == expected.bytesize - 4
			expect(statistics.acknowledged_size).to be == expected.bytesize
			expect(statistics.unacknowledged_size).to be == 0
			
			expect(statistics.finished?).to be == true
			expect(statistics).to be(:complete?)
		end
		
		it "reports fixed-length counters as complete too" do
			stream = RecordingStream.new(fail_flush: true)
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			statistics = Protocol::HTTP1::WriteStatistics.new
			
			expect do
				connection.write_fixed_length_body(
					Protocol::HTTP::Body::Buffered.new(["yz"]), 2, false,
					statistics
				)
			end.to raise_exception(RecordingStream::Failure, message: be == "Flush failed!")
			
			expect(stream.output).to be == "content-length: 2\r\n\r\nyz"
			expect(statistics.payload_size).to be == 2
			expect(statistics.framing_size).to be == "content-length: 2\r\n\r\n".bytesize
			expect(statistics).to be(:complete?)
		end
	end
	
	with "writes that return in multiple parts" do
		it "retries the remainder so the byte stream stays intact and the counters become complete" do
			# The transport accepts at most 4 bytes per call:
			stream = RecordingStream.new(accept: 4)
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			statistics = Protocol::HTTP1::WriteStatistics.new
			
			connection.write_chunked_body(
				Protocol::HTTP::Body::Buffered.new(["中", "", "x"]), false, {"x-end" => "yes"},
				statistics
			)
			
			expected = "transfer-encoding: chunked\r\n\r\n3\r\n中\r\n1\r\nx\r\n0\r\nx-end: yes\r\n\r\n"
			
			# The reassembled bytes are exactly the same as a single uninterrupted write:
			expect(stream.output).to be == expected
			
			# Every write was short (at most 4 bytes), so each encoded piece was written across several calls:
			expect(stream.short_write?).to be == true
			
			# Once all parts have been accepted, the counters are complete:
			expect(statistics.payload_size).to be == 4
			expect(statistics.framing_size).to be == expected.bytesize - 4
			expect(statistics.acknowledged_size).to be == expected.bytesize
			expect(statistics.unacknowledged_size).to be == 0
			expect(statistics).to be(:complete?)
		end
		
		it "keeps the counters exact for fixed-length bodies written across many calls" do
			stream = RecordingStream.new(accept: 3)
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			statistics = Protocol::HTTP1::WriteStatistics.new
			
			connection.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["yz"]), 2, false, statistics)
			
			expect(stream.output).to be == "content-length: 2\r\n\r\nyz"
			expect(statistics.payload_size).to be == 2
			expect(statistics.framing_size).to be == "content-length: 2\r\n\r\n".bytesize
			expect(statistics).to be(:complete?)
		end
	end
	
	with "a body whose close callback fails" do
		class ClosingBody < Protocol::HTTP::Body::Buffered
			def close(error = nil)
				super
				raise IOError, "Close callback failed!"
			end
		end
		
		it "still reports a complete message, since the encoding was fully written" do
			stream = RecordingStream.new
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			statistics = Protocol::HTTP1::WriteStatistics.new
			
			# The write side completes successfully; the failure comes only from the close callback in the ensure:
			expect do
				connection.write_fixed_length_body(ClosingBody.new(["yz"]), 2, false, statistics)
			end.to raise_exception(IOError, message: be == "Close callback failed!")
			
			expect(stream.output).to be == "content-length: 2\r\n\r\nyz"
			expect(statistics.payload_size).to be == 2
			expect(statistics.framing_size).to be == "content-length: 2\r\n\r\n".bytesize
			expect(statistics.acknowledged_size).to be == stream.output.bytesize
			expect(statistics).to be(:complete?)
		end
	end
	
	with "the existing write error contract" do
		it "propagates a transport failure while accounting" do
			stream = RecordingStream.new(fail_after: 33)
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			statistics = Protocol::HTTP1::WriteStatistics.new
			
			expect do
				connection.write_chunked_body(Protocol::HTTP::Body::Buffered.new(["x"]), false, nil, statistics)
			end.to raise_exception(RecordingStream::Failure)
		end
		
		it "still maps EPIPE to RemoteError while accounting" do
			# A transport that fails with EPIPE after the header and length line are accepted:
			stream = RecordingStream.new(fail_after: 33, fail_with: Errno::EPIPE)
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			statistics = Protocol::HTTP1::WriteStatistics.new
			
			expect do
				connection.write_chunked_body(Protocol::HTTP::Body::Buffered.new(["x"]), false, nil, statistics)
			end.to raise_exception(Protocol::HTTP::RemoteError, message: be == "Remote connection closed during write!")
			
			# The bytes determined before the failure are still recorded:
			expect(statistics.framing_size).to be == "transfer-encoding: chunked\r\n\r\n1\r\n".bytesize
			expect(statistics.payload_size).to be == 1
			expect(statistics.unacknowledged_size).to be == 1
			expect(statistics).not.to be(:complete?)
		end
	end
	
	with "#write_body dispatch" do
		it "counts the connection header as framing for a chunked response" do
			stream = RecordingStream.new
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			connection.persistent = false
			
			statistics = Protocol::HTTP1::WriteStatistics.new
			connection.write_body("HTTP/1.1", StreamingBody.new(["x"]), false, nil, false, statistics)
			
			# Non-persistent connections force chunked for HTTP/1.1 responses, and add the `connection: close` header:
			expect(stream.output).to be == "connection: close\r\ntransfer-encoding: chunked\r\n\r\n1\r\nx\r\n0\r\n\r\n"
			
			payload, framing = split_chunked(stream.output)
			expect(statistics.payload_size).to be == payload
			expect(statistics.payload_size).to be == 1
			expect(statistics.framing_size).to be == framing
			expect(statistics).to be(:complete?)
		end
		
		it "counts an empty body as pure framing that is immediately complete" do
			stream = RecordingStream.new
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			
			statistics = Protocol::HTTP1::WriteStatistics.new
			connection.write_body("HTTP/1.1", nil, false, nil, false, statistics)
			
			expect(stream.output).to be == "content-length: 0\r\n\r\n"
			expect(statistics.payload_size).to be == 0
			expect(statistics.framing_size).to be == "content-length: 0\r\n\r\n".bytesize
			expect(statistics).to be(:complete?)
		end
		
		it "does not count a HEAD body's payload, but does count its framing" do
			stream = RecordingStream.new
			connection = Protocol::HTTP1::Connection.new(stream, state: :open)
			
			statistics = Protocol::HTTP1::WriteStatistics.new
			body = Protocol::HTTP::Body::Buffered.new(["ignored"])
			connection.write_body("HTTP/1.1", body, true, nil, false, statistics)
			
			# The declared length is still advertised even though no body bytes are sent:
			expect(stream.output).to be == "content-length: 7\r\n\r\n"
			expect(statistics.payload_size).to be == 0
			expect(statistics.framing_size).to be == "content-length: 7\r\n\r\n".bytesize
			expect(statistics).to be(:complete?)
		end
	end
end
