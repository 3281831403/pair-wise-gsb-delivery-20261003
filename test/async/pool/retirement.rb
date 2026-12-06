# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "nonblocking_resource"
require "sus/fixtures/async/reactor_context"

# A resource which records physical close operations:
class RecordedResource < Async::Pool::Resource
	def initialize(concurrency = 1)
		super
		@close_count = 0
	end
	
	# The number of times the resource has been physically closed:
	attr :close_count
	
	def close
		@close_count += 1
		super
	end
end

# A resource whose close yields (simulating async IO like sending GOAWAY),
# while recording physical closes:
class SlowRecordedResource < RecordedResource
	def close
		Async::Task.current.yield
		super
	end
end

describe Async::Pool::Controller do
	include Sus::Fixtures::Async::ReactorContext
	
	let(:constructor) {lambda{RecordedResource.new}}
	let(:pool) {subject.new(constructor)}
	
	with "#request_retirement" do
		it "transitions through active, retiring and closed states" do
			resource = pool.acquire
			
			expect(pool.resource_state(resource)).to be == :active
			expect(pool).not.to be(:retiring?, resource)
			
			expect(pool.request_retirement(resource)).to be == true
			
			# The resource is not closed while it still has active users:
			expect(pool.resource_state(resource)).to be == :retiring
			expect(pool).to be(:retiring?, resource)
			expect(resource.close_count).to be == 0
			
			# Repeated requests and log sampling do not perform physical actions:
			expect(pool.request_retirement(resource)).to be == false
			pool.to_s
			pool.as_json
			expect(resource.close_count).to be == 0
			
			pool.release(resource)
			
			expect(pool.resource_state(resource)).to be == :closed
			expect(resource.close_count).to be == 1
			
			# Retirement of an unknown resource is rejected:
			expect(pool.request_retirement(resource)).to be == false
			expect(resource.close_count).to be == 1
		end
		
		it "retires an idle resource immediately" do
			resource = pool.acquire
			pool.release(resource)
			
			expect(pool.request_retirement(resource)).to be == true
			
			expect(resource.close_count).to be == 1
			expect(pool.resource_state(resource)).to be == :closed
			expect(pool).not.to be(:active?)
		end
		
		it "does not hand a retiring multiplexed resource to new borrowers" do
			constructor = lambda{RecordedResource.new(2)}
			pool = subject.new(constructor)
			
			first = pool.acquire
			expect(pool.generation_of(first)).to be == 1
			
			expect(pool.request_retirement(first)).to be == true
			
			# A new borrower does not get the retiring resource:
			second = pool.acquire
			expect(second).not.to be_equal(first)
			expect(pool.generation_of(second)).to be == 2
			
			# The existing user keeps reading under the original constraints:
			expect(first).to be(:viable?)
			expect(first.close_count).to be == 0
			
			# The last real user releases, and the resource is closed exactly once:
			pool.release(first)
			expect(first.close_count).to be == 1
			expect(pool.resource_state(first)).to be == :closed
			
			# The other connection continues to be used:
			expect(pool.resource_state(second)).to be == :active
			pool.release(second)
			
			expect(pool.available.to_a).to be == [second]
		end
		
		it "distinguishes waiting for capacity from retirement when at the limit" do
			constructor = lambda{RecordedResource.new(2)}
			pool = subject.new(constructor, limit: 1)
			
			first = pool.acquire
			expect(pool.request_retirement(first)).to be == true
			
			state = :waiting
			acquired = nil
			acquire_task = Async do
				acquired = pool.acquire
				state = :acquired
			end
			
			# The pool is at its limit, so the new borrower waits; the reason is
			# distinguishable from plain resource contention:
			expect(state).to be == :waiting
			expect(pool.resource_state(first)).to be == :retiring
			
			pool.release(first)
			acquire_task.wait
			
			expect(state).to be == :acquired
			expect(acquired).not.to be_equal(first)
			expect(pool.generation_of(acquired)).to be == 2
			expect(first.close_count).to be == 1
			
			pool.release(acquired)
		end
		
		it "reports plain resource contention as active" do
			pool = subject.new(constructor, limit: 1)
			
			resource = pool.acquire
			
			state = :waiting
			acquire_task = Async do
				pool.acquire do |inner|
					state = :acquired
				end
			end
			
			expect(state).to be == :waiting
			expect(pool.resource_state(resource)).to be == :active
			expect(pool).not.to be(:retiring?, resource)
			
			pool.release(resource)
			acquire_task.wait
			expect(state).to be == :acquired
		end
		
		it "closes the resource exactly once when the final release races with an explicit retire" do
			constructor = lambda{SlowRecordedResource.new}
			pool = subject.new(constructor)
			
			resource = pool.acquire
			expect(pool.request_retirement(resource)).to be == true
			
			# The final release starts closing the resource, and yields mid-close:
			release_task = Async do
				pool.release(resource)
			end
			
			# A concurrent explicit close request must not close it again:
			expect(pool.retire(resource)).to be == false
			
			release_task.wait
			
			expect(resource.close_count).to be == 1
			expect(pool.resource_state(resource)).to be == :closed
		end
		
		it "tracks the generation of subsequent borrows" do
			first = pool.acquire
			expect(pool.generation_of(first)).to be == 1
			
			pool.request_retirement(first)
			pool.release(first)
			
			# The generation of a closed resource is no longer tracked:
			expect(pool.generation_of(first)).to be_nil
			
			second = pool.acquire
			expect(second).not.to be_equal(first)
			expect(pool.generation_of(second)).to be == 2
			
			pool.release(second)
		end
	end
end
