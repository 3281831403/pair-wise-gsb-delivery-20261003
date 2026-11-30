# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2026, by Samuel Williams.
# Copyright, 2023, by Thomas Morgan.

require "protocol/http/body/readable"

module Protocol
	module HTTP1
		module Body
			# Represents a chunked body, which is a series of chunks, each with a length prefix.
			#
			# See https://tools.ietf.org/html/rfc7230#section-4.1 for more details on the chunked transfer encoding.
			class Chunked < HTTP::Body::Readable
				CRLF = "\r\n"
				SEMICOLON = ";"
				EQUALS = "="
				QUOTE = '"'

				# The maximum amount of body data returned by a single read.
				BLOCK_SIZE = 1024 * 64

				# Initialize the chunked body.
				#
				# @parameter connection [Protocol::HTTP1::Connection] the connection to read the body from.
				# @parameter headers [Protocol::HTTP::Headers] the headers to read the trailer into, if any.
				# @parameter on_extensions [Proc | Nil] an optional observer called once for every chunk that is read successfully. It receives the zero-based chunk index and the ordered chunk extensions as an array of `[name, value]` pairs. Extensions are only reported after the whole chunk (including its terminator) has been consumed, so a chunk that is interrupted by EOF or {#close} is never reported and its extensions are never replayed. A block given to the constructor is used as the observer when `on_extensions` is not provided.
				def initialize(connection, headers, on_extensions: nil, &block)
					@connection = connection
					@finished = false

					@headers = headers

					@length = 0
					@count = 0
					@remaining = nil

					# The observer notified of chunk extensions, if any:
					@on_extensions = on_extensions || block

					# The extensions attached to the chunk whose data is currently being read. They are held back until the chunk terminator is read, so an interrupted chunk is never observed:
					@pending_extensions = nil
				end
				
				# @attribute [Integer] the number of chunks read so far.
				attr :count
				
				# @attribute [Integer] the length of the body if known.
				def length
					# We only know the length once we've read the final chunk:
					if @finished
						@length
					end
				end
				
				# @returns [Boolean] true if the body is empty, in other words {read} will return `nil`.
				def empty?
					@connection.nil?
				end
				
				# Close the connection and mark the body as finished.
				#
				# @parameter error [Exception | Nil] the error that caused the body to be closed, if any.
				def close(error = nil)
					if connection = @connection
						@connection = nil
						
						unless @finished
							connection.close_read
						end
					end
					
					super
				end
				
				VALID_CHUNK_LENGTH = /\A[0-9a-fA-F]+\z/
				
				# Read a chunk of data.
				#
				# Follows the procedure outlined in https://tools.ietf.org/html/rfc7230#section-4.1.3
				#
				# @returns [String | Nil] the next chunk of data, or `nil` if the body is finished.
				# @raises [EOFError] if the connection is closed before the expected length is read.
				def read
					while !@finished
						unless @connection
							raise EOFError, "Connection closed before expected length was read!"
						end
						
						if @remaining
							if @remaining > 0
								chunk = @connection.readpartial([@remaining, BLOCK_SIZE].min)
								@remaining -= chunk.bytesize
								@length += chunk.bytesize

								return chunk
							end

							terminator = @connection.read(CRLF.bytesize)

							unless terminator&.bytesize == CRLF.bytesize
								raise EOFError, "Connection closed before expected length was read!"
							end

							unless terminator == CRLF
								raise BadRequest, "Invalid chunk terminator: #{terminator.inspect}"
							end

							# The whole chunk, including its terminator, has been read successfully, so its extensions can be observed exactly once:
							self.emit_extensions
							@remaining = nil
							@count += 1
						else
							line = @connection.read_line
							length, raw_extensions = self.parse_chunk_line(line)

							unless length =~ VALID_CHUNK_LENGTH
								raise BadRequest, "Invalid chunk length: #{length.inspect}"
							end

							length = Integer(length, 16)

							if length == 0
								read_trailer

								# The final chunk has been read and the connection is now closed:
								@connection.receive_end_stream!
								@connection = nil
								@finished = true

								return nil
							end

							@remaining = length
							# Hold the extensions back until every byte of the chunk and its terminator have been read:
							@pending_extensions = self.parse_extensions(raw_extensions)
						end
					end
				rescue EOFError
					if connection = @connection
						@connection = nil
						connection.close_read
					end
					
					raise
				end
				
				# @returns [String] a human-readable representation of the body.
				def inspect
					"\#<#{self.class} #{@length} bytes read in #{@count} chunks, #{@finished ? 'finished' : 'reading'}>"
				end
				
				# @returns [Hash] JSON representation for tracing and debugging.
				def as_json(...)
					super.merge(
						count: @count,
						finished: @finished,
						state: @connection ? "open" : "closed"
					)
				end
				
				private

				# Split a chunk line into its length and the raw extension strings.
				#
				# Semicolons inside a quoted string do not separate extensions, so a quoted value such as `src="a;b"` is kept whole.
				#
				# @parameter line [String] the chunk line without its trailing CRLF.
				# @returns [Tuple(String, Array(String))] the length and the raw extensions without their leading semicolons.
				def parse_chunk_line(line)
					parts = []
					current = String.new.b
					quoted = false

					line.each_char do |character|
						case character
						when QUOTE
							quoted = !quoted
							current << character
						when SEMICOLON
							if quoted
								current << character
							else
								parts << current
								current = String.new.b
							end
						else
							current << character
						end
					end

					parts << current

					return parts.first, parts.drop(1)
				end

				# Parse the raw chunk extensions into an ordered list of `[name, value]` pairs.
				#
				# The order of extensions is preserved, including repeated extensions with the same name. A value is only present when an equals sign is given: an empty value (`name=`) is reported as an empty string, while a bare extension without an equals sign is reported with a `nil` value. Quoting separators inside quoted values are kept as part of the value.
				#
				# @parameter extensions [Array(String)] the raw extension strings, without their leading semicolons.
				# @returns [Array(Array(String, String | Nil))] the ordered, frozen extension pairs.
				def parse_extensions(extensions)
					extensions.map do |extension|
						name, value = extension.split(EQUALS, 2)

						if extension.include?(EQUALS)
							[name, value || "".b].freeze
						else
							[name, nil].freeze
						end
					end.freeze
				end

				# Report the extensions of the chunk that was just read in full.
				#
				# This is only invoked once the chunk data and its terminator have been consumed, so interrupted chunks are never observed. The pending extensions are cleared afterwards and are therefore never replayed.
				def emit_extensions
					if @on_extensions
						@on_extensions.call(@count, @pending_extensions)
					end
				ensure
					@pending_extensions = nil
				end

				# Read the trailer from the connection, and add any headers to the trailer.
				def read_trailer
					while line = @connection.read_line
						# Empty line indicates end of trailer:
						break if line.empty?
						
						if match = line.match(HEADER)
							# SECURITY: Trailers join the headers unmarked. This is not a smuggling vector: `trailer: true` admits only fields whose policy permits trailers, and position does not change what those fields mean.
							@headers.add(match[1], match[2], trailer: true)
						else
							raise BadHeader, "Could not parse header: #{line.inspect}"
						end
					end
				end
			end
		end
	end
end
