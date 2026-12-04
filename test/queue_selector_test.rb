require 'minitest/autorun'

$LOAD_PATH.unshift File.expand_path('../lib', __dir__)
require 'resque'

# A local, finite stand-in for Redis-backed reservation. Each queue holds an
# explicit list of jobs; once exhausted it returns nil (an empty read). It
# records every probe so the tests can tell a genuine claim apart from a
# "just looked" read.
class FiniteReserve
  def initialize(stocks)
    @stocks = stocks
    @probes = Hash.new(0)
  end

  def call(queue)
    @probes[queue] += 1
    jobs = @stocks[queue]
    return nil if jobs.nil? || jobs.empty?

    jobs.shift
  end

  def probes_for(queue)
    @probes[queue]
  end

  def total_probes
    @probes.values.sum
  end

  def refill(queue, count)
    @stocks[queue] ||= []
    count.times { @stocks[queue] << :"job_on_#{queue}" }
  end

  def to_proc
    method(:call).to_proc
  end
end

describe Resque::QueueSelector do
  it "builds the strict selector by default" do
    assert_kind_of Resque::QueueSelector::StrictPriority,
                   Resque::QueueSelector.build
  end

  it "rejects an unknown strategy instead of silently changing behavior" do
    error = assert_raises(ArgumentError) do
      Resque::QueueSelector.build(:round_robinish)
    end
    assert_match(/unknown queue selector strategy/, error.message)
  end

  it "parses a JSON weight map and ignores a blank one" do
    assert_equal({ "fast" => 2, "slow" => 1 },
                 Resque::QueueSelector.load_weights('{"fast":2,"slow":1}'))
    assert_equal({}, Resque::QueueSelector.load_weights(nil))
    assert_equal({}, Resque::QueueSelector.load_weights("  "))

    assert_raises(ArgumentError) do
      Resque::QueueSelector.load_weights('[1, 2]')
    end
  end

  it "rejects non-positive weights" do
    assert_raises(ArgumentError) do
      Resque::QueueSelector::WeightedRoundRobin.new("slow" => 0)
    end
    assert_raises(ArgumentError) do
      Resque::QueueSelector::WeightedRoundRobin.new("slow" => -1)
    end
  end
end

describe "Resque::QueueSelector::StrictPriority" do
  it "always picks the first candidate holding a job" do
    selector = Resque::QueueSelector::StrictPriority.new
    reserve = FiniteReserve.new("fast" => Array.new(6, :f),
                                "slow" => Array.new(3, :s))
    picked = []

    6.times do
      job = selector.select(%w[fast slow], &reserve)
      refute_nil job
      picked << job
    end

    assert_equal [:f] * 6, picked
    assert_equal 0, reserve.probes_for("slow")
  end

  it "returns nil without fabricating a job when every queue is empty" do
    selector = Resque::QueueSelector::StrictPriority.new
    reserve = FiniteReserve.new("fast" => [], "slow" => [])

    assert_nil selector.select(%w[fast slow], &reserve)
    assert_equal 1, reserve.probes_for("fast")
    assert_equal 1, reserve.probes_for("slow")
  end
end

describe "Resque::QueueSelector::WeightedRoundRobin" do
  def build_selector
    Resque::QueueSelector::WeightedRoundRobin.new("fast" => 2, "slow" => 1)
  end

  it "honors a 2:1 target weight over a sustained run" do
    selector = build_selector
    reserve = FiniteReserve.new("fast" => Array.new(100, :f),
                                "slow" => Array.new(100, :s))
    order = []

    12.times { order << selector.select(%w[fast slow], &reserve) }

    assert_equal 8, selector.claims["fast"]
    assert_equal 4, selector.claims["slow"]
    assert_equal %i[f s f f s f f s f f s f], order
  end

  it "keeps the discrepancy inside one weight window at every prefix" do
    selector = build_selector
    reserve = FiniteReserve.new("fast" => Array.new(300, :f),
                                "slow" => Array.new(300, :s))

    300.times do
      selector.select(%w[fast slow], &reserve)
      fast_share = Rational(selector.claims["fast"], 2)
      slow_share = Rational(selector.claims["slow"], 1)
      assert((fast_share - slow_share).abs <= 1,
             "weight window violated: #{selector.claims.inspect}")
    end

    assert_equal 200, selector.claims["fast"]
    assert_equal 100, selector.claims["slow"]
  end

  it "does not count an empty read and still serves a refilled slow queue" do
    selector = build_selector
    reserve = FiniteReserve.new("fast" => Array.new(10, :f), "slow" => [])

    4.times { selector.select(%w[fast slow], &reserve) }

    assert_equal 4, selector.claims["fast"]
    assert_equal 0, selector.claims["slow"]
    assert_operator reserve.probes_for("slow"), :>=, 1

    reserve.refill("slow", 3)
    job = selector.select(%w[fast slow], &reserve)

    assert_equal :job_on_slow, job
    assert_equal 1, selector.claims["slow"]
    assert_equal 4, selector.claims["fast"], "fast quota must not be rewritten"
  end

  it "returns nil and changes no counters when every queue is empty" do
    selector = build_selector
    reserve = FiniteReserve.new("fast" => [], "slow" => [])

    assert_nil selector.select(%w[fast slow], &reserve)
    assert_equal({}, selector.claims.reject { |_, count| count.zero? })
    assert_equal 1, reserve.probes_for("fast")
    assert_equal 1, reserve.probes_for("slow")
  end

  it "collapses duplicate candidate entries into one probe and one count" do
    selector = build_selector
    reserve = FiniteReserve.new("fast" => [:f])

    job = selector.select(%w[fast fast slow], &reserve)

    refute_nil job
    assert_equal 1, reserve.probes_for("fast")
    assert_equal 1, selector.claims["fast"]
  end

  it "gives a newly joined queue a fresh cursor without washing existing quota" do
    selector = build_selector
    reserve = FiniteReserve.new("fast" => Array.new(20, :f),
                                "slow" => Array.new(20, :s))

    6.times { selector.select(%w[fast slow], &reserve) }
    assert_equal({ "fast" => 4, "slow" => 2 }, selector.claims.dup)

    reserve.refill("early", 10)
    picked = selector.select(%w[early fast slow], &reserve)

    assert_equal :job_on_early, picked
    assert_equal 4, selector.claims["fast"], "existing fast quota is preserved"
    assert_equal 2, selector.claims["slow"], "existing slow quota is preserved"
    assert_equal 1, selector.claims["early"]
  end

  it "expires the cursor of a queue that leaves the membership" do
    selector = build_selector
    reserve = FiniteReserve.new("fast" => Array.new(10, :f),
                                "slow" => Array.new(10, :s),
                                "gone" => [:g])

    3.times { selector.select(%w[fast gone slow], &reserve) }
    assert_includes selector.claims.keys, "gone"

    selector.reconcile(%w[fast slow])

    refute_includes selector.claims.keys, "gone"
    assert_equal 0, selector.claims["gone"], "a returning queue restarts at zero"
  end

  it "migrates surviving cursors on a configuration reload and expires the rest" do
    old = build_selector
    reserve = FiniteReserve.new("fast" => Array.new(20, :f),
                                "slow" => Array.new(20, :s),
                                "gone" => [:g])
    3.times { old.select(%w[fast gone slow], &reserve) }

    reloaded = Resque::QueueSelector::WeightedRoundRobin.new("fast" => 3,
                                                             "slow" => 1)
    reloaded.migrate(old, %w[fast slow])

    assert_equal old.claims["fast"], reloaded.claims["fast"]
    assert_equal old.claims["slow"], reloaded.claims["slow"]
    refute_includes reloaded.claims.keys, "gone"
    assert_equal 3, reloaded.weight_for("fast")
  end

  it "resolves weights through glob patterns and falls back to one" do
    selector = Resque::QueueSelector::WeightedRoundRobin.new("*_heavy" => 4)

    assert_equal 4, selector.weight_for("fast_heavy")
    assert_equal 1, selector.weight_for("slow")
  end

  it "lets a glob weight drive selection and prefers exact matches" do
    selector = Resque::QueueSelector::WeightedRoundRobin.new(
      "fast" => 5,
      "*_heavy" => 3
    )
    reserve = FiniteReserve.new("fast" => Array.new(10, :f),
                                "bulk_heavy" => Array.new(10, :b),
                                "slow" => Array.new(10, :s))

    # Give every queue one claim so ratios differ rather than tie-breaking
    # purely on name during the first round.
    %w[bulk_heavy fast slow].each { |queue| selector.claims[queue] = 1 }

    first = selector.select(%w[bulk_heavy fast slow], &reserve)
    assert_equal :f, first, "exact high-weight queue has the smallest ratio"

    second = selector.select(%w[bulk_heavy fast slow], &reserve)
    assert_equal :b, second, "glob-weighted queue precedes the default-weight one"
  end
end

describe "Resque::Worker queue scheduling" do
  # Worker with an in-memory queue list stand-in so glob/negation expansion can
  # be exercised without Redis.
  class GlobWorker < Resque::Worker
    def initialize(queue_list, known_queues)
      super(*queue_list)
      @known_queues = known_queues
    end

    def queues
      if @has_dynamic_queues
        @queues.map { |pattern| glob_match(@known_queues, pattern) }.flatten.uniq
      else
        @queues
      end
    end
  end

  before do
    @worker = Resque::Worker.new("fast", "slow")
    @reserve = FiniteReserve.new("fast" => Array.new(20, :f),
                                 "slow" => Array.new(20, :s))
    reserve = @reserve
    @worker.define_singleton_method(:reserve_job) { |queue| reserve.call(queue) }
  end

  it "keeps strict priority behavior by default and when configured" do
    picked = []
    5.times { picked << @worker.reserve }

    assert_equal [:f] * 5, picked
    assert_equal 0, @reserve.probes_for("slow")

    @worker.configure_queue_scheduling(strategy: :priority)
    picked = []
    3.times { picked << @worker.reserve }

    assert_equal [:f] * 3, picked
  end

  it "fairly shares fast and slow at 2:1 through the worker entry point" do
    @worker.configure_queue_scheduling(strategy: :fair,
                                       weights: { "fast" => 2, "slow" => 1 })

    picked = []
    12.times { picked << @worker.reserve }

    assert_equal 8, picked.count(:f)
    assert_equal 4, picked.count(:s)
  end

  it "does not fabricate a job when every probed queue is empty" do
    empty = FiniteReserve.new("fast" => [], "slow" => [])
    @worker.define_singleton_method(:reserve_job) { |queue| empty.call(queue) }
    @worker.configure_queue_scheduling(strategy: :fair,
                                       weights: { "fast" => 2, "slow" => 1 })

    assert_nil @worker.reserve

    selector = @worker.instance_variable_get(:@queue_selector)
    assert selector.claims.values.all?(&:zero?)
  end

  it "reads strategy and weights from environment variables" do
    begin
      ENV["RESQUE_QUEUE_STRATEGY"] = "wrr"
      ENV["RESQUE_QUEUE_WEIGHTS"] = '{"fast":2,"slow":1}'
      configured = Resque::Worker.new("fast", "slow")

      assert_equal "wrr", configured.queue_strategy
      assert_equal({ "fast" => 2, "slow" => 1 }, configured.queue_weights)
    ensure
      ENV.delete("RESQUE_QUEUE_STRATEGY")
      ENV.delete("RESQUE_QUEUE_WEIGHTS")
    end
  end

  it "preserves claim cursors when reloading weights of a running fair worker" do
    @worker.configure_queue_scheduling(strategy: :fair,
                                       weights: { "fast" => 2, "slow" => 1 })
    6.times { @worker.reserve }
    selector = @worker.instance_variable_get(:@queue_selector)
    before = selector.claims.dup

    @worker.configure_queue_scheduling(weights: { "fast" => 3, "slow" => 1 })

    reloaded = @worker.instance_variable_get(:@queue_selector)
    assert_equal before, reloaded.claims.slice(*before.keys)
    assert_equal 3, reloaded.weight_for("fast")
  end

  it "starts fairness from zero on a fresh process (restart has no saved cursor)" do
    @worker.configure_queue_scheduling(strategy: :fair,
                                       weights: { "fast" => 2, "slow" => 1 })
    6.times { @worker.reserve }

    restarted = Resque::Worker.new("fast", "slow")
    restarted.configure_queue_scheduling(strategy: :fair,
                                         weights: { "fast" => 2, "slow" => 1 })

    assert_equal({}, restarted.instance_variable_get(:@queue_selector).claims
                                            .reject { |_, count| count.zero? })
  end

  it "keeps a negated glob excluded after membership changes and dedupes queues" do
    known = %w[fast alpha beta slow].sort
    worker = GlobWorker.new(["*", "!slow"], known)
    reserve = FiniteReserve.new("fast" => [:f], "alpha" => [:a],
                                "beta" => [:b], "slow" => [:s])
    worker.define_singleton_method(:reserve_job) { |queue| reserve.call(queue) }
    worker.configure_queue_scheduling(strategy: :fair)

    3.times { worker.reserve }

    assert_equal 0, reserve.probes_for("slow"), "explicit exclusion still applies"
    assert_nil worker.reserve, "no fabricated job once the live queues drain"
  end
end
