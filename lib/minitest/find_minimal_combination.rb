#!/usr/bin/ruby -w

##
# Finds the minimal combination of a collection of items that satisfy
# +test+.

class ComboFinder
  ##
  # Number of extra bounded samples used by the evidence-backed entry
  # point. Two total observations are enough to resolve the common
  # "missed once, then reproduced" intermittent case without turning a
  # one-shot minimizer into an unbounded retry loop.

  DEFAULT_RECHECKS = 1

  ##
  # One invocation of the user-supplied judge for an ordered candidate.

  class Trial
    attr_reader :candidate, :attempt, :verdict, :error
    attr_reader :error_class, :error_message

    def initialize candidate, attempt, verdict, error = nil
      @candidate     = candidate.dup.freeze
      @attempt       = attempt
      @verdict       = verdict
      @error         = error
      @error_class   = error.respond_to?(:class) ? error.class.name : nil
      @error_message = error ? readable_message(error) : nil
    end

    def self.error candidate, attempt, error
      new candidate, attempt, :error, error
    end

    def hit?;   verdict == :hit;   end
    def miss?;  verdict == :miss;  end
    def error?; verdict == :error; end

    def to_h
      h = { candidate: candidate, attempt: attempt, verdict: verdict }
      h[:error_class]   = error_class   if error_class
      h[:error_message] = error_message if error_message
      h
    end

    private

    def readable_message error
      message = error.message.to_s.lines.first.to_s.strip
      message.empty? ? error.class.name.to_s : message[0, 200]
    rescue StandardError
      error.class.name.to_s
    end
  end

  ##
  # The ordered attempts made for one ordered candidate.

  class Observation
    attr_reader :candidate, :trials

    def initialize candidate
      @candidate = candidate.dup.freeze
      @trials    = []
    end

    def << trial
      @trials << trial
      self
    end

    def attempts; trials.size;        end
    def hit?;    trials.any?(&:hit?); end
    def misses;  trials.select(&:miss?);  end
    def hits;    trials.select(&:hit?);   end
    def errors;  trials.select(&:error?); end
    def verdicts; trials.map(&:verdict);  end

    ##
    # One-based positions among this candidate's trials where the target
    # failure was actually observed.

    def hit_trial_numbers
      trials.each_with_index.filter_map { |trial, index| index + 1 if trial.hit? }
    end
  end

  ##
  # Cache and evidence are partitioned by a scope key. In bisect runs the
  # key binds the random seed to the located failure identity and search
  # polarity; a miss recorded in one scope is never reused in another.

  class Scope
    attr_reader :key, :seen, :observations, :trials

    def initialize key
      @key          = key
      @seen         = {}
      @observations = {}
      @trials       = []
      @reached_at   = {}
    end

    def observation_for candidate
      @observations[candidate] ||= Observation.new(candidate)
    end

    def record trial
      observation_for(trial.candidate) << trial
      @trials << trial
      @reached_at[trial.candidate] = trial.attempt
      trial
    end

    ##
    # Record that a parent candidate was a full negative within a given
    # attempt budget. Legacy single-pass searches use this to prune the
    # parent's slices; re-checking searches do not, because one negative
    # sample is exactly what an intermittent failure can produce.

    def mark_negative candidate, budget
      @seen[candidate] = true
      @reached_at[candidate] = budget if budget > @reached_at.fetch(candidate, 0)
    end

    def mark_hit candidate
      @seen[candidate] = true
    end

    ##
    # How a previously-recorded entry can be reused for a search with
    # +max_attempts+ total observations per candidate.

    def replay candidate, max_attempts
      observation = @observations[candidate]

      return :hit if observation&.hit?

      reached = @reached_at.fetch(candidate, 0)
      return :negative if @seen[candidate] && reached >= max_attempts
      return :unresolved if observation && observation.attempts >= max_attempts

      :partial
    end

    def self.key_for seed: nil, failures: nil, mode: nil, failure: nil, failure_type: nil, **rest
      failures ||= failure || failure_type || rest[:failures] || rest[:failure] ||
                   rest[:failure_type] || rest[:target]
      seed ||= rest[:random_seed]

      failure_key = Array(failures).flatten.map(&:to_s).reject(&:empty?).sort
      [seed, failure_key, mode.to_s]
    end

    def self.normalize scope
      return key_for if scope.nil?
      return scope if scope.is_a?(Array)

      unless scope.is_a?(Hash)
        return scope
      end

      key_for(
        seed:         scope[:seed] || scope["seed"] ||
                      scope[:random_seed] || scope["random_seed"],
        failures:     scope[:failures] || scope["failures"],
        failure:      scope[:failure] || scope["failure"],
        failure_type: scope[:failure_type] || scope["failure_type"],
        mode:         scope[:mode] || scope["mode"] ||
                      scope[:polarity] || scope["polarity"]
      )
    end
  end

  ##
  # A set of independently scoped caches. Inject the same Cache into
  # several searches when state is shared but seed/failure scopes must
  # stay isolated.

  class Cache
    def initialize
      @scopes = {}
    end

    def scope_for key
      @scopes[key] ||= Scope.new(key)
    end

    def scopes; @scopes.values; end

    def clear
      @scopes.clear
      self
    end
  end

  ##
  # Result returned by the evidence-backed entry point.

  class Report
    attr_reader :combination, :scope, :rechecks, :observations, :winner, :trials

    def initialize combination:, scope:, rechecks:, observations:, winner: nil, trials: []
      @combination  = combination
      @scope        = scope
      @rechecks     = rechecks
      @observations = observations
      @winner       = winner
      @trials       = trials
    end

    def max_attempts; rechecks + 1; end
    def attempt_count; trials.size; end
    alias trial_count attempt_count

    ##
    # A finite re-checked search is conclusive only when the settled
    # combination itself was observed to trigger the target and no
    # candidate was left with an unresolved unrelated error.

    def conclusive?
      max_attempts >= 2 && !!winner&.hit? && !unresolved_errors?
    end

    alias confirmed? conclusive?

    def inconclusive?; !conclusive?; end
    def undetermined?; !conclusive?; end

    def status; conclusive? ? :confirmed : :inconclusive; end
    def determination; conclusive? ? "confirmed" : "undetermined"; end

    def reason
      return nil if conclusive?

      if max_attempts < 2
        "budget allowed only the first run (rechecks=#{rechecks}); " \
          "a single negative observation cannot prove an intermittent " \
          "combination innocent"
      elsif winner.nil? || !winner.hit?
        "the settled combination was not observed to trigger the target failure"
      else
        "an unrelated judge error was recorded without a confirming target hit"
      end
    end

    ##
    # Each candidate for which the target was actually observed, together
    # with the one-based trial positions of those observations.

    def hit_evidence
      observations.select(&:hit?).map do |observation|
        {
          candidate:  observation.candidate,
          hit_trials: observation.hit_trial_numbers,
          attempts:   observation.attempts
        }
      end
    end

    alias observations_of_failure hit_evidence

    ##
    # Candidates that did not receive the requested number of usable
    # samples: a single-pass negative, a candidate still short of the
    # budget, or one whose only extra samples raised unrelated errors.

    def insufficient_evidence
      observations.reject(&:hit?).select do |observation|
        max_attempts < 2 ||
          observation.attempts < max_attempts ||
          observation.errors.any?
      end.map(&:candidate)
    end

    alias under_tested insufficient_evidence

    def error_trials
      trials.select(&:error?).map(&:to_h)
    end

    def to_h
      {
        status:                status,
        determination:         determination,
        conclusive:            conclusive?,
        reason:                reason,
        combination:           combination,
        scope:                 scope&.key,
        rechecks:              rechecks,
        max_attempts:          max_attempts,
        attempts:              attempt_count,
        hit_evidence:          hit_evidence,
        insufficient_evidence: insufficient_evidence,
        error_trials:          error_trials,
        observations:          observations.map do |observation|
          {
            candidate:  observation.candidate,
            attempts:   observation.attempts,
            verdicts:   observation.verdicts,
            hit_trials: observation.hit_trial_numbers
          }
        end
      }
    end

    def summary
      out = ["Minimal combination: #{combination.inspect} (#{status})"]

      hit_evidence.each do |evidence|
        out << "  target failure observed for #{evidence[:candidate].inspect} " \
               "on trial(s) #{evidence[:hit_trials].inspect}"
      end

      insufficient_evidence.each do |candidate|
        out << "  insufficient evidence for #{candidate.inspect}"
      end

      error_trials.each do |trial|
        out << "  unrelated judge error: #{trial[:error_class]}: " \
               "#{trial[:error_message]}"
      end

      out << "  note: #{reason}" if reason
      out.join("\n")
    end

    private

    def unresolved_errors?
      observations.any? { |observation|
        observation.errors.any? && !observation.hit?
      }
    end
  end

  ##
  # Find the minimal combination of a collection of items that satisfy
  # +test+.
  #
  # If you think of the collection as a binary tree, this algorithm
  # does a breadth first search of the combinations that satisfy
  # +test+.
  #--
  #  level   collection
  #
  #  0          A
  #  1      B       C
  #  2    D   E   F   G
  #  3   1 2 3 4 5 6 7 8
  #
  # This assumes that A has already been tested and you're now trying
  # to reduce the match. Starting at level 1, test B & C separately.
  # If either test positive, reduce the search space accordingly. If
  # not, step down to level 2 and search w/ finer granularity (ie, DF,
  # DG, EF--DE and FG were already tested as B & C). Repeat until a
  # minimal combination is found.

  def find_minimal_combination ary, rechecks: DEFAULT_RECHECKS, scope: nil,
                                cache: nil, attempts: nil, retries: nil,
                                recheck: nil,
                                max_attempts: nil, seed: nil, failures: nil,
                                failure: nil, failure_type: nil, mode: nil,
                                rescue_errors: nil, **options, &test
    rechecks = normalize_rechecks(
      recheck || rechecks, attempts, retries, max_attempts
    )

    scope_key   = combined_scope(
      scope,
      seed:         seed,
      failures:     failures,
      failure:      failure,
      failure_type: failure_type,
      mode:         mode
    )
    cache_store = cache.is_a?(Cache) ? cache : Cache.new
    scope_store = cache_store.scope_for(scope_key)
    seen        = scope_store.seen
    max_tries   = rechecks + 1
    prune       = rechecks.zero?
    rescue_errors = rechecks.positive? if rescue_errors.nil?

    d "Total number of culprits: #{ary.size}"
    d "Rechecks per candidate: #{rechecks}"
    d "Scope: #{scope_key.inspect}"

    level, n_combos = 1, 1

    loop do
      size = 2 ** (Math.log(ary.size) / Math.log(2)).round
      divs = 2 ** level
      done = divs >= size
      divs = size if done

      subsections = ary.each_slice(size/divs).to_a.combination(n_combos)

      d
      d "# new round!"
      d "#   of subsections in this round: #{subsections.to_a.size}"
      d

      found = subsections.find { |a|
        b = a.flatten
        replay = scope_store.replay(b, max_tries)

        next if seen[b] && (replay == :negative || replay == :unresolved)

        if seen[b] && replay == :hit then
          d "#   cached hit for #{b.size} at level #{level} / combo #{n_combos}"
          true
        else
          d "#   trying #{b.size} at level #{level} / combo #{n_combos}"
          trial = evaluate_candidate(
            b, max_tries, scope_store,
            rescue_errors: rescue_errors,
            force: !seen[b],
            &test
          )
          cache_result trial.hit?, b, seen, scope_store,
                         budget: max_tries, prune: prune
        end
      }

      if found then
        ary = found.flatten
        break if done

        seen.delete ary

        d "#   FOUND!"
        d "#     search space size = #{ary.size}"
        d "#     resetting level and n_combos to 1"

        level = n_combos = 1
      else
        if done then
          n_combos += 1
          d "#   increasing n_combos to #{n_combos}"
          break if n_combos > size
        else
          level += 1
          n_combos = level
          d "#   setting level to #{level} and n_combos to #{n_combos}"
        end
      end
    end

    ary
  end

  ##
  # Run the same ordered search and return a {Report} containing the
  # actual target-failure observations and candidates that still lack
  # enough samples to rule out intermittency.

  def find_minimal_combination_with_evidence ary, rechecks: DEFAULT_RECHECKS,
                                              scope: nil, cache: nil,
                                              attempts: nil, retries: nil,
                                              recheck: nil,
                                              max_attempts: nil, seed: nil,
                                              failures: nil, failure: nil,
                                              failure_type: nil, mode: nil,
                                              **options, &test
    rechecks = normalize_rechecks(
      recheck || rechecks, attempts, retries, max_attempts
    )
    cache_store = cache.is_a?(Cache) ? cache : Cache.new
    scope_key = combined_scope(
      scope,
      seed:         seed,
      failures:     failures,
      failure:      failure,
      failure_type: failure_type,
      mode:         mode
    )

    combination = find_minimal_combination(
      ary,
      rechecks:      rechecks,
      scope:         scope_key,
      cache:         cache_store,
      rescue_errors: true,
      **options,
      &test
    )

    scope_store = cache_store.scope_for(scope_key)
    winner      = scope_store.observations[combination]

    Report.new(
      combination:  combination,
      scope:        scope_store,
      rechecks:     rechecks,
      observations: scope_store.observations.values,
      winner:       winner,
      trials:       scope_store.trials
    )
  end

  alias find_minimal_combination_with_rechecks find_minimal_combination_with_evidence

  def normalize_rechecks rechecks, attempts, retries, max_attempts # :nodoc:
    rechecks = attempts - 1 if attempts
    rechecks = retries if retries
    rechecks = max_attempts - 1 if max_attempts

    rechecks = Integer(rechecks)
    raise ArgumentError, "rechecks must be >= 0" if rechecks.negative?
    rechecks
  end

  def combined_scope scope, **parts # :nodoc:
    extras = parts.reject { |_, value| value.nil? }

    if scope.is_a? Hash
      scope = scope.merge(extras)
    elsif scope.nil?
      scope = extras
    end

    Scope.normalize(scope)
  end

  def d s = "" # :nodoc:
    warn s if ENV["MTB_DEBUG"]
  end

  def evaluate_candidate candidate, max_tries, scope_store,
                         rescue_errors:, force: false, &test # :nodoc:
    observation = scope_store.observations[candidate]
    start       = observation ? observation.attempts : 0
    max_tries   = start + 1 if force && start >= max_tries
    trial       = observation&.trials&.last

    start.upto(max_tries - 1) do |index|
      trial = run_trial(
        candidate, index + 1, rescue_errors: rescue_errors, &test
      )
      scope_store.record trial
      break if trial.hit?
    end

    trial
  end

  def run_trial candidate, attempt, rescue_errors:, &test # :nodoc:
    value = test.call(candidate)
    Trial.new candidate, attempt, value ? :hit : :miss
  rescue StandardError => error
    raise unless rescue_errors
    Trial.error candidate, attempt, error
  end

  ##
  # Cache a completed trial. In the legacy one-sample mode, a negative
  # parent also marks its slices seen, which is the historical performance
  # optimization. With re-checks enabled that inference is unsafe and is
  # deliberately disabled.

  def cache_result result, data, cache, scope = nil,
                   budget: 1, prune: true # :nodoc:
    if result then
      scope&.mark_hit data
      cache[data] = true
      return result
    end

    scope&.mark_negative data, budget
    cache[data] = true

    return result unless prune

    unless data.size > 128
      max = data.size
      subdiv = 2
      until subdiv >= max do
        data.each_slice(max / subdiv) do |sub_data|
          cache[sub_data] = true
          scope&.mark_negative sub_data, budget
        end
        subdiv *= 2
      end
    end

    result
  end
end

class Array # :nodoc:
  ##
  # Find the minimal combination of a collection of items that satisfy +test+.
  #
  # The Array entry keeps the legacy single-sample default so ordinary,
  # deterministic callers pay no re-check cost. Pass +rechecks: N+ to
  # make N additional bounded observations for candidates that missed.
  # Use #find_minimal_combination_with_evidence to get the observation
  # ledger as well as the ordered combination.

  def find_minimal_combination rechecks: 0, **options, &test
    ComboFinder.new.find_minimal_combination(
      self, rechecks: rechecks, **options, &test
    )
  end

  def find_minimal_combination_with_evidence rechecks: ComboFinder::DEFAULT_RECHECKS,
                                             **options, &test
    ComboFinder.new.find_minimal_combination_with_evidence(
      self, rechecks: rechecks, **options, &test
    )
  end

  alias find_minimal_combination_with_rechecks find_minimal_combination_with_evidence

  def find_minimal_combination_and_count rechecks: 0, **options, &test
    count = 0

    found = find_minimal_combination(
      rechecks: rechecks, **options
    ) do |candidate|
      count += 1
      test.call candidate
    end

    return found, count
  end
end
