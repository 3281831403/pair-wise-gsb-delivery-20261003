# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2024, by Samuel Williams.

require "console/logger"

require "async/notification"
require "async/semaphore"

module Async
	module Pool
		# The basic interface required by a pool resource.
		class Resource
			# Constructs a resource.
			def self.call
				self.new
			end
			
			# Create a new resource.
			#
			# @parameter concurrency [Integer] The concurrency of this resource.
			def initialize(concurrency = 1)
				@concurrency = concurrency
				@closed = false
				@count = 0
			end
			
			# @attr [Integer] The concurrency of this resource, 1 (singleplex) or more (multiplex).
			attr :concurrency

			# Whether this resource supports multiple concurrent streams.
			#
			# A multiplex resource can be acquired by more than one task at a time
			# (up to its {#concurrency} limit), while a singleplex resource can only
			# serve one task at a time. Override this if the ability to multiplex is
			# not simply derived from {#concurrency}.
			#
			# @return [Boolean] whether the resource can handle parallel streams.
			def multiplex?
				@concurrency > 1
			end

			# Whether this resource satisfies the given capability requirement.
			#
			# A request without a requirement (the legacy entry point) can use any
			# resource. A multiplex request only matches a multiplex resource, while
			# a singleplex request matches every resource because a multiplex
			# resource is also capable of ordinary, one-at-a-time read/write use.
			#
			# @parameter requirement [Controller::Requirement | Nil] the capability requested at acquisition time.
			# @return [Boolean] whether the resource is suitable for the requirement.
			def supports?(requirement)
				return true if requirement.nil?

				if requirement.multiplex?
					self.multiplex?
				else
					true
				end
			end
			
			# @attr [Integer] The number of times this resource has been used.
			attr :count
			
			# Whether this resource can be acquired.
			# @return [Boolean] whether the resource can actually be used.
			def viable?
				!@closed
			end
			
			# Whether the resource has been closed by the user.
			# @return [Boolean] whether the resource has been closed or has failed.
			def closed?
				@closed
			end
			
			# Close the resource explicitly, e.g. the pool is being closed.
			def close
				@closed = true
			end
			
			# Whether this resource can be reused. Used when releasing resources back into the pool.
			def reusable?
				!@closed
			end
		end
	end
end
