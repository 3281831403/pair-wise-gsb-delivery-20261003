# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2026, by Samuel Williams.

require "protocol/http1/body/chunked"
require "connection_context"

CRLF = "\r\n"

# A minimal, reusable local byte stream which hands back one pre-arranged fragment per underlying read.
#
# Line-oriented reads (`gets`) and body reads (`readpartial`/`read`) are fed from separate fragment lists, which lets a test deliberately split chunk tokenization from reading the chunk data into distinct underlying reads. When the body fragments run out, further reads raise/return EOF.
class FragmentedStream
	# @parameter lines [Array(String)] complete CRLF-terminated lines returned, one per `gets`.
	# @parameter parts [Array(String)] body fragments returned, one per `readpartial`/`read`.
	def initialize(lines, parts)
		@lines = lines.map(&:b)
		@parts = parts.map(&:b)
	end

	# Connection#read_line? requires each returned line to be terminated.
	def gets(_separator, _limit = nil)
		@lines.shift
	end

	# A body read returns the next fragment, or signals EOF once exhausted.
	def readpartial(_length)
		raise EOFError if @parts.empty?

		@parts.shift
	end

	# A terminator/body read returns the next fragment, or `nil` at EOF.
	def read(_length)
		return nil if @parts.empty?

		@parts.shift
	end

	def close_read
	end
end

describe Protocol::HTTP1::Body::Chunked do
	let(:content) {"Hello World"}
	let(:postfix) {nil}
	let(:headers) {Protocol::HTTP::Headers.new}
	let(:buffer) {StringIO.new("#{content.bytesize.to_s(16)}\r\n#{content}\r\n0\r\n#{postfix}\r\n")}
	let(:connection) {Protocol::HTTP1::Connection.new(buffer, state: :open)}
	let(:body) {subject.new(connection, headers)}
	
	with "#inspect" do
		it "can be inspected" do
			expect(body.inspect).to be =~ /0 bytes read in 0 chunks, reading/
		end
	end
	
	with "#as_json" do
		it "returns JSON representation" do
			expect(body.as_json).to have_keys(
				class: be == "Protocol::HTTP1::Body::Chunked",
				length: be_nil, # Not finished yet
				stream: be == false,
				ready: be == false,
				empty: be == false,
				count: be == 0,
				finished: be == false,
				state: be == "open"
			)
		end
		
		it "shows finished state after reading all chunks" do
			body.read # Read the chunk
			body.read # Read the end (returns nil)
			expect(body.as_json).to have_keys(
				length: be == 11,
				count: be == 1,
				finished: be == true,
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
	
	with "#close" do
		it "invokes close_read on the stream if closing without reading all chunks" do
			expect(buffer).to receive(:close_read)
			
			body.close
			
			expect(body).to be(:empty?)
			expect(connection).to be(:half_closed_remote?)
		end
		
		it "invokes close_read on the stream if closing with an error" do
			expect(buffer).to receive(:close_read)
			
			body.close(EOFError)
			
			expect(body).to be(:empty?)
			expect(connection).to be(:half_closed_remote?)
		end
	end
	
	with "#read" do
		it "retrieves chunks of content" do
			expect(body.read).to be == "Hello World"
			expect(body.read).to be == nil
			expect(body.read).to be == nil
			
			expect(connection).to be(:half_closed_remote?)
		end
		
		it "updates number of bytes retrieved" do
			expect(body).to have_attributes(length: be_nil, count: be == 0)
			
			expect(body.read).to be == "Hello World"
			expect(body.read).to be_nil # there are no more chunks
			
			expect(body).to have_attributes(length: be == 11, count: be == 1)
			
			expect(body).to be(:empty?)
			expect(connection).to be(:half_closed_remote?)
		end
		
		it "bounds the amount of data returned" do
			content = "x" * (subject::BLOCK_SIZE + 1)
			buffer = StringIO.new("#{content.bytesize.to_s(16)}\r\n#{content}\r\n0\r\n\r\n")
			body = subject.new(Protocol::HTTP1::Connection.new(buffer, state: :open), headers)
			
			expect(body.read.bytesize).to be == subject::BLOCK_SIZE
			expect(body.read.bytesize).to be == 1
			expect(body.read).to be_nil
		end
		
		it "rejects an invalid chunk terminator" do
			buffer = StringIO.new("#{content.bytesize.to_s(16)}\r\n#{content}XX")
			body = subject.new(Protocol::HTTP1::Connection.new(buffer, state: :open), headers)
			
			expect(body.read).to be == content
			expect{body.read}.to raise_exception(Protocol::HTTP1::BadRequest)
		end
		
		with "trailer" do
			let(:postfix) {"ETag: abcd\r\n"}
			
			it "can read trailing etag" do
				headers.add("trailer", "etag")
				
				expect(body.read).to be == "Hello World"
				expect(headers["etag"]).to be_nil
				
				expect(body.read).to be == nil
				expect(headers["etag"]).to be == "abcd"
				
				expect(connection).to be(:half_closed_remote?)
			end
		end
		
		with "incomplete trailer" do
			let(:buffer) {StringIO.new("0\r\n")}
			
			it "raises EOFError when the final CRLF is missing" do
				expect{body.read}.to raise_exception(EOFError)
				
				expect(connection).to be(:half_closed_remote?)
			end
		end
		
		with "bad trailers" do
			let(:postfix) {":ETag abcd\r\n"}
			
			it "raises error" do
				headers.add("trailer", "etag")
				
				expect(body.read).to be == "Hello World"
				expect(headers["etag"]).to be_nil
				
				expect{body.read}.to raise_exception(Protocol::HTTP1::BadHeader)
				
				body.close
				
				expect(connection).to be(:half_closed_remote?)
			end
		end
		
		with "invalid content length" do
			let(:buffer) {StringIO.new("#{(content.bytesize + 1).to_s(16)}\r\n#{content}")}

			it "raises error" do
				expect(body.read).to be == content
				expect{body.read}.to raise_exception(EOFError)

				expect(connection).to be(:half_closed_remote?)
			end
		end
	end

	with "chunk extensions" do
		# Each underlying read returns a single fragment, so tokenizing a chunk line and reading its body are deliberately split into separate reads:
		let(:lines) do
			[
				# Chunk `abc` carries a quoted extension (whose value contains a separator) and a second, same-named extension:
				'3;src="a;b";src' + CRLF,
				# Chunk `de` carries no extensions:
				'2' + CRLF,
				# Terminating chunk followed by a trailer:
				'0' + CRLF,
				'X-Done: 1' + CRLF,
				'' + CRLF
			]
		end

		# The body of each chunk is split across multiple underlying reads:
		let(:parts) {["ab", "c", CRLF, "de", CRLF]}

		let(:stream) {FragmentedStream.new(lines, parts)}
		let(:connection) {Protocol::HTTP1::Connection.new(stream, state: :open)}
		let(:events) {[]}
		let(:body) {subject.new(connection, headers) {|index, extensions| events << [index, extensions]}}

		it "reports extensions aligned with successfully read chunks while payload stays plain" do
			# The ordinary reader still only ever sees payload, across however many segments:
			payload = String.new.b
			while chunk = body.read
				payload << chunk
			end

			expect(payload).to be == "abcde"

			# One observation per chunk, in real chunk order:
			expect(events).to be == [
				# The quoted separator is preserved, the duplicate extension keeps its order, and a bare extension has a nil value:
				[0, [["src", '"a;b"'], ["src", nil]]],
				# A chunk without extensions is still reported once, with an empty extension list:
				[1, []]
			]

			# The terminating chunk delimiter and trailer are consumed through the normal entry points:
			expect(headers["x-done"]).to be == ["1"]
			expect(connection).to be(:half_closed_remote?)
		end

		it "reports each chunk only once regardless of how its payload is segmented" do
			expect(body.read).to be == "ab"
			expect(body.read).to be == "c"
			# Reading the terminator completes the first chunk and reports it exactly once:
			expect(body.read).to be == "de"
			expect(body.read).to be_nil

			# Two chunks, two observations, even though the first chunk was read in segments:
			expect(events.map(&:first)).to be == [0, 1]
			expect(events.map(&:last)).to be == [[["src", '"a;b"'], ["src", nil]], []]

			# Further reads never replay an observation:
			expect(body.read).to be_nil
			expect(events.size).to be == 2
		end

		it "freezes the observed extension data" do
			while body.read
			end

			events.each do |index, extensions|
				expect(extensions).to be(:frozen?)
				extensions.each {|pair| expect(pair).to be(:frozen?)}
			end
		end

		it "does not interfere with reading when no observer is given" do
			plain = subject.new(
				Protocol::HTTP1::Connection.new(FragmentedStream.new(lines, parts), state: :open),
				headers
			)

			expect(plain.join).to be == "abcde"
			expect(headers["x-done"]).to be == ["1"]
		end

		with "observer given as a keyword" do
			let(:body) do
				observer = ->(index, extensions) {events << [index, extensions]}
				subject.new(connection, headers, on_extensions: observer)
			end

			it "invokes the keyword observer" do
				body.join
				expect(events.map(&:first)).to be == [0, 1]
			end
		end

		with "extension value forms" do
			let(:lines) {["4;empty=;bare;quoted=\"x=y\";again=" + CRLF, "0" + CRLF, "" + CRLF]}
			let(:parts) {["DATA", CRLF]}

			it "preserves empty, bare, and quoted values" do
				body.read
				body.read

				expect(events).to be == [[
					0,
					[
						["empty", ""],
						["bare", nil],
						["quoted", '"x=y"'],
						["again", ""]
					]
				]]
			end
		end

		with "interrupted chunk" do
			# The first chunk completes fully; the second never finishes:
			let(:lines) {["3;name=one" + CRLF, "2;name=two" + CRLF]}

			with "EOF partway through the chunk body" do
				# Only one byte of the two-byte second chunk is delivered before EOF:
				let(:parts) {["ab", "c", CRLF, "d"]}

				it "does not report the incomplete chunk or replay extensions" do
					expect(body.read).to be == "ab"
					expect(body.read).to be == "c"
					# Completing the first chunk reports it; then the partial second chunk returns what it has:
					expect(body.read).to be == "d"

					expect(events).to be == [[0, [["name", "one"]]]]

					expect{body.read}.to raise_exception(EOFError)

					# The incomplete second chunk is never observed:
					expect(events).to be == [[0, [["name", "one"]]]]

					# A later read does not replay the already-observed extensions:
					expect{body.read}.to raise_exception(EOFError)
					expect(events).to be == [[0, [["name", "one"]]]]
				end
			end

			with "reader stops midway" do
				let(:parts) {["ab", "c", CRLF, "d"]}

				it "never observes the chunk abandoned by close" do
					expect(body.read).to be == "ab"

					# Stop before even the first chunk terminator is read:
					body.close

					expect(events).to be == []

					expect{body.read}.to raise_exception(EOFError)
					expect(events).to be == []
				end
			end
		end

		with "end delimiter on a reusable stream" do
			let(:stream) do
				StringIO.new(
					"3;src=\"a;b\";src" + CRLF + "abc" + CRLF +
					"2" + CRLF + "de" + CRLF +
					"0" + CRLF + "X-Done: 1" + CRLF + CRLF
				)
			end

			it "consumes the terminating chunk so the stream position is reusable" do
				expect(body.join).to be == "abcde"

				# Everything through the final empty line has been consumed, leaving a reusable position at end of the buffered stream:
				expect(stream.eof?).to be == true
				expect(stream.pos).to be == stream.size
				expect(connection).to be(:half_closed_remote?)
				expect(headers["x-done"]).to be == ["1"]

				expect(events.map(&:first)).to be == [0, 1]
			end
		end
	end
end
