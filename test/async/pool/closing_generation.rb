# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

# Verifies that a constructor which is still running (e.g. a connection
# handshake) when the pool is closed is counted as part of the closing
# generation: close waits for it to settle, the resource it produces is
# closed exactly once and is never handed to a waiter, and new requests
# observe the closed state immediately.

require "async/pool/controller"
require "async/pool/resource"
require "async/notification"

require "sus/fixtures/async/reactor_context"

# A resource double which records every physical close, without performing
# any real connection work.
class ClosingGenerationResource < Async::Pool::Resource
	# @parameter barrier [Async::Notification] Released to let the handshake finish.
	# @parameter fail [Boolean] Whether the handshake should raise.
	def self.make(barrier, fail: false)
		lambda do
			# The handshake barrier: construction parks here until the test releases it.
			barrier.wait
			
			raise RuntimeError.new("handshake failed") if fail
			
			new
		end
	end
	
	def close
		$closing_generation_close_calls << self
		super
	end
end

describe Async::Pool::Controller do
	include Sus::Fixtures::Async::ReactorContext
	
	let(:barrier) {Async::Notification.new}
	
	def around(&block)
		original = $closing_generation_close_calls
		$closing_generation_close_calls = []
		super
	ensure
		$closing_generation_close_calls = original
	end
	
	with "a constructor in flight when closing" do
		let(:pool) {subject.new(ClosingGenerationResource.make(barrier))}
		
		it "waits for the construction to settle and retires the late resource once" do
			resource = nil
			acquire_error = nil
			
			acquirer = Async do
				resource = pool.acquire
			rescue Async::Pool::Controller::ClosedError => error
				acquire_error = error
			end
			
			# The constructor is parked in its handshake:
			sleep(0.01)
			expect(pool.instance_variable_get(:@constructing)).to be == 1
			expect(pool).not.to be(:closed?)
			
			closed = false
			closer = Async do
				pool.close
				closed = true
			end
			
			# close must not finish while the constructor is still handshaking:
			sleep(0.01)
			expect(closed).to be == false
			expect(pool).to be(:closed?)
			
			# The handshake now completes:
			barrier.signal
			
			closer.wait
			acquirer.wait
			
			# The waiter never receives an object belonging to the closed generation:
			expect(acquire_error).to be_a(Async::Pool::Controller::ClosedError)
			expect(resource).to be_nil
			
			# The late resource is closed exactly once:
			expect($closing_generation_close_calls.size).to be == 1
			expect($closing_generation_close_calls.first).to be(:closed?)
			
			expect(pool).to be(:empty?)
			expect(pool).not.to be(:active?)
		end
		
		it "fails new requests immediately after close without waiting on the queue" do
			pool = subject.new(-> {Async::Pool::Resource.new})
			pool.close
			
			request = Async do
				pool.acquire
			rescue Async::Pool::Controller::ClosedError
				# Expected.
			end
			
			sleep(0.01)
			expect(request).not.to be(:alive?)
			request.wait
		end
		
		it "wakes a queued waiter with the closed state instead of a resource" do
			pool = subject.new(-> {Async::Pool::Resource.new}, limit: 1)
			held = pool.acquire
			
			acquire_error = nil
			queued = Async do
				pool.acquire
			rescue Async::Pool::Controller::ClosedError => error
				acquire_error = error
			end
			
			sleep(0.01)
			expect(queued).to be(:alive?)
			
			Async do
				pool.close
			end
			
			sleep(0.01)
			pool.release(held)
			
			queued.wait
			expect(acquire_error).to be_a(Async::Pool::Controller::ClosedError)
			expect(pool).to be(:empty?)
		end
	end
	
	with "a constructor which fails after close" do
		let(:pool) {subject.new(ClosingGenerationResource.make(barrier, fail: true))}
		
		it "gives the closer a readable failure instead of a fake physical close" do
			acquire_error = nil
			acquirer = Async do
				pool.acquire
			rescue RuntimeError => error
				acquire_error = error
			end
			
			sleep(0.01)
			
			close_error = nil
			closer = Async do
				pool.close
			rescue RuntimeError => error
				close_error = error
			end
			
			sleep(0.01)
			expect(closer).to be(:alive?)
			
			barrier.signal
			
			closer.wait
			acquirer.wait
			
			# The waiter sees the real construction failure:
			expect(acquire_error).to be_a(RuntimeError)
			expect(acquire_error.message).to be == "handshake failed"
			
			# The closer gets the same readable ending rather than silent success:
			expect(close_error).to be_a(RuntimeError)
			expect(close_error.message).to be == "handshake failed"
			
			# No resource was ever produced, so nothing physical could be closed:
			expect($closing_generation_close_calls).to be(:empty?)
			expect(pool).to be(:empty?)
			expect(pool).to be(:closed?)
			
			# Closing remains idempotent afterwards:
			expect{pool.close}.not.to raise_exception
		end
	end
	
	with "a waiter which is cancelled while constructing" do
		let(:pool) {subject.new(ClosingGenerationResource.make(barrier))}
		
		it "winds the construction down without leaking and exposes the closed fact immediately" do
			resource = nil
			stop_error = nil
			
			waiter = Async do
				resource = pool.acquire
			rescue Async::Stop => error
				stop_error = error
			end
			
			sleep(0.01)
			expect(pool.instance_variable_get(:@constructing)).to be == 1
			
			# The waiter gives up first; its in-flight constructor is unwound too:
			waiter.stop
			sleep(0.01)
			
			expect(stop_error).to be_a(Async::Stop)
			expect(pool.instance_variable_get(:@constructing)).to be == 0
			expect(pool).to be(:empty?)
			expect(resource).to be_nil
			expect($closing_generation_close_calls).to be(:empty?)
			
			# close now returns immediately:
			pool.close
			expect(pool).to be(:closed?)
			
			# A later attempt sees the same fact at once rather than re-waiting the queue:
			probe = Async do
				pool.acquire
			rescue Async::Pool::Controller::ClosedError
				# Expected.
			end
			
			sleep(0.01)
			expect(probe).not.to be(:alive?)
			probe.wait
		end
	end
	
	with "#drain" do
		let(:pool) {subject.new(-> {Async::Pool::Resource.new})}
		
		it "still drains for later reuse without closing the pool" do
			resource = pool.acquire
			pool.release(resource)
			
			pool.drain
			
			expect(pool).to be(:empty?)
			expect(pool).not.to be(:closed?)
			
			# The pool remains usable:
			pool.acquire{}
			
			pool.close
		end
	end
end
