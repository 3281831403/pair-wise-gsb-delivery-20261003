# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

module Protocol
	module HTTP1
		class Connection
			# An optional observer for the response receiving path of a connection.
			#
			# An observer distinguishes three points of view of a single response:
			#
			# - the *declared* body length, taken from the framing headers (e.g. `content-length`),
			# - the body bytes actually *read by the application* through the response body, and
			# - the point at which the response was actually *completed* on the receive side.
			#
			# This is particularly useful when testing connection reuse: a `HEAD` response still
			# reports its declared length, but completes at the end of its headers without
			# consuming any body bytes, and bytes buffered by the stream for the next response
			# must never be attributed to the previous one.
			#
			# Every callback is optional: subclass this class (or implement the same interface)
			# and override only the events you are interested in.
			class Observer
				# The final response headers have been received, including any declared body length.
				#
				# This is invoked once per final (non-interim) response. Interim (1xx) responses
				# are reported separately via {#interim_response}.
				#
				# @parameter version [String] the HTTP version of the response.
				# @parameter status [Integer] the final status code of the response.
				# @parameter reason [String | Nil] the reason phrase of the response.
				# @parameter headers [Protocol::HTTP::Headers] the response headers.
				# @parameter declared_length [Integer | Nil] the body length declared by the framing headers, or `nil` if no length was declared.
				def response(version, status, reason, headers, declared_length)
				end
				
				# An interim (1xx, excluding 101) response has been received.
				#
				# Interim responses never carry a body and do not end the response: the final
				# response will be reported separately via {#response}.
				#
				# @parameter version [String] the HTTP version of the interim response.
				# @parameter status [Integer] the interim status code of the response.
				# @parameter reason [String | Nil] the reason phrase of the response.
				# @parameter headers [Protocol::HTTP::Headers] the interim response headers.
				def interim_response(version, status, reason, headers)
				end
				
				# A chunk of the response body was read by the application.
				#
				# Only bytes handed to the application through the body are reported; bytes that
				# the underlying stream may have buffered ahead for the next response are never
				# counted.
				#
				# @parameter chunk [String] the chunk of body data read by the application.
				def body_read(chunk)
				end
				
				# The response body has been fully read by the application.
				#
				# For a fixed length or chunked body, this means the complete body was consumed.
				# For a `HEAD` response, or any response without a body, the response completes
				# at the end of its headers and this is invoked immediately after {#response}.
				#
				# @parameter bytes_read [Integer] the total number of body bytes read by the application.
				def body_complete(bytes_read)
				end
				
				# The response body was closed (abandoned) before it was fully read.
				#
				# A fixed length body whose declared bytes were not all consumed is reported as
				# abandoned, never as complete. The remainder of the framing is discarded and the
				# connection can no longer be safely reused.
				#
				# @parameter bytes_read [Integer] the number of body bytes read by the application before closing.
				# @parameter error [Exception | Nil] the error that caused the body to close, if any.
				def body_abandoned(bytes_read, error)
				end
			end
		end
	end
end
