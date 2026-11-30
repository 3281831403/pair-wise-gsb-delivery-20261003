# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2026, by Samuel Williams.

require "protocol/http/body/readable"

module Protocol
	module HTTP1
		module Body
			# Represents a fixed length body.
			class Fixed < HTTP::Body::Readable
				# The maximum amount of body data returned by a single read.
				BLOCK_SIZE = 1024 * 64
				
				# Initialize the body with the given connection and length.
				#
				# @parameter connection [Protocol::HTTP1::Connection] the connection to read the body from.
				# @parameter length [Integer] the length of the body.
				def initialize(connection, length)
					@connection = connection
					
					@length = length
					@remaining = length
				end
				
				# @attribute [Integer] the length of the body.
				attr :length
				
				# @attribute [Integer] the remaining bytes to read.
				attr :remaining
				
				# @returns [Boolean] true if the body is empty.
				def empty?
					@connection.nil? or @remaining == 0
				end
				
				# Close the connection.
				#
				# @parameter error [Exception | Nil] the error that caused the connection to be closed, if any.
				def close(error = nil)
					if connection = @connection
						@connection = nil

						unless @remaining == 0
							connection.close_read
						end
					end

					super
				end

				# Drain the remaining body, up to the given budget, so that the connection can be reused to read the next response.
				#
				# Reads and discards up to `@remaining` bytes — never more than the boundary of this response — including any data already buffered by the underlying stream but not yet delivered. If the body cannot be fully drained within the given budget, the read side of the connection is closed, as per {#close}.
				#
				# @parameter budget [Integer | Nil] the maximum number of bytes to drain, or nil to drain all remaining data.
				# @parameter timeout [Numeric | Nil] the maximum time to wait for the remaining data, in seconds, or nil to wait indefinitely.
				# @returns [Boolean] true if the body was fully drained and the connection can be reused to read the next response.
				# @raises [DrainError] if the time budget expired before the body was fully drained.
				def drain(budget = nil, timeout: nil)
					if connection = @connection
						# From this point on, we are responsible for the cleanup of the connection:
						@connection = nil

						begin
							if timeout
								deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + timeout
							end

							while @remaining > 0
								if budget
									# The budget was exhausted before the body was fully drained:
									break if budget <= 0

									length = [@remaining, BLOCK_SIZE, budget].min
								else
									length = [@remaining, BLOCK_SIZE].min
								end

								if deadline
									remaining_time = deadline - Process.clock_gettime(Process::CLOCK_MONOTONIC)

									unless connection.wait_readable(remaining_time > 0 ? remaining_time : 0)
										raise DrainError.new("Time budget expired while draining body", length: @length, remaining: @remaining)
									end
								end

								chunk = connection.readpartial(length)

								@remaining -= chunk.bytesize
								budget -= chunk.bytesize if budget
							end

							if @remaining == 0
								connection.receive_end_stream!
								return true
							end
						ensure
							# If the body was not fully drained, the connection cannot be reused:
							connection.close_read unless @remaining == 0
						end
					end

					# If the body was already fully read, the connection can be reused:
					return @remaining == 0
				end

				# Read a chunk of data.
				#
				# @returns [String | Nil] the next chunk of data.
				# @raises [EOFError] if the connection is closed before the expected length is read.
				def read
					if @remaining > 0
						if @connection
							# `readpartial` will raise `EOFError` if the connection is finished, or `IOError` if the connection is closed.
							chunk = @connection.readpartial([@remaining, BLOCK_SIZE].min)
							
							@remaining -= chunk.bytesize
							
							if @remaining == 0
								@connection.receive_end_stream!
								@connection = nil
							end
							
							return chunk
						end
						
						# If the connection has been closed before we have read the expected length, raise an error:
						raise EOFError, "Connection closed before expected length was read!"
					end
				end
				
				# @returns [String] a human-readable representation of the body.
				def inspect
					"#<#{self.class} #{@length} bytes, #{@remaining} remaining, #{empty? ? 'finished' : 'reading'}>"
				end
				
				# @returns [Hash] JSON representation for tracing and debugging.
				def as_json(...)
					super.merge(
						remaining: @remaining,
						state: @connection ? "open" : "closed"
					)
				end
			end
		end
	end
end
