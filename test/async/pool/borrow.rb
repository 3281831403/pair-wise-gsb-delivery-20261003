# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "async/pool/borrow"
require "async/pool/controller"
require "async/pool/resource"

require "sus/fixtures/async/reactor_context"

describe Async::Pool::Controller do
	include Sus::Fixtures::Async::ReactorContext
	
	class FakeResource < Async::Pool::Resource
		attr :reuses
		attr :closes
		
		def initialize(concurrency = 2)
			super
			@reuses = 0
			@closes = 0
		end
		
		def reusable?
			@reuses += 1
			super
		end
		
		def close
			@closes += 1
			super
		end
	end
	
	with "borrows" do
		let(:resource) {FakeResource.new(2)}
		let(:pool) {subject.new(->{resource}, limit: 1)}
		
		it "shares a resource between independently returnable borrows" do
			a = pool.borrow
			b = pool.borrow
			
			expect(a.resource).to be(:equal?, resource)
			expect(b.resource).to be(:equal?, resource)
			expect(a.id).not.to be == b.id
			
			expect(a.release).to be == true
			expect(a.release).to be == false
			expect(pool.resources[resource]).to be == 1
			
			expect(b.release).to be == true
			expect(pool.resources[resource]).to be == 0
			expect(pool).to be(:available?)
			
			c = pool.borrow
			expect(c.resource).to be(:equal?, resource)
			
			# A late duplicate of A must not reclaim C's use:
			expect(a.release).to be == false
			expect(pool.resources[resource]).to be == 1
			
			expect(c.release).to be == true
			
			# A stale duplicate must not touch the returned resource either:
			expect(a.release).to be == false
			expect(pool.resources[resource]).to be == 0
			expect(resource.closes).to be == 0
		end
		
		it "reports which return was already processed" do
			borrow = pool.borrow
			
			expect(borrow.release).to be == true
			report = borrow.release!
			
			expect(report).to be(:duplicate?)
			expect(report.id).to be == borrow.id
			expect(report.resource).to be(:equal?, resource)
			expect(borrow).to be(:released?)
		end
		
		it "does not turn a duplicate return into an extra available use" do
			a = pool.borrow
			b = pool.borrow
			
			expect(a.release).to be == true
			expect(a.release).to be == false
			
			# Both the original B borrow and a subsequent C borrow must still be able to return:
			expect(pool.resources[resource]).to be == 1
			
			expect(b.release).to be == true
			
			c = pool.borrow
			expect(c.release).to be == true
			expect(pool.resources[resource]).to be == 0
		end
		
		it "releases the borrow when a block exits normally" do
			pool.borrow do |borrow|
				expect(borrow).to be(:active?)
			end
			
			expect(pool.resources[resource]).to be == 0
		end
		
		it "supports the block form of acquire_borrow" do
			pool.acquire_borrow do |borrow|
				expect(borrow.resource).to be(:equal?, resource)
				expect(borrow).to be(:active?)
			end
			
			expect(pool.resources[resource]).to be == 0
		end
		
		it "distinguishes an early return from the block epilogue" do
			borrow = nil
			
			pool.borrow do |current|
				borrow = current
				expect(current.release).to be == true
				expect(pool.resources[resource]).to be == 0
			end
			
			expect(borrow).to be(:released?)
			expect(borrow.release).to be == false
			expect(pool.resources[resource]).to be == 0
		end
		
		it "returns the borrow when a block raises" do
			expect do
				pool.borrow do |borrow|
					expect(borrow).to be(:active?)
					raise "failure"
				end
			end.to raise_exception(RuntimeError, message: be == "failure")
			
			expect(pool.resources[resource]).to be == 0
		end
		
		it "still supports direct acquisition and release" do
			acquired = pool.acquire
			expect(acquired).to be(:equal?, resource)
			
			expect(pool.release(acquired)).to be == true
			expect(pool.resources[resource]).to be == 0
		end
		
		it "does not make an unacquired resource available" do
			unacquired = FakeResource.new(2)
			
			expect(pool.release(unacquired)).to be == false
			expect(pool.resources).to be(:empty?)
			expect(pool).not.to be(:available?)
		end
		
		with "a non-reusable resource" do
			it "closes only after the last real borrow returns" do
				resource.define_singleton_method(:reusable?){false}
				
				a = pool.borrow
				b = pool.borrow
				
				expect(a.release).to be == true
				expect(resource.closes).to be == 0
				
				# The duplicate must not retire the resource while B is still using it:
				expect(a.release).to be == false
				expect(resource.closes).to be == 0
				
				expect(b.release).to be == true
				expect(resource.closes).to be == 1
			end
		end
	end
end
