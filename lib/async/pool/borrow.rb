# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "thread"

module Async
	module Pool
		# Represents one independently returnable use of a pooled resource.
		#
		# A resource may be borrowed more than once when its concurrency is greater than one. Each borrow has its own identity and can only be returned successfully once. Releasing the same borrow again is a harmless duplicate and does not affect any other borrow of the same resource.
		class Borrow
			# A report describing the outcome of a return operation.
			class Report
				def initialize(borrow:, action:)
					@borrow = borrow
					@action = action
				end
				
				# @attribute [Borrow] The borrow this report belongs to.
				attr :borrow
				
				# @attribute [Symbol] The action which produced this report, either `:released`, `:duplicate`, or `:stale`.
				attr :action
				
				# @attribute [Symbol] The action which produced this report.
				alias state action
				
				# @attribute [Integer] The unique identity of the borrow.
				def id
					@borrow.id
				end
				
				# @attribute [Object] The underlying resource.
				def resource
					@borrow.resource
				end
				
				# Whether the borrow has been released.
				def released?
					@action != :error
				end
				
				# Whether this action was the first successful return of the borrow.
				def accepted?
					@action == :released
				end
				
				# Whether this action actually changed the resource usage count.
				def handled?
					accepted?
				end
				
				# Whether this action actually returned the borrow.
				alias processed? accepted?
				
				# Whether this action was a duplicate return.
				def duplicate?
					@action == :duplicate
				end
				
				# Whether the borrow had already been returned before this action.
				def already_released?
					duplicate?
				end
				
				# Whether an earlier cleanup already returned the borrow.
				alias already_processed? duplicate?
				
				# Whether the underlying resource was no longer tracked by the pool.
				def stale?
					@action == :stale
				end
				
				def to_h
					{
						id: id,
						resource: resource,
						action: action,
						released: released?,
						duplicate: duplicate?,
					}
				end
			end
			
			def initialize(pool, resource, id)
				@pool = pool
				@resource = resource
				@id = id
				@released = false
				@report = nil
				@mutex = Thread::Mutex.new
			end
			
			# @attribute [Object] The underlying pooled resource.
			attr :resource
			
			# @attribute [Integer] The unique identity of this borrow.
			attr :id
			
			# @attribute [Integer] The unique identity of this borrow.
			alias identity id
			
			# @attribute [Integer] The unique identity of this borrow.
			alias lease_id id
			
			# @attribute [Integer] The unique identity of this borrow.
			alias token id
			
			# @attribute [Integer] The unique identity of this borrow.
			alias handle id
			
			# @attribute [Object] The resource being borrowed.
			alias connection resource
			
			# @attribute [Object] The resource being borrowed.
			alias value resource
			
			# Whether this borrow has been returned.
			def released?
				@mutex.synchronize{@released}
			end
			
			# Whether this borrow has been returned.
			alias returned? released?
			
			# Whether this borrow is still outstanding.
			def active?
				!released?
			end
			
			# @attribute [Report | Nil] The report for the most recent return action.
			def report
				@mutex.synchronize{@report}
			end
			
			# @attribute [Report | Nil] The report for the most recent return action.
			alias release_report report
			
			# @attribute [Report | Nil] The report for the most recent return action.
			alias return_report report
			
			# Return this borrow to the pool.
			#
			# Only the first call updates the pool. Subsequent calls are harmless and return `false`.
			#
			# @returns [Boolean] whether this call returned the borrow.
			def release
				@mutex.synchronize do
					if @released
						@report = Report.new(borrow: self, action: :duplicate)
						return false
					end
					
					# Claim the return before touching the pool. This prevents a concurrent or repeated cleanup from decrementing the same borrow twice:
					@released = true
				end
				
				begin
					result = @pool.release(@resource)
				rescue Exception
					@mutex.synchronize{@report = Report.new(borrow: self, action: :error)}
					raise
				else
					@mutex.synchronize do
						@report = Report.new(borrow: self, action: result ? :released : :stale)
					end
					
					return result
				end
			end
			
			# Return this borrow to the pool, returning a detailed report.
			def release!
				release
				report
			end
			
			# Return this borrow to the pool, returning a detailed report.
			alias return! release!
			
			# Return this borrow to the pool.
			alias return release
			
			# Return this borrow to the pool.
			alias checkin release
			
			# Return this borrow to the pool.
			alias dispose release
			
			# Return this borrow to the pool without closing the underlying resource.
			alias close release
			
			# @attribute [Object] The underlying pooled resource.
			def to_resource
				@resource
			end
			
			# Delegate resource-specific methods to the underlying resource.
			def method_missing(name, ...)
				if @resource.respond_to?(name)
					@resource.public_send(name, ...)
				else
					super
				end
			end
			
			def respond_to_missing?(name, include_private = false)
				@resource.respond_to?(name, include_private) || super
			end
		end
		
		# A borrow is also commonly referred to as a lease.
		Lease = Borrow
		
		# A report describing a return operation.
		Release = Borrow::Report
	end
end
