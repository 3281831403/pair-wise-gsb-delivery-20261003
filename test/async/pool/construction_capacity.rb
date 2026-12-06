# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2019-2026, by Samuel Williams.

require "async/queue"
require "async/pool/controller"
require "async/pool/resource"
require "sus/fixtures/async/reactor_context"

describe Async::Pool::Controller do
	include Sus::Fixtures::Async::ReactorContext
	
	# A constructor which records each call and blocks until the barrier is released.
	def prepare_constructor(limit:, concurrency: 2, fail_on: nil, nil_on: nil)
		@calls = 0
		@started = Async::Queue.new
		@barrier = Async::Queue.new
		
		constructor = proc do
			call = (@calls += 1)
			@started.enqueue(call)
			@barrier.dequeue
			
			raise "construction failed" if call == fail_on
			return nil if call == nil_on
			
			Async::Pool::Resource.new
		end
		
		@pool = subject.new(constructor, limit: limit, concurrency: concurrency)
	end
	
	# Start acquiring in the background and return queues for the outcome.
	def acquire_in_background
		acquired = Async::Queue.new
		release = Async::Queue.new
		failed = Async::Queue.new
		
		task = reactor.async do
			begin
				resource = @pool.acquire
				acquired.enqueue(resource)
				release.dequeue
				@pool.release(resource)
			rescue Exception => error
				failed.enqueue(error)
			end
		end
		
		return task, acquired, release, failed
	end
	
	with "the physical limit includes in-flight constructions" do
		it "does not start a second construction when the limit is one" do
			prepare_constructor(limit: 1)
			
			first_task, first_acquired, first_release, first_failed = acquire_in_background
			expect(@started.dequeue).to be == 1
			
			second_task, second_acquired, second_release, second_failed = acquire_in_background
			
			# The second acquisition must wait for the first construction, rather than calling the constructor early:
			expect(@calls).to be == 1
			expect(@started).to be(:empty?)
			
			@barrier.enqueue(true)
			first_resource = first_acquired.dequeue
			expect(first_resource).not.to be_nil
			
			first_release.enqueue(true)
			second_resource = second_acquired.dequeue
			second_release.enqueue(true)
			
			first_task.wait
			second_task.wait
			
			expect(@calls).to be == 1
			expect(@pool.size).to be == 1
			expect(second_resource).to be_equal(first_resource)
			expect(first_failed).to be(:empty?)
			expect(second_failed).to be(:empty?)
		end
		
		it "allows independent constructions when the limit is two" do
			prepare_constructor(limit: 2)
			
			first_task, first_acquired, first_release, first_failed = acquire_in_background
			expect(@started.dequeue).to be == 1
			
			second_task, second_acquired, second_release, second_failed = acquire_in_background
			expect(@started.dequeue).to be == 2
			
			# There are two physical seats, so the second construction starts before the first completes:
			expect(@calls).to be == 2
			
			@barrier.enqueue(true, true)
			first_resource = first_acquired.dequeue
			second_resource = second_acquired.dequeue
			
			first_release.enqueue(true)
			second_release.enqueue(true)
			
			first_task.wait
			second_task.wait
			
			expect(@calls).to be == 2
			expect(@pool.size).to be == 2
			expect(first_resource).not.to be_equal(second_resource)
			expect(first_failed).to be(:empty?)
			expect(second_failed).to be(:empty?)
		end
		it "returns capacity immediately when a construction fails" do
			prepare_constructor(limit: 2, fail_on: 1)
			
			first_task, first_acquired, first_release, first_failed = acquire_in_background
			expect(@started.dequeue).to be == 1
			
			second_task, second_acquired, second_release, second_failed = acquire_in_background
			expect(@started.dequeue).to be == 2
			
			@barrier.enqueue(true)
			expect(first_failed.dequeue).to be_a(RuntimeError)
			first_task.wait
			
			# The failed construction has released its seat, so there is still capacity to start another:
			third_task, third_acquired, third_release, third_failed = acquire_in_background
			expect(@started.dequeue).to be == 3
			
			@barrier.enqueue(true, true)
			second_resource = second_acquired.dequeue
			third_resource = third_acquired.dequeue
			
			second_release.enqueue(true)
			third_release.enqueue(true)
			
			second_task.wait
			third_task.wait
			
			expect(@calls).to be == 3
			expect(@pool.size).to be == 2
			expect(second_resource).not.to be_equal(third_resource)
			expect(second_failed).to be(:empty?)
			expect(third_failed).to be(:empty?)
		end
	end
	
	with "a dynamically reduced limit" do
		it "does not start constructions which have not begun" do
			prepare_constructor(limit: 2)
			
			first_task, first_acquired, first_release, first_failed = acquire_in_background
			expect(@started.dequeue).to be == 1
			
			@pool.limit = 1
			
			second_task, second_acquired, second_release, second_failed = acquire_in_background
			
			# The first construction already occupies the only remaining physical seat:
			expect(@calls).to be == 1
			expect(@started).to be(:empty?)
			
			@barrier.enqueue(true)
			first_resource = first_acquired.dequeue
			
			first_release.enqueue(true)
			second_resource = second_acquired.dequeue
			second_release.enqueue(true)
			
			first_task.wait
			second_task.wait
			
			expect(@calls).to be == 1
			expect(@pool.size).to be == 1
			expect(second_resource).to be_equal(first_resource)
			expect(first_failed).to be(:empty?)
			expect(second_failed).to be(:empty?)
		end
		
		it "allows already started constructions to finish" do
			prepare_constructor(limit: 2)
			
			first_task, first_acquired, first_release, first_failed = acquire_in_background
			expect(@started.dequeue).to be == 1
			
			second_task, second_acquired, second_release, second_failed = acquire_in_background
			expect(@started.dequeue).to be == 2
			
			@pool.limit = 1
			
			third_task, third_acquired, third_release, third_failed = acquire_in_background
			expect(@calls).to be == 2
			
			@barrier.enqueue(true, true)
			first_acquired.dequeue
			second_acquired.dequeue
			
			first_release.enqueue(true)
			third_acquired.dequeue
			third_release.enqueue(true)
			
			second_release.enqueue(true)
			
			first_task.wait
			second_task.wait
			third_task.wait
			
			# No new construction was started after the limit was reduced:
			expect(@calls).to be == 2
			expect(@pool.size).to be == 2
			expect(first_failed).to be(:empty?)
			expect(second_failed).to be(:empty?)
			expect(third_failed).to be(:empty?)
		end
	end
	
	with "a constructor which yields no resource" do
		it "releases its reservation for the next request" do
			prepare_constructor(limit: 1, nil_on: 1)
			
			first_task, first_acquired, first_release, first_failed = acquire_in_background
			expect(@started.dequeue).to be == 1
			
			second_task, second_acquired, second_release, second_failed = acquire_in_background
			expect(@calls).to be == 1
			
			@barrier.enqueue(true)
			
			# The first constructor returned nil and released its seat, allowing the second request to construct:
			expect(@started.dequeue).to be == 2
			expect(@calls).to be == 2
			
			@barrier.enqueue(true)
			second_resource = second_acquired.dequeue
			
			# The request which received nil is still waiting, but the second request was able to construct:
			first_task.stop
			first_task.wait
			
			second_release.enqueue(true)
			second_task.wait
			
			expect(@calls).to be == 2
			expect(@pool.size).to be == 1
			expect(second_resource).not.to be_nil
			expect(first_failed.dequeue).to be_a(Exception)
			expect(second_failed).to be(:empty?)
		end
	end
	
	with "a cancelled construction" do
		it "returns its seat to a waiting request" do
			prepare_constructor(limit: 1)
			
			first_task, first_acquired, first_release, first_failed = acquire_in_background
			expect(@started.dequeue).to be == 1
			
			second_task, second_acquired, second_release, second_failed = acquire_in_background
			expect(@calls).to be == 1
			
			# Cancel the construction while it is blocked in the constructor:
			first_task.stop
			first_task.wait
			expect(first_failed.dequeue).to be_a(Exception)
			
			# The cancellation released the reservation, so the waiting request can construct:
			expect(@started.dequeue).to be == 2
			expect(@calls).to be == 2
			
			@barrier.enqueue(true)
			second_resource = second_acquired.dequeue
			second_release.enqueue(true)
			second_task.wait
			
			expect(@calls).to be == 2
			expect(@pool.size).to be == 1
			expect(second_resource).not.to be_nil
			expect(second_failed).to be(:empty?)
		end
	end
end
