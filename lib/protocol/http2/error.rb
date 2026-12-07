# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2026, by Samuel Williams.

require "protocol/http/error"

module Protocol
	module HTTP2
		# Status codes as defined by <https://tools.ietf.org/html/rfc7540#section-7>.
		class Error < HTTP::Error
			# The associated condition is not a result of an error.  For example, a GOAWAY might include this code to indicate graceful shutdown of a connection.
			NO_ERROR = 0x0
			
			# The endpoint detected an unspecific protocol error.  This error is for use when a more specific error code is not available.
			PROTOCOL_ERROR = 0x1
			
			# The endpoint encountered an unexpected internal error.
			INTERNAL_ERROR = 0x2
			
			# The endpoint detected that its peer violated the flow-control protocol.
			FLOW_CONTROL_ERROR = 0x3
			
			# The endpoint sent a SETTINGS frame but did not receive a response in a timely manner.
			SETTINGS_TIMEOUT = 0x4
			
			# The endpoint received a frame after a stream was half-closed.
			STREAM_CLOSED = 0x5
			
			# The endpoint received a frame with an invalid size.
			FRAME_SIZE_ERROR = 0x6
			
			# The endpoint refused the stream prior to performing any application processing.
			REFUSED_STREAM = 0x7
			
			# Used by the endpoint to indicate that the stream is no longer needed.
			CANCEL = 0x8
			
			# The endpoint is unable to maintain the header compression context for the connection.
			COMPRESSION_ERROR = 0x9
			
			# The connection established in response to a CONNECT request was reset or abnormally closed.
			CONNECT_ERROR = 0xA
			
			# The endpoint detected that its peer is exhibiting a behavior that might be generating excessive load.
			ENHANCE_YOUR_CALM = 0xB
			
			# The underlying transport has properties that do not meet minimum security requirements.
			INADEQUATE_SECURITY = 0xC
			
			# The endpoint requires that HTTP/1.1 be used instead of HTTP/2.
			HTTP_1_1_REQUIRED = 0xD
			
			MESSAGES = {
				NO_ERROR => "No error.",
				PROTOCOL_ERROR => "Protocol error!",
				INTERNAL_ERROR => "Internal error!",
				FLOW_CONTROL_ERROR => "Flow control error!",
				SETTINGS_TIMEOUT => "Settings timeout!",
				STREAM_CLOSED => "Stream closed!",
				FRAME_SIZE_ERROR => "Frame size error!",
				REFUSED_STREAM => "Stream refused.",
				CANCEL => "Stream cancelled.",
				COMPRESSION_ERROR => "Compression error!",
				CONNECT_ERROR => "Connect error!",
				ENHANCE_YOUR_CALM => "Enhance your calm!",
				INADEQUATE_SECURITY => "Inadequate security!",
				HTTP_1_1_REQUIRED => "HTTP/1.1 required.",
			}
			
			# Get the message for a given HTTP/2 error code.
			# @parameter code [Integer] The HTTP/2 error code.
			# @returns [String] The error message.
			def self.message_for(code)
				return MESSAGES.fetch(code) do
					# Unknown error codes are allowed by the protocol, but don't have a static message.
					"Unknown code: #{code}!"
				end
			end
		end
		
		# Raised if connection header is missing or invalid indicating that
		# this is an invalid HTTP 2.0 request - no frames are emitted and the
		# connection must be aborted.
		class HandshakeError < Error
		end
		
		# Raised by stream or connection handlers, results in GOAWAY frame
		# which signals termination of the current connection. You *cannot*
		# recover from this exception, or any exceptions subclassed from it.
		class ProtocolError < Error
			# Build a protocol error for a given HTTP/2 error code.
			# @parameter code [Integer] The HTTP/2 error code.
			# @returns [ProtocolError] The protocol error.
			def self.for(code)
				return self.new(Error.message_for(code), code)
			end
			
			# Initialize a protocol error with message and error code.
			# @parameter message [String] The error message.
			# @parameter code [Integer] The HTTP/2 error code.
			def initialize(message, code = PROTOCOL_ERROR)
				super(message)
				
				@code = code
			end
			
			attr :code
		end
		
		# Represents an error specific to stream operations.
		class StreamError < ProtocolError
		end
		
		# Represents an error for operations on closed streams.
		class StreamClosed < StreamError
			# Initialize a stream closed error.
			# @parameter message [String] The error message.
			def initialize(message)
				super message, STREAM_CLOSED
			end
		end
		
		# Represents a GOAWAY-related protocol error.
		class GoawayError < ProtocolError
		end
		
		# When the frame payload does not match expectations.
		class FrameSizeError < ProtocolError
			# Initialize a frame size error.
			# @parameter message [String] The error message.
			def initialize(message)
				super message, FRAME_SIZE_ERROR
			end
		end
		
		# Represents a header processing error.
		class HeaderError < StreamClosed
			# Initialize a header error.
			# @parameter message [String] The error message.
			def initialize(message)
				super(message)
			end
		end
		
		# Raised on invalid flow control frame or command.
		class FlowControlError < ProtocolError
			# Initialize a flow control error.
			# @parameter message [String] The error message.
			def initialize(message)
				super message, FLOW_CONTROL_ERROR
			end
		end

		# Raised when a SETTINGS_INITIAL_WINDOW_SIZE change cannot be applied to every
		# active stream. The settings are not committed and no acknowledgement is sent,
		# while the streams which were already adjusted remain adjusted, so that the
		# caller can inspect exactly which streams were affected before recovering or
		# terminating the connection.
		class SettingsApplicationError < FlowControlError
			# Initialize a settings application error.
			# @parameter message [String] The error message.
			# @parameter applied [Array(Stream)] The streams whose window was adjusted before the failure.
			# @parameter failed [Stream | Nil] The stream whose window rejected the change, if any.
			# @parameter cause [Exception | Nil] The underlying error raised by the rejecting stream.
			def initialize(message, applied: [], failed: nil, cause: nil)
				super(message)

				@applied = applied
				@failed = failed
				@cause = cause
			end

			# The streams whose flow-control window was successfully adjusted.
			attr :applied

			# The stream whose flow-control window rejected the new capacity.
			attr :failed

			# The underlying error raised by the rejecting stream, if available.
			attr :cause
		end
	end
end
