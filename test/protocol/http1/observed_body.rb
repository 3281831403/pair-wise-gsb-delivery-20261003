# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "protocol/http1/observed_body"
require "protocol/http/body/buffered"
require "protocol/http/headers"

describe Protocol::HTTP1::Connection::Observer do
	it "has no-op callbacks so a partial implementation is enough" do
		observer = subject.new

		expect do
			observer.response("HTTP/1.1", 200, "OK", Protocol::HTTP::Headers.new, 10)
			observer.interim_response("HTTP/1.1", 100, "Continue", Protocol::HTTP::Headers.new)
			observer.body_read("chunk")
			observer.body_complete(5)
			observer.body_abandoned(3, nil)
		end.not.to raise_exception
	end
end

describe Protocol::HTTP1::Connection::ObservedBody do
	class CountingObserver < Protocol::HTTP1::Connection::Observer
		attr :chunks, :completed, :abandoned

		def initialize
			super

			@chunks = []
			@completed = []
			@abandoned = []
		end

		def body_read(chunk)
			@chunks << chunk
		end

		def body_complete(bytes_read)
			@completed << bytes_read
		end

		def body_abandoned(bytes_read, error)
			@abandoned << [bytes_read, error]
		end
	end

	let(:observer) {CountingObserver.new}
	let(:wrapped) {Protocol::HTTP::Body::Buffered.new(["Hello", " ", "World"])}
	let(:body) {subject.new(wrapped, observer)}

	with "#read" do
		it "reports every chunk read by the application" do
			expect(body.read).to be == "Hello"
			expect(body.read).to be == " "
			expect(observer.chunks).to be == ["Hello", " "]
			expect(observer.completed).to be(:empty?)
		end

		it "reports completion with the total byte count only at the real end" do
			expect(body.join).to be == "Hello World"

			expect(observer.chunks).to be == ["Hello", " ", "World"]
			expect(observer.completed).to be == [11]
			expect(observer.abandoned).to be(:empty?)
		end

		it "only reports completion once" do
			expect(body.join).to be == "Hello World"

			# The wrapped body keeps returning nil after the end, but completion fires once:
			expect(body.read).to be_nil
			expect(observer.completed).to be == [11]
		end
	end

	with "#close" do
		it "reports abandonment with the bytes read so far" do
			expect(body.read).to be == "Hello"

			body.close

			expect(observer.abandoned).to be == [[5, nil]]
			expect(observer.completed).to be(:empty?)
		end

		it "reports the error that caused the abandonment" do
			error = EOFError.new("truncated")

			body.read
			body.close(error)

			expect(observer.abandoned).to be == [[5, error]]
		end

		it "does not report abandonment after a natural completion" do
			body.join
			body.close

			expect(observer.completed).to be == [11]
			expect(observer.abandoned).to be(:empty?)
		end

		it "reports a failed read as an abandonment and re-raises" do
			failing = Object.new
			def failing.read
				raise EOFError, "truncated"
			end

			observed = subject.new(failing, observer)

			expect do
				observed.read
			end.to raise_exception(EOFError)

			expect(observer.completed).to be(:empty?)
			expect(observer.abandoned.size).to be == 1
			expect(observer.abandoned.first[0]).to be == 0
			expect(observer.abandoned.first[1]).to be_a(EOFError)
		end

		it "closes the wrapped body" do
			expect(wrapped).to receive(:close)

			body.close
		end
	end

	with "delegation" do
		it "forwards the length and emptiness of the wrapped body" do
			expect(body.length).to be == 11
			expect(body).not.to be(:empty?)
		end
	end
end
