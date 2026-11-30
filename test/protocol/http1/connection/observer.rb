# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "protocol/http1/connection"
require "protocol/http/body/buffered"

require "connection_context"

# An observer which records every event emitted by the response receiving path.
class RecordingObserver < Protocol::HTTP1::Connection::Observer
	# The ordered list of events, each an array starting with the event name.
	attr :events

	def initialize
		super

		@events = []
	end

	# @returns [Array] the recorded `response` events.
	def responses
		@events.select { |event| event.first == :response }
	end

	# @returns [Array] the recorded `interim_response` events.
	def interim_responses
		@events.select { |event| event.first == :interim }
	end

	# @returns [Array] the body chunks reported by `body_read`.
	def chunks
		@events.filter_map { |event| event[1] if event.first == :read }
	end

	# @returns [Array] the recorded `body_complete` events.
	def completions
		@events.select { |event| event.first == :complete }
	end

	# @returns [Array] the recorded `body_abandoned` events.
	def abandonments
		@events.select { |event| event.first == :abandoned }
	end

	def interim_response(version, status, reason, headers)
		@events << [:interim, version, status, reason, headers]
	end

	def response(version, status, reason, headers, declared_length)
		@events << [:response, version, status, reason, headers, declared_length]
	end

	def body_read(chunk)
		@events << [:read, chunk]
	end

	def body_complete(bytes_read)
		@events << [:complete, bytes_read]
	end

	def body_abandoned(bytes_read, error)
		@events << [:abandoned, bytes_read, error]
	end
end

describe Protocol::HTTP1::Connection do
	include_context ConnectionContext

	# Drive a full request/response exchange using the high level connection API.
	def exchange(method)
		client.write_request("localhost", method, "/", "HTTP/1.1", {})
		client.write_body("HTTP/1.1", nil)

		_authority, request_method, _path, _version, _headers, _body = server.read_request

		yield request_method
	end

	# Read every interim response, returning the first final response.
	def read_final_response(method, observer)
		loop do
			version, status, reason, headers, body = client.read_response(method, observer: observer)

			return version, status, reason, headers, body unless status >= 100 and status < 200
		end
	end

	with "response observer" do
		it "is optional and leaves the normal response path unchanged" do
			# No observer is given, so the body is the original body object:
			exchange("GET") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["ok"]), 2, false)
			end

			version, status, reason, headers, body = client.read_response("GET")

			expect(status).to be == 200
			expect(body).to be_a(Protocol::HTTP1::Body::Fixed)
			expect(body.length).to be == 2
			expect(body.read).to be == "ok"
			expect(body.read).to be_nil

			# The normal completion transition still happens:
			expect(client).to be(:idle?)
		end

		it "distinguishes a HEAD response from the following GET response on one connection" do
			observer = RecordingObserver.new

			# First exchange: HEAD, declared body length of 20, no body transmitted.
			exchange("HEAD") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["x" * 20]), 20, true)
			end

			version, status, reason, headers, head_body = read_final_response("HEAD", observer)

			# The application still sees the declared length through the head body:
			expect(head_body).to be_a(Protocol::HTTP::Body::Head)
			expect(head_body.length).to be == 20
			expect(head_body.read).to be_nil

			# The HEAD response reported its declared length, zero read bytes and completed at the headers:
			expect(observer.responses.size).to be == 1
			response = observer.responses.first
			expect(response[0]).to be == :response
			expect(response[1]).to be == "HTTP/1.1"
			expect(response[2]).to be == 200
			expect(response[3]).to be == "OK"
			expect(response[4]).to be == headers
			expect(response[5]).to be == 20
			expect(observer.chunks).to be(:empty?)
			expect(observer.completions).to be == [[:complete, 0]]
			expect(observer.abandonments).to be(:empty?)
			expect(client).to be(:idle?)

			# Second exchange: GET with a real body on the reused connection.
			exchange("GET") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["ok"]), 2, false)
			end

			version, status, reason, headers, get_body = read_final_response("GET", observer)

			# Nothing is reported as read until the application actually reads the body:
			expect(observer.completions.size).to be == 1
			expect(observer.chunks).to be(:empty?)

			# The completion point of the GET response is only reported once "ok" is fully read:
			expect(get_body.read).to be == "ok"
			expect(observer.completions.size).to be == 1

			expect(get_body.read).to be_nil
			expect(observer.completions).to be == [[:complete, 0], [:complete, 2]]
			expect(observer.chunks).to be == ["ok"]

			# The full picture keeps the two responses clearly separated:
			expect(observer.responses.map { |event| event[2] }).to be == [200, 200]
			expect(observer.responses.map { |event| event[5] }).to be == [20, 2]
			expect(client).to be(:idle?)
		end

		it "does not count bytes buffered for the next response against the HEAD response" do
			observer = RecordingObserver.new

			# First exchange: HEAD with a declared length of 20 and no transmitted body.
			exchange("HEAD") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["x" * 20]), 20, true)
			end

			version, status, reason, headers, head_body = read_final_response("HEAD", observer)

			expect(head_body.length).to be == 20
			expect(observer.chunks).to be(:empty?)
			expect(observer.completions).to be == [[:complete, 0]]

			# Second exchange: write the whole response (including its body) before the client
			# starts reading it, so the body bytes are buffered inside the stream.
			exchange("GET") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["ok"]), 2, false)
			end

			version, status, reason, headers, get_body = client.read_response("GET", observer: observer)

			# The buffered body bytes are only attributed to the GET response as they are read:
			expect(get_body.join).to be == "ok"
			expect(observer.chunks).to be == ["ok"]
			expect(observer.completions).to be == [[:complete, 0], [:complete, 2]]
			expect(observer.responses.map { |event| event[5] }).to be == [20, 2]
		end

		it "separates an interim response from the final HEAD response" do
			observer = RecordingObserver.new

			exchange("HEAD") do
				server.write_interim_response("HTTP/1.1", 100, {})
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["x" * 20]), 20, true)
			end

			version, status, reason, headers, body = read_final_response("HEAD", observer)

			# The interim response is reported on its own and never as a completed response:
			expect(observer.interim_responses.size).to be == 1
			interim = observer.interim_responses.first
			expect(interim[0]).to be == :interim
			expect(interim[1]).to be == "HTTP/1.1"
			expect(interim[2]).to be == 100
			expect(interim[3]).to be == "Continue"

			expect(observer.responses.size).to be == 1
			expect(observer.responses.first[2]).to be == 200
			expect(observer.responses.first[5]).to be == 20

			# Only the final response has a completion point, at the end of its headers:
			expect(observer.completions).to be == [[:complete, 0]]
			expect(observer.abandonments).to be(:empty?)
		end

		it "reports an abandoned fixed length body rather than a completed one" do
			observer = RecordingObserver.new

			exchange("GET") do
				# Declare 10 bytes but only make the first 5 available straight away:
				server.stream.write("HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n12345")
				server.stream.flush
			end

			version, status, reason, headers, body = client.read_response("GET", observer: observer)

			expect(body.length).to be == 10

			# The application reads part of the body and then gives up on the rest:
			expect(body.read).to be == "12345"
			expect(observer.chunks).to be == ["12345"]

			body.close

			# A truncated fixed length body is abandoned, never reported as fully read:
			expect(observer.completions).to be(:empty?)
			expect(observer.abandonments).to be == [[:abandoned, 5, nil]]

			# The unread framing makes the connection unsafe to reuse:
			expect(client).not.to be(:persistent)
			expect(client).to be(:closed?)
		end

		it "reports a fully consumed fixed length body as completed" do
			observer = RecordingObserver.new

			exchange("GET") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["ok"]), 2, false)
			end

			version, status, reason, headers, body = client.read_response("GET", observer: observer)

			expect(body.join).to be == "ok"

			expect(observer.chunks).to be == ["ok"]
			expect(observer.completions).to be == [[:complete, 2]]
			expect(observer.abandonments).to be(:empty?)
			expect(observer.responses.first[5]).to be == 2
			expect(client).to be(:idle?)
		end

		it "reports a fully consumed chunked body as completed with no declared length" do
			observer = RecordingObserver.new

			exchange("GET") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_chunked_body(Protocol::HTTP::Body::Buffered.new(["Hello", "World"]), false)
			end

			version, status, reason, headers, body = client.read_response("GET", observer: observer)

			# A chunked body declares no content length:
			expect(observer.responses.first[5]).to be_nil

			expect(body.join).to be == "HelloWorld"

			expect(observer.chunks).to be == ["Hello", "World"]
			expect(observer.completions).to be == [[:complete, 10]]
			expect(observer.abandonments).to be(:empty?)
			expect(client).to be(:idle?)
		end

		it "reports an abandoned chunked body rather than a completed one" do
			observer = RecordingObserver.new

			exchange("GET") do
				# Two chunks, with the second one delayed so it cannot be read straight away:
				server.stream.write("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nHello\r\n")
				server.stream.flush
			end

			version, status, reason, headers, body = client.read_response("GET", observer: observer)

			expect(body.read).to be == "Hello"
			expect(observer.chunks).to be == ["Hello"]

			body.close

			expect(observer.completions).to be(:empty?)
			expect(observer.abandonments).to be == [[:abandoned, 5, nil]]
			expect(client).not.to be(:persistent)
			expect(client).to be(:closed?)
		end

		it "reports a response without a body as completed at the headers" do
			observer = RecordingObserver.new

			exchange("GET") do
				# A 204 response never carries a body and needs no content-length header.
				# `write_body` with a nil body sends the framing and returns the server to idle:
				server.write_response("HTTP/1.1", 204, {})
				server.write_body("HTTP/1.1", nil)
			end

			version, status, reason, headers, body = client.read_response("GET", observer: observer)

			expect(body).to be_nil
			expect(observer.responses.first[2]).to be == 204
			# `write_body` with a nil body declares an empty (zero length) body:
			expect(observer.responses.first[5]).to be == 0
			expect(observer.chunks).to be(:empty?)
			expect(observer.completions).to be == [[:complete, 0]]
			expect(observer.abandonments).to be(:empty?)
			expect(client).to be(:idle?)
		end

		it "behaves identically when observation is disabled" do
			# The same HEAD then GET sequence, with no observer wired up at all.

			exchange("HEAD") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["x" * 20]), 20, true)
			end

			version, status, reason, headers, head_body = read_final_response("HEAD", nil)

			# The head body keeps its declared length and empty read semantics:
			expect(head_body).to be_a(Protocol::HTTP::Body::Head)
			expect(head_body.length).to be == 20
			expect(head_body.read).to be_nil

			exchange("GET") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["ok"]), 2, false)
			end

			# Same inputs, no observer argument at all:
			version, status, reason, headers, body = client.read_response("GET")

			expect(status).to be == 200
			expect(body).to be_a(Protocol::HTTP1::Body::Fixed)
			expect(body.length).to be == 2
			expect(body.join).to be == "ok"
			expect(client).to be(:idle?)
		end

		it "supports the block form together with an observer" do
			observer = RecordingObserver.new

			exchange("GET") do
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["ok"]), 2, false)
			end

			yielded = client.read_response("GET", observer: observer) do |version, status, reason, headers, body|
				expect(status).to be == 200
				body.join
			end

			# The block form returns the block's result, as before:
			expect(yielded).to be == "ok"
			expect(observer.chunks).to be == ["ok"]
			expect(observer.completions).to be == [[:complete, 2]]
		end

		it "keeps an interim response and the final body completion in order" do
			observer = RecordingObserver.new

			exchange("GET") do
				server.write_interim_response("HTTP/1.1", 102, {})
				server.write_response("HTTP/1.1", 200, {})
				server.write_fixed_length_body(Protocol::HTTP::Body::Buffered.new(["ok"]), 2, false)
			end

			final = read_final_response("GET", observer)
			final.last.join

			# Interim first, then the final response, then the completion driven by the reads:
			expect(observer.events.map(&:first)).to be == [:interim, :response, :read, :complete]
			expect(observer.interim_responses.first[2]).to be == 102
			expect(observer.responses.first[2]).to be == 200
			expect(observer.completions).to be == [[:complete, 2]]
		end
	end
end

