# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require_relative "idle_period"

module Async
	module Pool
		# An idle-aware pruning operation.
		#
		# The operation first takes a point-in-time snapshot of every resource which
		# is idle, wrapping each in a {Candidate} that records the precise idle
		# period being considered. An evaluator block is then invoked once per
		# candidate; because the block is allowed to yield (the pruning policy may
		# need to wait on something), other callers may borrow and return resources
		# while evaluation is still in progress.
		#
		# Retirement is only committed after every candidate has been evaluated. A
		# suggestion that referred to an idle period which has since ended (the
		# resource was borrowed and returned, or is still borrowed) is rejected
		# rather than acting on the resource's current, unrelated idle state.
		#
		# The returned object doubles as the report: {#considered} lists everything
		# that was evaluated while {#retired} lists what was actually withdrawn.
		class Prune
			# The suggested resource is still borrowed and cannot be retired.
			BUSY = :busy
			
			# The idle period the suggestion referred to has ended; the resource was
			# borrowed and returned (or otherwise swapped) since it was considered.
			STALE = :stale
			
			# The resource has already been removed from the pool by someone else.
			REMOVED = :removed
			
			# The resource was kept to satisfy the configured retain water level.
			RETAINED = :retained
			
			# The same idle period was suggested more than once.
			DUPLICATE = :duplicate
			
			# The resource was retired as a result of a valid suggestion.
			RETIRED = :retired
			
			# A resource that was considered for pruning.
			class Candidate
				# Create a new candidate.
				#
				# @parameter prune [Prune] The owning prune operation.
				# @parameter resource [Object] The resource being considered.
				# @parameter idle_period [IdlePeriod] The idle period captured when evaluation began.
				def initialize(prune, resource, idle_period)
					@prune = prune
					@resource = resource
					@idle_period = idle_period
					@error = nil
					@suggested = false
				end
				
				# @attribute [Object] The resource being considered.
				attr :resource
				
				# @attribute [IdlePeriod] The idle period captured when evaluation began.
				attr :idle_period
				
				# @attribute [Exception | Nil] The exception raised by the evaluator, if any.
				attr_accessor :error
				
				# Whether the evaluator suggested retiring this candidate.
				#
				# @returns [Boolean]
				def suggested?
					@suggested
				end
				
				# Whether the evaluator raised while processing this candidate.
				#
				# @returns [Boolean]
				def error?
					!@error.nil?
				end
				
				# How long the captured idle period had lasted when the snapshot was taken.
				#
				# @returns [Numeric]
				def idle_duration
					@idle_period.elapsed
				end
				
				# Suggest that this resource be retired.
				#
				# The suggestion is only honoured at commit time and only if the
				# captured idle period is still current. Calling this more than once
				# for the same idle period is reported as a duplicate.
				#
				# @returns [Symbol] either +:suggested+ or {Prune::DUPLICATE}.
				def suggest!
					@prune.suggest(self)
				end
				
				# @private
				def mark_suggested!
					@suggested = true
				end
			end
			
			# The outcome of a single suggestion once the operation commits.
			class Result
				# Create a new result.
				#
				# @parameter resource [Object] The resource the suggestion referred to.
				# @parameter idle_period [IdlePeriod] The idle period the suggestion referred to.
				# @parameter reason [Symbol] What ultimately happened to the suggestion.
				# @parameter error [Exception | Nil] The evaluator error, if one occurred.
				def initialize(resource, idle_period, reason, error = nil)
					@resource = resource
					@idle_period = idle_period
					@reason = reason
					@error = error
				end
				
				# @attribute [Object] The resource the suggestion referred to.
				attr :resource
				
				# @attribute [IdlePeriod] The idle period the suggestion referred to.
				attr :idle_period
				
				# @attribute [Symbol] What ultimately happened to the suggestion.
				attr :reason
				
				# @attribute [Exception | Nil] The evaluator error, if one occurred.
				attr_accessor :error
				
				# Whether the resource was actually withdrawn from the pool.
				#
				# @returns [Boolean]
				def retired?
					@reason == RETIRED
				end
			end
			
			# Run an idle-aware prune against the given pool.
			#
			# @parameter controller [Controller] The pool to prune.
			# @parameter retain [Integer] The minimum number of resources to retain.
			# @parameter evaluator [Proc | Nil] Called once per candidate with the {Candidate}; a truthy return value suggests retirement.
			# @returns [Prune] The completed operation, which also serves as the report.
			def self.run(controller, retain: 0, evaluator: nil)
				operation = self.new(controller, retain: retain, evaluator: evaluator)
				operation.send(:run)
				return operation
			end
			
			# @parameter controller [Controller] The pool to prune.
			# @parameter retain [Integer] The minimum number of resources to retain.
			# @parameter evaluator [Proc | Nil] Called once per candidate with the {Candidate}.
			def initialize(controller, retain: 0, evaluator: nil)
				@controller = controller
				@retain = retain
				@evaluator = evaluator
				
				# Everything that was considered, in snapshot (insertion) order:
				@candidates = [].freeze
				
				# Suggestions awaiting commit, in the order they were made:
				@suggestions = []
				
				# Candidates which have already been suggested, used to detect duplicates:
				@suggested = Set.new.compare_by_identity
				
				# The committed outcome of each suggestion:
				@results = []
				
				# Candidates whose evaluator raised, kept so the report can inspect them:
				@errors = []
			end
			
			# @attribute [Integer] The minimum number of resources to retain.
			attr :retain
			
			# @attribute [Array(Candidate)] Every candidate that was considered.
			attr :candidates
			
			# @attribute [Array(Result)] The committed outcome of every suggestion.
			attr :results
			
			# @attribute [Array(Candidate)] Candidates whose evaluator raised.
			attr :errors
			
			# Every resource that was considered for pruning.
			#
			# @returns [Array(Object)]
			def considered
				@candidates.map(&:resource)
			end
			
			# Every suggestion that was rejected rather than acted upon.
			#
			# @returns [Array(Result)]
			def rejected
				@results.reject(&:retired?)
			end
			
			# The resources which were actually retired (withdrawn from the pool).
			#
			# @returns [Array(Object)]
			def retired
				@results.select(&:retired?).map(&:resource)
			end
			
			# Whether any evaluator raised while considering a candidate.
			#
			# @returns [Boolean]
			def errors?
				!@errors.empty?
			end
			
			# @private
			# Record a suggestion made by an evaluator.
			def suggest(candidate)
				if @suggested.add?(candidate)
					candidate.mark_suggested!
					@suggestions << candidate
					return :suggested
				end
				
				@results << Result.new(
					candidate.resource,
					candidate.idle_period,
					DUPLICATE
				)
				
				return DUPLICATE
			end
			
			private
			
			# Snapshot the currently idle resources, evaluate every candidate, then
			# commit the still-valid suggestions.
			def run
				snapshot
				evaluate
				commit
				
				return self
			end
			
			# Build the list of candidates from a point-in-time snapshot. This must
			# not context switch so that the captured idle periods are coherent.
			def snapshot
				candidates = []
				
				@controller.resources.each do |resource, usage|
					next unless usage.zero?
					
					idle_period = @controller.idle_period(resource)
					
					# A zero-usage resource is always parked in the pool and therefore
					# has a current idle period; skip it rather than wrap a nil period
					# if the two structures ever disagree:
					next unless idle_period
					
					candidates << Candidate.new(self, resource, idle_period)
				end
				
				@candidates = candidates.freeze
			end
			
			# Invoke the evaluator once per candidate. A raising evaluator does not
			# stop the remaining candidates from being considered.
			def evaluate
				# Without an evaluator every idle resource is suggested, giving the
				# same count-driven behaviour as Controller#prune:
				unless @evaluator
					@candidates.each do |candidate|
						suggest(candidate)
					end
					return
				end
				
				@candidates.each do |candidate|
					begin
						outcome = @evaluator.call(candidate)
					rescue Exception => error
						candidate.error = error
						@errors << candidate
						next
					end
					
					# A truthy return value is an implicit suggestion:
					suggest(candidate) if outcome
				end
			end
			
			# Resolve every suggestion against the current state of the pool.
			def commit
				@suggestions.each do |candidate|
					resource = candidate.resource
					idle_period = candidate.idle_period
					
					unless @controller.resources.key?(resource)
						record(candidate, REMOVED)
						next
					end
					
					if (usage = @controller.resources[resource]) > 0
						record(candidate, BUSY)
						next
					end
					
					current = @controller.idle_period(resource)
					unless idle_period.current?(current)
						record(candidate, STALE)
						next
					end
					
					if @controller.size <= @retain
						record(candidate, RETAINED)
						next
					end
					
					@controller.retire(resource)
					@results << Result.new(resource, idle_period, RETIRED)
				end
				
				@controller.send(:rebuild_available!)
			end
			
			def record(candidate, reason)
				@results << Result.new(
					candidate.resource,
					candidate.idle_period,
					reason,
					candidate.error
				)
			end
		end
	end
end
