# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "protocol/http/body/wrapper"

module Protocol
	module HTTP1
		class Connection
			# Wraps a streaming response body so that an {Observer} only sees the bytes the
			# application actually reads, and so that completion and abandonment can be told
			# apart.
			#
			# All normal {Protocol::HTTP::Body::Readable} behavior is delegated to the wrapped
			# body; the observer is purely additive.
			class ObservedBody < Protocol::HTTP::Body::Wrapper
				# Initialize the observed body.
				#
				# @parameter body [Protocol::HTTP::Body::Readable] the streaming response body to wrap.
				# @parameter observer [Observer] the observer to notify.
				def initialize(body, observer)
					super(body)
					
					@observer = observer
					@bytes_read = 0
					@finished = false
				end
				
				# @attribute [Integer] the number of body bytes read by the application so far.
				attr :bytes_read
				
				# Read a chunk of the body and report it to the observer.
				#
				# If the wrapped body raises before it is finished, the response is reported as
				# abandoned with the bytes read so far, and the error is re-raised.
				#
				# @returns [String | Nil] the next chunk of body data, or `nil` when the body is finished.
				def read
					if chunk = super
						@bytes_read += chunk.bytesize
						@observer.body_read(chunk)

						return chunk
					end

					# `nil` marks the natural end of the body, which is the real completion point:
					unless @finished
						@finished = true
						@observer.body_complete(@bytes_read)
					end

					return nil
				rescue => error
					# A failure before the natural end of the body is an abandonment, never a completion:
					unless @finished
						@finished = true
						@observer.body_abandoned(@bytes_read, error)
					end

					raise
				end
				
				# Close the body, reporting abandonment if it was not fully read.
				#
				# @parameter error [Exception | Nil] the error that caused the body to close, if any.
				def close(error = nil)
					unless @finished
						@finished = true
						@observer.body_abandoned(@bytes_read, error)
					end
					
					super
				end
			end
		end
	end
end
