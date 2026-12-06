# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2026, by Samuel Williams.
# Copyright, 2020, by Simon Perepelitsa.
# Copyright, 2024, by Thomas Morgan.
# Copyright, 2025, by Jean Boussier.
# Copyright, 2026, by William T. Nelson.

require "console/logger"

require "async"
require "async/semaphore"

require "set"
require "thread"

module Async
	module Pool
		# A resource pool controller.
		class Controller
			# Create a new resource pool, using the given block to create new resources.
			def self.wrap(**options, &block)
				self.new(block, **options)
			end
			
			# Create a new resource pool.
			#
			# @parameter constructor [Proc] A block which creates a new resource.
			# @parameter limit [Integer | Nil] The maximum number of resources that this pool can have at any given time. If nil, the pool can have an unlimited number of resources.
			# @parameter concurrency [Integer] The maximum number of concurrent tasks that can be creating a new resource. Defaults to 1 to ensure the pool limit is enforced. Higher values may result in more resources being created than the limit under high load.
			# @parameter policy [Policy] The pool policy.
			def initialize(constructor, limit: nil, concurrency: 1, policy: nil, tags: nil)
				@constructor = constructor
				@limit = limit
				
				# This semaphore is used to limit the number of concurrent tasks which are creating new resources.
				@guard = Async::Semaphore.new(concurrency)
				
				@policy = policy
				@gardener = nil
				
				@tags = tags
				
				# All allocated resources. Each resource is tracked by identity, irrespective of any value equality it may define:
				@resources = {}.compare_by_identity
				
				# Resources which may be available to be acquired. Resources are compared by identity and acquired in insertion order. Adding an existing resource preserves its position; a fully utilized resource is removed and reinserted at the end when capacity becomes available again.
				# This set may contain false positives, or resources which were okay but have since entered a state which is unusable.
				@available = Set.new.compare_by_identity
				
				# Resources which have been requested to retire, but still have active users. They are not available for new acquisitions, and will be closed once the last user releases them:
				@retiring = Set.new.compare_by_identity
				
				# Resources which are currently being closed. Used to ensure the physical close is only performed once, even if a final release races with an explicit close request:
				@closing = Set.new.compare_by_identity
				
				# The generation of each resource, i.e. the order in which it was created relative to other resources in this pool:
				@generation = 0
				@generations = {}.compare_by_identity
				
				# Used to signal when a resource has been released:
				@mutex = Thread::Mutex.new
				@condition = Thread::ConditionVariable.new
			end
			
			# @attribute [Proc] The constructor used to create new resources.
			attr :constructor
			
			# @attribute [Integer] The maximum number of resources that this pool can have at any given time.
			attr_accessor :limit
			
			# Generate a human-readable representation of the pool.
			def to_s
				if @resources.empty?
					"\#<#{self.class}(#{usage_string})>"
				else
					"\#<#{self.class}(#{usage_string}) #{availability_summary.join(';')}>"
				end
			end
			
			# Generate a JSON representation of the pool.
			def as_json(...)
				{
					limit: @limit,
					concurrency: @guard.limit,
					usage: @resources.size,
					availability_summary: self.availability_summary,
				}
			end
			
			# Generate a JSON representation of the pool.
			def to_json(...)
				as_json.to_json(...)
			end
			
			# @attribute [Integer] The maximum number of concurrent tasks that can be creating a new resource.
			def concurrency
				@guard.limit
			end
			
			# Set the maximum number of concurrent tasks that can be creating a new resource.
			def concurrency= value
				@guard.limit = value
			end
			
			# @attribute [Policy] The pool policy.
			attr_accessor :policy
			
			# @attribute [Hash(Resource, Integer)] all allocated resources, and their associated usage.
			attr :resources
			
			# @attribute [Array(String)] The name of the pool.
			attr_accessor :tags
			
			# The number of resources in the pool.
			def size
				@resources.size
			end
			
			# Whether the pool has any active resources.
			def active?
				!@resources.empty?
			end
			
			# Whether there are resources which are currently in use.
			def busy?
				@resources.collect do |_, usage|
					return true if usage > 0
				end
				
				return false
			end
			
			# Whether there are available resources, i.e. whether {#acquire} can reuse an existing resource.
			def available?
				@available.any?
			end
			
			# Whether the given resource has been requested to retire, but is still waiting for active users to release it.
			def retiring?(resource)
				@retiring.include?(resource)
			end
			
			# The lifecycle state of a resource.
			#
			# @returns [Symbol] `:active` if the resource can be acquired, `:retiring` if retirement has been requested but active users remain, or `:closed` if the resource is no longer managed by the pool (already closed or never acquired).
			def resource_state(resource)
				if @resources.key?(resource)
					if @retiring.include?(resource)
						:retiring
					else
						:active
					end
				else
					:closed
				end
			end
			
			# The generation of the given resource, i.e. the order in which it was created relative to other resources in this pool. Resources created after a retirement have a higher generation than the resources they replace.
			#
			# @returns [Integer | Nil] The generation of the resource, or nil if the resource is not currently managed by the pool.
			def generation_of(resource)
				@generations[resource]
			end
			
			# Wait until a pool resource has been freed.
			# @deprecated Use {wait_until_free} instead.
			def wait
				@mutex.synchronize do
					@condition.wait(@mutex)
				end
			end
			
			# Wait until the pool is not busy (no resources in use).
			def wait_until_free
				@mutex.synchronize do
					if busy?
						yield self if block_given?
						
						# Wait until the pool is not busy:
						@condition.wait(@mutex) while busy?
					end
				end
			end
			
			# Whether the pool is empty.
			def empty?
				@resources.empty?
			end
			
			# Acquire a resource from the pool. If a block is provided, the resource will be released after the block has been executed.
			def acquire
				resource = wait_for_resource
				
				return resource unless block_given?
				
				begin
					yield resource
				ensure
					release(resource)
				end
			end
			
			# Make the resource resources and let waiting tasks know that there is something resources.
			def release(resource)
				unless usage = decrement_usage(resource)
					return false
				end
				
				if @retiring.include?(resource)
					# The resource is being retired, so it must not be acquired again, but it cannot be closed until all existing users have released it:
					@available.delete(resource)
					
					if usage.zero?
						finalize_retirement(resource)
						resource = nil
						return true
					end
				elsif resource.reusable?
					@available.add(resource)
				else
					# The resource must not be acquired again, but it cannot be retired until all existing users have released it:
					@available.delete(resource)
					
					if usage.zero?
						retire(resource)
						resource = nil
						return true
					end
				end
				
				@mutex.synchronize{@condition.broadcast}
				
				# @policy.released(self, resource)
				
				resource = nil
				return true
			ensure
				retire(resource) if resource
			end
			
			# Drain the pool, closing all resources.
			def drain
				Console.debug(self, "Draining pool...", size: @resources.size)
				
				# Enumerate all existing resources and retire them:
				while resource = acquire_existing_resource
					retire(resource)
				end
			end
			
			# Drain the pool, clear all resources, and stop the gardener.
			def close
				self.drain
				
				@available.clear
				@gardener&.stop
			end
			
			# Retire (and close) all unused resources. If a block is provided, it should implement the desired functionality for unused resources.
			# @parameter retain [Integer] the minimum number of resources to retain.
			# @yields {|resource| ...} Any unused resource.
			def prune(retain = 0)
				unused = []
				
				# This code must not context switch:
				@resources.each do |resource, usage|
					if usage.zero?
						unused << resource
					end
				end
				
				# It's okay for this to context switch:
				unused.each do |resource|
					if block_given?
						yield resource
					else
						retire(resource)
					end
					
					break if @resources.size <= retain
				end
				
				# Update availability list:
				@available.clear
				@resources.each do |resource, usage|
					if usage < resource.concurrency and resource.reusable? and !@retiring.include?(resource)
						@available << resource
					end
				end
				
				return unused.size
			end
			
			# Retire a specific resource.
			def retire(resource)
				Console.debug(self){"Retire #{resource}"}
				
				return false unless @resources.delete(resource)
				
				@retiring.delete(resource)
				@generations.delete(resource)
				
				close_resource(resource)
				
				@mutex.synchronize{@condition.broadcast}
				
				return true
			end
			
			# Request that a specific resource be retired gracefully. The resource is removed from the available set so that no new acquisitions will use it, but it is not closed until the last active user releases it. Existing users continue to use the resource under its original constraints.
			#
			# This request is idempotent: repeated requests, as well as log sampling (e.g. {#to_s}), do not perform any physical action on the resource.
			#
			# @parameter resource [Object] The resource to retire.
			# @returns [Boolean] Whether the retirement request was accepted, i.e. the resource is managed by this pool and was not already retiring.
			def request_retirement(resource)
				usage = @resources[resource]
				return false unless usage
				return false if @retiring.include?(resource)
				
				Console.debug(self){"Request retirement of #{resource}"}
				
				@retiring.add(resource)
				@available.delete(resource)
				
				if usage.zero?
					finalize_retirement(resource)
				end
				
				return true
			end
			
			protected
			
			def start_gardener
				return if @gardener
				
				@gardener = true
				
				Async(transient: true, annotation: "#{self.class} Gardener") do |task|
					@gardener = task
					
					while true
						@policy&.call(self)
						self.wait
					end
				ensure
					@gardener = nil
					self.close
				end
			end
			
			def usage_string
				"#{@resources.size}/#{@limit || '∞'}"
			end
			
			def availability_summary
				@resources.collect do |resource, usage|
					"#{usage}/#{resource.concurrency}#{resource.viable? ? nil : '*'}#{@retiring.include?(resource) ? '!' : nil}/#{resource.count}"
				end
			end
			
			# def usage
			# 	@resources.count{|resource, usage| usage > 0}
			# end
			#
			# def free
			# 	@resources.count{|resource, usage| usage == 0}
			# end
			
			def wait_for_resource
				# If we fail to create a resource (below), we will end up waiting for one to become resources.
				until resource = available_resource
					@mutex.synchronize{@condition.wait(@mutex)}
				end
				# Be careful not to context switch or fail here.
				return resource
			end
			
			# @returns [Object] A new resource in a "used" state.
			def create_resource
				self.start_gardener
				
				# This might return nil, which means creating the resource failed.
				if resource = @constructor.call
					@resources[resource] = 1
					@generations[resource] = (@generation += 1)
					
					# Make the resource available if it can be used multiple times:
					if resource.concurrency > 1
						@available.add(resource)
					end
				end
				
				# @policy.created(self, resource)
				
				return resource
			end
			
			# @returns [Object] An existing resource in a "used" state.
			def available_resource
				resource = nil
				
				@guard.acquire do
					resource = acquire_or_create_resource
				end
				
				return resource
			rescue Exception
				release(resource) if resource
				raise
			end
			
			private
			
			# Complete the retirement of a resource which no longer has any active users: remove it from the pool and close it exactly once.
			def finalize_retirement(resource)
				# If the resource has already been removed (e.g. by a racing {#retire}), the physical close is owned by the other caller:
				return false unless @resources.delete(resource)
				
				@retiring.delete(resource)
				@generations.delete(resource)
				
				close_resource(resource)
				
				@mutex.synchronize{@condition.broadcast}
				
				return true
			end
			
			# Close the resource, ensuring the physical close is only performed once, even if a final release races with an explicit close request. The check-and-set does not yield, so concurrent callers cannot both pass the guard.
			def close_resource(resource)
				claimed = @mutex.synchronize do
					if @closing.include?(resource)
						false
					else
						@closing.add(resource)
						true
					end
				end
				
				return false unless claimed
				
				begin
					resource.close
				ensure
					@closing.delete(resource)
				end
				
				return true
			end
			
			def decrement_usage(resource)
				usage = @resources[resource]
				return unless usage
				
				if usage.zero?
					raise "Trying to reuse unacquired resource: #{resource}!"
				end
				
				return @resources[resource] = usage - 1
			end
			
			# Acquire an existing resource with zero usage.
			# If there are resources that are in use, wait until they are released.
			def acquire_existing_resource
				while @resources.any?
					@resources.each do |resource, usage|
						if usage == 0
							return resource
						end
					end
					@mutex.synchronize{@condition.wait(@mutex)}
				end
				# Only when the pool has been completely drained, return nil:
				return nil
			end
			
			def acquire_or_create_resource
				while resource = @available.first
					if usage = @resources[resource] and usage < resource.concurrency
						if resource.viable?
							usage = (@resources[resource] += 1)
							
							if usage == resource.concurrency
								# The resource is used up to it's limit:
								@available.delete(resource)
							end
							
							return resource
						else
							@available.delete(resource)
							retire(resource) if usage.zero?
						end
					else
						# The resource has been removed already, so skip it and remove it from the availability list.
						@available.delete(resource)
					end
				end
				
				if @limit.nil? or @resources.size < @limit
					Console.debug(self){"No available resources, allocating new one..."}
					
					return create_resource
				end
			end
		end
	end
end
