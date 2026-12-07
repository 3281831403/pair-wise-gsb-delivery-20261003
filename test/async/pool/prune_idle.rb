# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "async/pool/controller"
require "async/pool/resource"
require "sus/fixtures/async/reactor_context"

describe Async::Pool::Controller do
	include Sus::Fixtures::Async::ReactorContext

	let(:pool) {subject.new(Async::Pool::Resource)}

	# Build a pool with distinct, currently idle resources without going through
	# acquire (which would reuse a single simplex resource).
	def idle_resources(pool, count)
		count.times.map do
			resource = Async::Pool::Resource.new
			pool.resources[resource] = 0
			pool.send(:mark_idle!, resource)
			pool.instance_variable_get(:@available).add(resource)
			resource
		end
	end

	with "idle period tracking" do
		it "starts a new idle period after each borrow/return cycle" do
			resource = pool.acquire
			pool.release(resource)

			first_period = pool.idle_period(resource)
			expect(first_period).not.to be_nil
			expect(first_period.sequence).to be == 1
			expect(pool).to be(:idle?, resource)

			borrowed = pool.acquire
			expect(borrowed).to be_equal(resource)
			expect(pool).not.to be(:idle?, resource)
			expect(pool.idle_period(resource)).to be_nil

			pool.release(resource)
			second_period = pool.idle_period(resource)
			expect(second_period.sequence).to be == 2
			expect(first_period).not.to be(:current?, second_period)
		end

		it "keeps the idle period of a resource that was never borrowed" do
			resource_a = pool.acquire
			resource_b = pool.acquire
			pool.release(resource_b)
			pool.release(resource_a)

			period_a = pool.idle_period(resource_a)

			pool.acquire do |borrowed|
				expect(borrowed).to be_equal(resource_b)
			end

			expect(pool.idle_period(resource_a)).to be(:current?, period_a)
			expect(pool.idle_period(resource_b).sequence).to be == 2
		end

		it "does not mark a multiplex resource idle while it still has users" do
			multiplexed = subject.new(-> {Async::Pool::Resource.new(2)})

			resource = multiplexed.acquire
			multiplexed.acquire do |other|
				expect(other).to be_equal(resource)
			end

			# One of the two users has released, but one still holds it:
			expect(multiplexed.resources[resource]).to be == 1
			expect(multiplexed).not.to be(:idle?, resource)

			multiplexed.release(resource)
			expect(multiplexed).to be(:idle?, resource)
			expect(multiplexed.idle_period(resource).sequence).to be == 1
		end
	end

	with "#prune_idle" do
		it "rejects a suggestion whose idle period ended during evaluation" do
			resource_a = pool.acquire
			resource_b = pool.acquire
			resource_c = pool.acquire

			# Release b first so that the insertion-order acquisition below
			# borrows b while a is being evaluated:
			pool.release(resource_b)
			pool.release(resource_a)
			# resource_c stays borrowed for the entire evaluation.

			events = []
			events << [:idle, resource_a, pool.idle_period(resource_a).sequence]
			events << [:idle, resource_b, pool.idle_period(resource_b).sequence]

			report = pool.prune_idle do |candidate|
				if candidate.resource.equal?(resource_a)
					# The policy yields here; another caller borrows and returns b.
					pool.acquire do |borrowed|
						expect(borrowed).to be_equal(resource_b)
						events << [:borrow, resource_b, pool.resources[borrowed]]
					end
					events << [:return, resource_b, pool.idle_period(resource_b).sequence]

					events << [:suggest, resource_a, candidate.idle_period.sequence]
					true
				else
					# This was computed against b's first idle period, which has ended.
					events << [:suggest, resource_b, candidate.idle_period.sequence]
					true
				end
			end

			# C is never even considered because it was borrowed at snapshot time:
			expect(report.considered - [resource_a, resource_b]).to be == []
			expect(report.considered).to be == [resource_a, resource_b]

			# Only a, whose captured idle period is still current, is retired:
			expect(report.retired).to be == [resource_a]
			expect(pool.resources).not.to be(:key?, resource_a)
			expect(resource_a).to be(:closed?)

			# b survives even though its usage is back to zero:
			expect(pool.resources).to be(:key?, resource_b)

			stale = report.rejected.find {|result| result.resource.equal?(resource_b)}
			expect(stale.reason).to be == Async::Pool::Prune::STALE
			expect(stale.idle_period.sequence).to be == 1
			expect(pool.idle_period(resource_b).sequence).to be == 2

			# The test record captures both idle periods as distinct sources:
			expect(events).to be(:include?, [:idle, resource_b, 1])
			expect(events).to be(:include?, [:return, resource_b, 2])
		end

		it "honours the retain water level" do
			resources = idle_resources(pool, 4)

			report = pool.prune_idle(2)

			expect(pool.size).to be == 2
			expect(report.retired.size).to be == 2

			retained = report.results.select {|result| result.reason == Async::Pool::Prune::RETAINED}
			expect(retained.map(&:resource)).to be == resources.last(2)
		end

		it "keeps processing other candidates when an evaluator raises" do
			resource_a = pool.acquire
			resource_b = pool.acquire
			pool.release(resource_a)
			pool.release(resource_b)

			report = pool.prune_idle do |candidate|
				raise RuntimeError, "evaluator failed" if candidate.resource.equal?(resource_a)
				true
			end

			error_candidate = report.errors.find {|candidate| candidate.resource.equal?(resource_a)}
			expect(error_candidate).not.to be_nil
			expect(error_candidate.error).to be(:instance_of?, RuntimeError)
			expect(error_candidate).not.to be(:suggested?)

			# The healthy candidate is still retired:
			expect(report.retired).to be == [resource_b]
			expect(pool.resources).to be(:key?, resource_a)
			expect(report).to be(:errors?)
		end

		it "reports duplicate suggestions against the same idle period" do
			resource = pool.acquire
			pool.release(resource)
			period = pool.idle_period(resource)

			report = pool.prune_idle do |candidate|
				expect(candidate.suggest!).to be == :suggested
				expect(candidate.suggest!).to be == Async::Pool::Prune::DUPLICATE
				nil
			end

			duplicates = report.results.select {|result| result.reason == Async::Pool::Prune::DUPLICATE}
			expect(duplicates.size).to be == 1
			expect(duplicates.first.idle_period.sequence).to be == period.sequence
			expect(report.retired).to be == [resource]
		end

		it "reports a suggestion for a resource that was swapped out before commit" do
			resource = pool.acquire
			pool.release(resource)
			period = pool.idle_period(resource)

			report = pool.prune_idle do |candidate|
				if candidate.resource.equal?(resource)
					pool.retire(resource)

					# A fresh, unrelated resource now occupies the pool:
					replacement = pool.acquire
					pool.release(replacement)

					candidate.suggest!
					nil
				end
			end

			removed = report.rejected.find {|result| result.reason == Async::Pool::Prune::REMOVED}
			expect(removed).not.to be_nil
			expect(removed.resource).to be_equal(resource)
			expect(removed.idle_period.sequence).to be == period.sequence
			expect(pool.size).to be == 1
		end

		it "reports a resource borrowed after the snapshot as busy" do
			resource = pool.acquire
			pool.release(resource)
			period = pool.idle_period(resource)

			borrowed = nil
			report = pool.prune_idle do |candidate|
				if candidate.resource.equal?(resource)
					borrowed = pool.acquire
					candidate.suggest!
					nil
				end
			end

			expect(report.results.map(&:reason)).to be == [Async::Pool::Prune::BUSY]
			expect(report.results.first.idle_period.sequence).to be == period.sequence
			expect(pool.resources).to be(:key?, resource)

			pool.release(borrowed)
			expect(pool.idle_period(resource).sequence).to be == period.sequence + 1
		end

		it "supports a truthy evaluator result as an implicit suggestion" do
			idle_resources(pool, 2)

			report = pool.prune_idle do |candidate|
				candidate.idle_duration >= 0
			end

			expect(report.retired.size).to be == 2
			expect(pool).to be(:empty?)
		end

		it "prunes every idle resource without an evaluator" do
			idle_resources(pool, 3)

			report = pool.prune_idle

			expect(report.retired.size).to be == 3
			expect(pool).to be(:empty?)
		end
	end

	with "legacy #prune" do
		it "still prunes unused resources by count with a retain floor" do
			resources = idle_resources(pool, 4)

			count = pool.prune(2)

			expect(count).to be == 4
			expect(pool.size).to be == 2
			expect(pool.resources.keys).to be == resources.last(2)
		end

		it "still ignores resources that are in use" do
			resource = pool.acquire

			pool.prune

			pool.release(resource)
			expect(pool).to be(:active?)
		end
	end
end
