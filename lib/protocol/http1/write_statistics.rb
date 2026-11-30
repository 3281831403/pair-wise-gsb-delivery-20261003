# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

module Protocol
	module HTTP1
		# Tracks how many bytes a message actually put on the wire, split into application payload and transfer framing.
		#
		# The statistics are populated from the exact strings that {Connection} hands to the underlying stream, before any short write is resolved. In other words, the counters describe what was *given* to the transport, not (necessarily) what has been acknowledged by it:
		#
		# - {#payload_size} counts bytes that belong to the application body (the chunk data for chunked encoding, or the raw body for fixed length encoding).
		# - {#framing_size} counts bytes that exist only to delimit the message (chunk length lines, chunk terminators, the terminal chunk, trailers, `content-length`/`transfer-encoding` headers, and the trailing blank line).
		#
		# A short write (where {IO#write} accepts fewer bytes than requested) is therefore attributed in full to the corresponding counter, because the encoded bytes were determined before the transport accepted them. To reason about what was definitely acknowledged, combine the counters with {#acknowledged_size}: it advances only for the bytes the transport actually reports accepting, so {#unacknowledged_size} is the part of the encoded total that may not have reached the wire.
		#
		# Statistics are per-message: create a fresh instance for each response (or request) that should be measured independently, even when several messages share a single {Connection}.
		class WriteStatistics
			# @parameter payload_size [Integer] the number of payload (application body) bytes written so far.
			# @parameter framing_size [Integer] the number of framing (transfer encoding) bytes written so far.
			def initialize(payload_size: 0, framing_size: 0)
				@payload_size = payload_size
				@framing_size = framing_size
				
				@acknowledged_size = 0
				@finished = false
			end
			
			# @attribute [Integer] the number of payload bytes given to the transport.
			attr :payload_size
			
			# @attribute [Integer] the number of framing bytes given to the transport.
			attr :framing_size
			
			# @attribute [Integer] the number of bytes the transport has acknowledged writing in full.
			#
			# This is a lower bound on what actually reached the wire. It only advances when a single {IO#write} call accepts the whole string it was given; a partial write leaves it unchanged for that call.
			attr :acknowledged_size
			
			# @returns [Integer] the total number of bytes given to the transport, payload plus framing.
			def total_size
				@payload_size + @framing_size
			end
			
			# @returns [Integer] the number of bytes that were given to the transport but not (yet) acknowledged by it.
			#
			# After a short or failed write, this is the part of {#total_size} that may or may not have reached the wire. It is `0` once every write has been acknowledged.
			def unacknowledged_size
				total_size - @acknowledged_size
			end
			
			# Record that some bytes were given to the transport.
			#
			# @parameter size [Integer] the number of bytes.
			# @parameter kind [Symbol] either `:payload` or `:framing`.
			def add(size, kind)
				case kind
				when :payload
					@payload_size += size
				when :framing
					@framing_size += size
				else
					raise ArgumentError, "Unknown byte kind: #{kind.inspect}"
				end
			end
			
			# Record that the transport acknowledged a complete write.
			#
			# @parameter size [Integer] the number of bytes accepted by the transport.
			def acknowledge(size)
				@acknowledged_size += size
			end
			
			# Mark that the message encoding has been fully determined, i.e. every byte that the message will ever contain has been handed to the transport.
			#
			# This does not imply that the transport acknowledged all of those bytes; use {#complete?} for that. It is marked once the final framing byte has been written (before the final flush), so that a flush failure is still reported as a complete encoding.
			#
			# @returns [WriteStatistics] self.
			def finish!
				@finished = true
				
				return self
			end
			
			# @returns [Boolean] whether the message encoding was fully determined (the final framing byte was handed to the transport).
			def finished?
				@finished
			end
			
			# Whether the statistics are final and exact, and can be reported as a complete message.
			#
			# The underlying boundary is the transport's own write acknowledgements: the counters are reportable once the encoding is finished *and* every byte handed to the transport has been acknowledged by it. A failed flush does not affect this, because flushing adds no bytes. A short write that was never completed does, because some of the encoded bytes remain unacknowledged.
			#
			# @returns [Boolean] whether the counters are complete.
			def complete?
				@finished && @acknowledged_size >= total_size
			end
			
			# @returns [Boolean] whether the counters can be reported as a complete message. Alias for {#complete?}.
			def reportable?
				complete?
			end
			
			# @returns [Hash] a JSON-friendly representation.
			def as_json(...)
				{
					payload_size: @payload_size,
					framing_size: @framing_size,
					total_size: total_size,
					acknowledged_size: @acknowledged_size,
					finished: @finished,
					complete: complete?,
				}
			end
			
			# @returns [String] a human readable summary.
			def inspect
				"\#<#{self.class} payload=#{@payload_size} framing=#{@framing_size} acknowledged=#{@acknowledged_size} #{complete? ? 'complete' : (@finished ? 'unacknowledged' : 'incomplete')}>"
			end
		end
	end
end