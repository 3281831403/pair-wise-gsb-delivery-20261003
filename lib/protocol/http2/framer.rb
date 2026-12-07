# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2025, by Samuel Williams.

require_relative "error"
require_relative "frame_registry"

module Protocol
	module HTTP2
		# Default connection "fast-fail" preamble string as defined by the spec.
		CONNECTION_PREFACE = "PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n".freeze
		
		# Handles frame serialization and deserialization for HTTP/2 connections.
		# This class manages the reading and writing of HTTP/2 frames to/from a stream.
		class Framer
			# A diagnostic record for one frame read.
			Read = Struct.new(:type, :parser, :generation, :extension, :frame, :status, :error, :registry, :snapshot, keyword_init: true) do
				def frame_class
					parser
				end
				alias klass frame_class
				alias decoder parser
				
				def parse_version
					generation
				end
				alias version parse_version
				alias registry_generation parse_version
				
				def extension?
					extension
				end
				
				def default?
					!extension?
				end
				
				def success?
					status == :success
				end
				
				def failed?
					status == :failed
				end
				
				def cancelled?
					status == :cancelled
				end
				
				def registry_id
					registry and registry.registry_id
				end
				
				def snapshot_id
					snapshot and snapshot.snapshot_id
				end
			end
			
			# @return [FrameRegistry] The registry used to resolve frame types.
			attr_reader :registry
			
			# @return [Read | Nil] The most recent frame read diagnostic.
			attr_reader :last_read
			
			# Initialize a new framer with a stream and frame definitions.
			# @parameter stream [IO] The underlying stream for frame I/O.
			# @parameter frames [Array] Frame type definitions to use.
			# @parameter extensions [Hash] Extension frame type definitions to use.
			# @parameter registry [FrameRegistry] An existing private registry to use.
			def initialize(stream, definitions = FRAMES, extensions_argument = nil, extensions: nil, registry: nil, frame_registry: nil, frames: nil, base_frames: nil, frame_extensions: nil, extension_frames: nil)
				definitions = frames || base_frames || definitions
				extensions ||= extensions_argument
				extensions ||= frame_extensions || extension_frames
				@stream = stream
				@registry = registry || frame_registry || FrameRegistry.new(definitions, extensions: extensions)
				@diagnostics = []
			end
			
			# @return [FrameRegistry] The registry used to resolve frame types.
			def frame_registry
				@registry
			end
			alias active_registry frame_registry
			alias extension_registry frame_registry
			
			# @return [FrameRegistry::Snapshot] The current immutable registry snapshot.
			def snapshot
				@registry.snapshot
			end
			alias current_snapshot snapshot
			alias active_snapshot snapshot
			
			# @return [Hash(Integer, Class)] The current effective frame definitions.
			def frames
				@registry.frames
			end
			
			# @return [Hash(Integer, Class)] The current extension frame definitions.
			def extensions
				@registry.extensions
			end
			alias extension_table extensions
			alias frame_extensions extensions
			alias extension_frames extensions
			
			# @return [Integer] The active registry generation.
			def generation
				@registry.generation
			end
			alias active_generation generation
			alias parse_version generation
			alias version generation
			alias published_generation generation
			alias current_generation generation
			
			# @return [Integer] The identity of the private registry.
			def registry_id
				@registry.registry_id
			end
			
			# @return [FrameRegistry::Update | Nil] The most recent registry update.
			def last_update
				@registry.last_update
			end
			alias update_diagnostic last_update
			
			def extensions=(extensions)
				@registry.publish(extensions)
			end
			
			def frames=(frames)
				@registry.apply_definitions(frames)
			end
			
			# Publish a new extension table for subsequent frame reads.
			# @returns [FrameRegistry::Snapshot] The newly published snapshot.
			def update_extensions(extensions = nil, **options, &block)
				@registry.publish(extensions, **options, &block)
			end
			alias publish update_extensions
			alias publish_extensions update_extensions
			alias replace_extensions update_extensions
			alias update_frames update_extensions
			alias update update_extensions
			
			# Register one extension decoder for subsequent frame reads.
			def register_extension(type, klass = nil, &block)
				@registry.register(type, klass, &block)
			end
			alias register register_extension
			alias register_frame register_extension
			
			# @return [Array<Read>] The frame read diagnostics.
			def diagnostics
				@diagnostics.dup
			end
			alias read_diagnostics diagnostics
			alias read_history diagnostics
			
			# @return [Read | Nil] The most recent frame read diagnostic.
			def last_frame_diagnostic
				@last_read
			end
			alias last_diagnostic last_frame_diagnostic
			
			# Flush the underlying stream.
			def flush
				@stream.flush
			end
			
			# Close the underlying stream.
			def close
				@stream.close
			end
			
			# Check if the underlying stream is closed.
			# @returns [Boolean] True if the stream is closed.
			def closed?
				@stream.closed?
			end
			
			# Write the HTTP/2 connection preface to the stream.
			def write_connection_preface
				@stream.write(CONNECTION_PREFACE)
			end
			
			# Read and validate the HTTP/2 connection preface from the stream.
			# @raises [HandshakeError] If the preface is invalid.
			def read_connection_preface
				string = @stream.read(CONNECTION_PREFACE.bytesize)
				
				unless string == CONNECTION_PREFACE
					raise HandshakeError, "Invalid connection preface: #{string.inspect}"
				end
				
				return string
			end
			
			# @return [Frame] the frame that has been read from the underlying IO.
			# @raise if the underlying IO fails for some reason.
			def read_frame(maximum_frame_size = MAXIMUM_ALLOWED_FRAME_SIZE)
				# Bind this read to one registry generation before any header bytes are consumed:
				snapshot = @registry.snapshot
				diagnostic = Read.new(generation: snapshot.generation, registry: @registry, snapshot: snapshot, status: :reading)
				
				begin
					# Read the header:
					length, type, flags, stream_id = read_header
					
					# Resolve against the snapshot captured above, not the current registry:
					klass, source = snapshot.lookup(type)
					
					# Allocate the frame:
					frame = klass.new(stream_id, flags, type, length)
					frame.parse_registry = @registry
					frame.parse_snapshot = snapshot
					frame.parse_generation = snapshot.generation
					frame.parse_parser = klass
					frame.parse_extension = source == :extension
					
					diagnostic.type = type
					diagnostic.parser = klass
					diagnostic.extension = source == :extension
					
					# Read the payload:
					frame.read(@stream, maximum_frame_size)
					
					diagnostic.frame = frame
					diagnostic.status = :success
					
					return frame
				rescue => error
					diagnostic.status = :failed
					diagnostic.error = error
					raise
				ensure
					@last_read = diagnostic
					@diagnostics << diagnostic
				end
			end
			
			# Write a frame to the underlying IO.
			# After writing one or more frames, you should call flush to ensure the frames are sent to the remote peer.
			# @parameter frame [Frame] the frame to write.
			def write_frame(frame)
				# Console.debug(self, name: "write") {frame.inspect}
				
				frame.write(@stream)
				
				return frame
			end
			
			# Read a frame header from the stream.
			# @returns [Array] Parsed frame header components: length, type, flags, stream_id.
			# @raises [EOFError] If the header cannot be read completely.
			def read_header
				if buffer = @stream.read(9)
					if buffer.bytesize == 9
						return Frame.parse_header(buffer)
					end
				end
				
				raise EOFError, "Could not read frame header!"
			end
		end
	end
end
