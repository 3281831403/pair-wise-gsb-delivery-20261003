# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2026, by Samuel Williams.

require "protocol/http/error"

module Protocol
	module HTTP1
		# The base class for all HTTP/1.x errors.
		class Error < HTTP::Error
		end
		
		# The protocol was violated in some way, e.g. trying to write a request while reading a response.
		class ProtocolError < Error
		end
		
		# The request line was too long.
		class LineLengthError < Error
		end
		
		# The request was not able to be parsed correctly, or failed some kind of validation.
		class BadRequest < Error
			include Protocol::HTTP::BadRequest
		end
		
		# A header name or value was invalid, e.g. contains invalid characters.
		class BadHeader < BadRequest
		end
		
		# Indicates that the request is invalid for some reason, e.g. syntax error, invalid headers, etc.
		class InvalidRequest < BadRequest
		end
		
		# The specified content length and the given content's length do not match.
		class ContentLengthError < Error
		end

		# The body could not be drained within the given constraints, e.g. a time budget, so the connection cannot be reused.
		class DrainError < Error
			# @parameter message [String] the reason the body could not be drained.
			# @parameter length [Integer] the total length of the body.
			# @parameter remaining [Integer] the number of bytes that were not drained.
			def initialize(message, length:, remaining:)
				@length = length
				@remaining = remaining

				super("#{message} (drained #{length - remaining} of #{length} bytes, #{remaining} remaining)")
			end

			# @attribute [Integer] the total length of the body.
			attr :length

			# @attribute [Integer] the number of bytes that were not drained.
			attr :remaining

			# @returns [Integer] the number of bytes that were drained.
			def drained
				@length - @remaining
			end
		end
	end
end
