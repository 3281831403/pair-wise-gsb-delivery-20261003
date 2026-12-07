# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

module Async
	module Pool
		# Represents a single uninterrupted period during which a resource is idle
		# (allocated to the pool but not acquired by anyone).
		#
		# Every time a resource is returned to the pool a new, distinct idle period
		# begins. A pruning decision captured against an earlier period can therefore
		# be recognised as stale once the resource has been borrowed and returned
		# again, even though it is currently idle and its usage is back to zero.
		class IdlePeriod
			# Construct a new idle period.
			#
			# @parameter resource [Object] The resource which became idle.
			# @parameter sequence [Integer] A monotonically increasing number, unique per idle period of the given resource.
			# @parameter since [Numeric] The monotonic time at which the idle period began.
			def initialize(resource, sequence, since = self.class.clock_time)
				@resource = resource
				@sequence = sequence
				@since = since
			end
			
			# @attribute [Object] The resource which became idle.
			attr :resource
			
			# @attribute [Integer] The sequence number of this idle period.
			attr :sequence
			
			# @attribute [Numeric] The monotonic time at which the idle period began.
			attr :since
			
			# The time which has elapsed since this idle period began.
			#
			# @returns [Numeric]
			def elapsed(now = self.class.clock_time)
				now - @since
			end
			
			# Whether this idle period is the one the resource is currently in.
			#
			# @parameter other [IdlePeriod] another idle period for the same resource.
			# @returns [Boolean]
			def current?(other)
				other.is_a?(self.class) &&
					other.resource.equal?(@resource) &&
					other.sequence == @sequence
			end
			
			# Read the monotonic clock used to measure idle duration.
			#
			# @returns [Numeric]
			def self.clock_time
				Process.clock_gettime(Process::CLOCK_MONOTONIC)
			end
		end
	end
end
