# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "sus/fixtures/async/reactor_context"
require "async/pool/controller"
require "async/pool/resource"

# A connection that can only serve ordinary, one-at-a-time read/write work.
class SingleStreamConnection < Async::Pool::Resource
	def initialize
		super(1)
	end

	def multiplex?
		false
	end
end

# A connection capable of carrying multiple parallel streams.
class MultiStreamConnection < Async::Pool::Resource
	def initialize
		super(2)
	end

	def multiplex?
		true
	end
end

describe Async::Pool::Controller do
	include Sus::Fixtures::Async::ReactorContext

	with "capability-based acquisition" do
		let(:constructed) {[]}

		let(:constructor) do
			lambda do |requirement|
				constructed << requirement

				if requirement.multiplex?
					MultiStreamConnection.new
				else
					SingleStreamConnection.new
				end
			end
		end

		let(:pool) {subject.new(constructor, limit: 2)}

		it "routes multiplex and ordinary requests to different idle connections" do
			x = pool.acquire(multiplex: false)
			pool.release(x)

			y = pool.acquire(multiplex: true)
			pool.release(y)

			expect(x).to be(:is_a?, SingleStreamConnection)
			expect(y).to be(:is_a?, MultiStreamConnection)

			constructed.clear

			multi = pool.acquire(multiplex: true)
			plain = pool.acquire(multiplex: false)

			expect(multi).to be_equal(y)
			expect(plain).to be_equal(x)
			expect(constructed).to be(:empty?)

			pool.release(multi)
			pool.release(plain)
		end

		it "does not let an ordinary request block behind a multiplex request" do
			# Seed the pool with one singleplex and one multiplex connection.
			x = pool.acquire(multiplex: false)
			y = pool.acquire(multiplex: true)
			pool.release(x)
			pool.release(y)

			# Take the multiplex connection out of the available set.
			# Y supports two streams, so occupy both of them to force a wait.
			holder = pool.acquire(multiplex: true)
			other_holder = pool.acquire(multiplex: true)
			expect(other_holder).to be_equal(holder)

			state = :waiting
			got = nil

			# A multiplex request now has to wait, but an ordinary request that can
			# use the idle singleplex connection must be served immediately.
			multiplex_task = Async do
				state = :waiting
				got = pool.acquire(multiplex: true)
				state = :acquired
			end

			reactor.yield
			expect(state).to be == :waiting

			pool.acquire(multiplex: false) do |resource|
				expect(resource).to be_equal(x)
			end

			pool.release(holder)
			pool.release(other_holder)
			multiplex_task.wait

			expect(state).to be == :acquired
			expect(got).to be_equal(y)
		end

		it "keeps the legacy entry point without a capability" do
			resource = pool.acquire

			expect(resource).not.to be_nil

			pool.release(resource)

			pool.acquire do |block_resource|
				expect(block_resource).to be_equal(resource)
			end
		end

		with "a constructor that ignores the requirement" do
			let(:pool) {subject.new(-> {SingleStreamConnection.new})}

			it "still supports zero-arity constructors" do
				resource = pool.acquire(multiplex: false)

				expect(resource).to be(:is_a?, SingleStreamConnection)

				pool.release(resource)
			end
		end
	end

	with "only a singleplex connection at the limit" do
		let(:pool) do
			subject.new(-> {SingleStreamConnection.new}, limit: 1)
		end

		it "waits for the required capability instead of taking and returning the same connection" do
			x = pool.acquire

			state = :waiting
			acquired = nil

			wait_task = Async do
				state = :waiting
				acquired = pool.acquire(multiplex: true)
				state = :acquired
			end

			reactor.yield
			expect(state).to be == :waiting

			# Releasing the singleplex connection still cannot satisfy the multiplex request.
			pool.release(x)
			reactor.yield

			expect(state).to be == :waiting
			expect(pool.size).to be == 1

			# Replace it with a genuinely multiplex connection.
			multi = MultiStreamConnection.new
			pool.instance_variable_get(:@resources).clear
			pool.instance_variable_get(:@available).clear
			pool.instance_variable_get(:@resources)[multi] = 0
			pool.instance_variable_get(:@available) << multi

			wait_task.wait

			expect(state).to be == :acquired
			expect(acquired).to be_equal(multi)

			pool.release(acquired)
		end
	end

	with "a capability refresh while a connection is leased" do
		let(:connection) {MultiStreamConnection.new}
		let(:pool) {subject.new(-> {connection}, limit: 1)}

		it "preserves the granted capability for the whole lease" do
			leased = pool.acquire(multiplex: true)
			expect(leased).to be_equal(connection)

			# The physical connection's label changes while it is being read.
			def connection.multiplex?
				false
			end

			state = :waiting
			second_task = Async do
				state = :waiting
				pool.acquire(multiplex: true)
			end

			reactor.yield
			expect(state).to be == :waiting

			# The original holder can finish and release without the leased
			# connection being reclaimed into another capability class.
			pool.release(leased)

			expect(second_task).to be(:running?)
			second_task.stop
		end
	end

	with "invalid capability declarations" do
		let(:constructor_calls) {[0]}
		let(:pool) do
			subject.new(lambda do
				constructor_calls[0] += 1
				SingleStreamConnection.new
			end)
		end

		it "treats a non-boolean multiplex option as a configuration error" do
			expect do
				pool.acquire(multiplex: "yes")
			end.to raise_exception(ArgumentError, message: be =~ /multiplex must be a boolean/)

			expect(constructor_calls[0]).to be == 0
		end

		it "keeps constructor failures distinct from configuration errors" do
			failing = subject.new(-> {raise RuntimeError, "connection refused"})

			expect do
				failing.acquire(multiplex: true)
			end.to raise_exception(RuntimeError, message: be =~ /connection refused/)

			expect(failing).to be(:empty?)
		end
	end

	with "cancelling a waiting request" do
		let(:pool) do
			subject.new(-> {SingleStreamConnection.new}, limit: 1)
		end

		it "does not disturb a resource held by another capability" do
			holder = pool.acquire

			wait_task = Async do
				pool.acquire(multiplex: false)
			end

			reactor.yield
			expect(wait_task).to be(:running?)

			wait_task.stop

			expect(pool.resources).to be(:key?, holder)

			pool.release(holder)
		end
	end
end
