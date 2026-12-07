# frozen_string_literal: true

require_relative "error"

require_relative "data_frame"
require_relative "headers_frame"
require_relative "reset_stream_frame"
require_relative "settings_frame"
require_relative "push_promise_frame"
require_relative "ping_frame"
require_relative "goaway_frame"
require_relative "window_update_frame"
require_relative "continuation_frame"
require_relative "priority_update_frame"

module Protocol
	module HTTP2
		# HTTP/2 frame type mapping as defined by the spec.
		FRAMES = [
			DataFrame,
			HeadersFrame,
			nil, # PriorityFrame is deprecated and ignored, instead consider using PriorityUpdateFrame instead.
			ResetStreamFrame,
			SettingsFrame,
			PushPromiseFrame,
			PingFrame,
			GoawayFrame,
			WindowUpdateFrame,
			ContinuationFrame,
			nil,
			nil,
			nil,
			nil,
			nil,
			nil,
			PriorityUpdateFrame,
		].freeze
		
		# A versioned mapping from HTTP/2 frame types to frame classes and extension decoders.
		#
		# A registry owns its generations. Readers capture a {Snapshot} and use it for the
		# complete lifetime of a frame, while {publish} atomically makes a new generation
		# available to subsequent reads.
		class FrameRegistry
			# An immutable view of the registry at one point in time.
			class Snapshot
				# @return [Integer] The generation this snapshot was published at.
				attr_reader :generation
				alias version generation
				alias parse_version generation
				alias active_generation generation
				alias published_generation generation
				alias current_generation generation
				
				# @return [Hash(Integer, Class)] The default frame definitions.
				attr_reader :base_frames
				
				# @return [Hash(Integer, Class)] The extension frame definitions.
				attr_reader :extensions
				
				# @return [Hash(Integer, Class)] The effective frame definitions.
				attr_reader :frames
				
				def initialize(registry, generation, base_frames, extensions)
					@registry = registry
					@generation = generation
					@base_frames = base_frames.dup.freeze
					@extensions = extensions.dup.freeze
					@frames = @base_frames.merge(@extensions).freeze
				end
				
				# The registry that produced this snapshot.
				attr_reader :registry
				
				# @return [Integer] The identity of the registry that produced this snapshot.
				def registry_id
					@registry.registry_id
				end
				
				# @return [Integer] The identity of this snapshot.
				def snapshot_id
					object_id
				end
				
				# Look up the frame class and its source for a frame type.
				#
				# @parameter type [Integer] The HTTP/2 frame type.
				# @returns [Array(Class, Symbol)] The frame class (or nil) and one of `:base`, `:extension`, or `:generic`.
				def lookup(type)
					if klass = @base_frames[type]
						[klass, :base]
					elsif klass = @extensions[type]
						[klass, :extension]
					else
						[Frame, :generic]
					end
				end
				
				# @returns [Class] The frame class selected for the given type.
				def resolve(type)
					lookup(type).first
				end
				alias [] resolve
				
				# Whether this snapshot has an extension definition for the given type.
				def extension?(type)
					@extensions.key?(type)
				end
				
				# Whether this snapshot uses the default definition for the given type.
				def default?(type)
					@base_frames.key?(type)
				end
				
				def inspect
					"\#<#{self.class} generation=#{@generation} base=#{@base_frames.size} extensions=#{@extensions.size}>"
				end
			end
			
			# Details about a failed or cancelled update.
			Update = Struct.new(:generation, :status, :error, :extensions, keyword_init: true) do
				def failed?
					status == :failed
				end
				
				def cancelled?
					status == :cancelled
				end
				
				def success?
					status == :success
				end
			end
			
			# @return [Integer] The current generation.
			attr_reader :generation
			alias version generation
			alias active_generation generation
			alias published_generation generation
			alias current_generation generation
			
			# @return [Update | Nil] The most recent update attempt.
			attr_reader :last_update
			
			def initialize(frames = nil, extensions_argument = nil, extensions: nil, base_frames: nil, frame_extensions: nil, extension_frames: nil)
				frames ||= base_frames
				extensions ||= extensions_argument
				extensions ||= frame_extensions || extension_frames
				@default_frames = normalize_frames(default_frames())
				@base_frames = @default_frames.dup
				@extensions = {}
				
				@generation = 0
				@mutex = Mutex.new
				@last_update = nil
				
				load_definitions(frames) if frames
				if extensions
					@extensions = @extensions.merge(normalize_extensions(extensions)).freeze
				end
				
				@snapshot = Snapshot.new(self, @generation, @base_frames, @extensions)
			end
			
			# @return [Snapshot] The current, immutable registry snapshot.
			def snapshot
				@mutex.synchronize{@snapshot}
			end
			alias current snapshot
			alias active snapshot
			
			# @return [Hash(Integer, Class)] The current extension definitions.
			def extensions
				snapshot.extensions
			end
			alias extension_table extensions
			alias frame_extensions extensions
			
			# @return [Hash(Integer, Class)] The current effective frame definitions.
			def frames
				snapshot.frames
			end
			
			# @return [Integer] An identity for this registry, useful in diagnostics.
			def registry_id
				object_id
			end
			alias id registry_id
			
			# Publish a new extension table. The update is atomic: readers either see the
			# previous snapshot or the new one, never a partially applied table.
			#
			# @parameter extensions [Hash(Integer, Class)] The complete extension table.
			# @yields {|extensions| ...} The current extension table, if a block is given.
			# @returns [Snapshot] The snapshot that is current after the update.
			def publish(extensions = nil, **options)
				if options.key?(:extensions)
					extensions = options[:extensions]
				elsif options.key?(:frames)
					extensions = options[:frames]
				elsif extensions.nil? and options.any? and options.keys.none?{|key| key.is_a?(Symbol)}
					extensions = options
				elsif options.any?
					raise ArgumentError, "Unsupported update options: #{options.keys.inspect}"
				end
				
				if block_given?
					begin
						catch(:cancel) do
							catch(:abort) do
								candidate = yield(self.extensions)
								return publish_extensions(candidate) if candidate
								return cancel_update(extensions)
							end
							
							return cancel_update(extensions)
						end
					rescue => error
						@last_update = Update.new(generation: @generation, status: :failed, error: error, extensions: extensions)
						raise
					end
					
					return cancel_update(extensions)
				end
				
				publish_extensions(extensions || {})
			end
			alias update publish
			alias replace publish
			
			# Register or replace one extension decoder.
			#
			# @parameter type [Integer] The frame type.
			# @parameter klass [Class] The frame class or decoder.
			# @returns [Snapshot] The snapshot that is current after the update.
			def register(type, klass = nil, &block)
				klass ||= block
				extensions = self.extensions.merge(type => klass)
				publish(extensions)
			end
			alias register_extension register
			
			# Remove an extension decoder.
			#
			# @parameter type [Integer] The frame type.
			# @returns [Snapshot] The snapshot that is current after the update.
			def unregister(type)
				extensions = self.extensions.dup
				extensions.delete(type)
				publish(extensions)
			end
			
			# Publish a frame definition table, treating known standard types as explicit
			# overrides and unknown types as extensions. This preserves compatibility with
			# the existing `Framer.new(stream, frames)` interface.
			def apply_definitions(definitions)
				base_frames, extensions = split_definitions(definitions)
				
				@mutex.synchronize do
					generation = @generation + 1
					snapshot = Snapshot.new(self, generation, base_frames, extensions)
					
					@generation = generation
					@base_frames = base_frames
					@extensions = extensions
					@snapshot = snapshot
					@last_update = Update.new(generation: @generation, status: :success, extensions: @extensions)
					@snapshot
				end
			rescue => error
				@last_update = Update.new(generation: @generation, status: :failed, error: error, extensions: definitions)
				raise
			end
			
			private
			
			def default_frames
				defined?(FRAMES) ? FRAMES : []
			end
			
			def normalize_frames(frames)
				case frames
				when Array
					frames.each_with_index.each_with_object({}) do |(klass, type), result|
						result[type] = klass unless klass.nil?
					end
				when Hash
					frames.each_with_object({}) do |(type, klass), result|
						result[type] = klass unless klass.nil?
					end
				else
					raise ArgumentError, "Unsupported frame definitions: #{frames.inspect}"
				end
			end
			
			def publish_extensions(extensions)
				candidate = normalize_extensions(extensions)
				
				@mutex.synchronize do
					generation = @generation + 1
					snapshot = Snapshot.new(self, generation, @base_frames, candidate)
					
					@generation = generation
					@extensions = candidate
					@snapshot = snapshot
					@last_update = Update.new(generation: @generation, status: :success, extensions: @extensions)
					@snapshot
				end
			rescue => error
				@last_update = Update.new(generation: @generation, status: :failed, error: error, extensions: extensions)
				raise
			end
			
			def normalize_extensions(extensions)
				unless extensions.respond_to?(:each)
					raise ArgumentError, "Extensions must be a mapping of frame type to frame class!"
				end
				
				extensions.each_with_object({}) do |(type, klass), result|
					next if klass.nil?
					
					unless type.is_a?(Integer) and type >= 0 and type <= 0xff
						raise ArgumentError, "Invalid extension frame type: #{type.inspect}!"
					end
					
					unless klass.respond_to?(:new)
						raise ArgumentError, "Invalid extension frame class: #{klass.inspect}!"
					end
					
					# Extension updates must not replace a known protocol frame:
					next if @default_frames.key?(type)
					
					result[type] = klass
				end.freeze
			end
			
			def cancel_update(extensions)
				@last_update = Update.new(generation: @generation, status: :cancelled, extensions: extensions)
				snapshot
			end
			
			def load_definitions(definitions)
				@base_frames, @extensions = split_definitions(definitions)
				@snapshot = Snapshot.new(self, @generation, @base_frames, @extensions)
			end
			
			def split_definitions(definitions)
				base_frames = @base_frames.dup
				extensions = @extensions.dup
				
				if definitions.is_a?(Array)
					definitions.each_with_index do |klass, type|
						if klass.nil?
							if @default_frames.key?(type)
								base_frames.delete(type)
							else
								extensions.delete(type)
							end
						elsif @default_frames.key?(type)
							base_frames[type] = klass
						else
							extensions[type] = klass
						end
					end
				elsif definitions.respond_to?(:each)
					definitions.each do |type, klass|
						if klass.nil?
							base_frames.delete(type)
							extensions.delete(type)
						elsif @default_frames.key?(type)
							base_frames[type] = klass
						else
							extensions[type] = klass
						end
					end
				else
					raise ArgumentError, "Unsupported frame definitions: #{definitions.inspect}"
				end
				
				[base_frames, extensions]
			end
		end
	end
end
