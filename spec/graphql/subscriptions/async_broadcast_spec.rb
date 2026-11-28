# frozen_string_literal: true
require "spec_helper"
require "timeout"

# A one-shot synchronization aid used to make asynchronous broadcast
# computation deterministic. Worker threads block in `#wait` until the
# test thread calls `#release`. The number of threads currently blocked
# in `#wait` is exposed via `#waiting_count` so tests can synchronize on
# the exact point at which the shared query execution has started.
class BroadcastBlock
  def initialize
    @mutex = Mutex.new
    @condition = ConditionVariable.new
    @open = false
    @waiting_count = 0
  end

  # Block the calling (worker) thread until `#release` is called.
  def wait
    @mutex.synchronize do
      @waiting_count += 1
      begin
        @condition.wait(@mutex) until @open
      ensure
        @waiting_count -= 1
      end
    end
  end

  # Release every thread currently blocked in `#wait`.
  def release
    @mutex.synchronize do
      @open = true
      @condition.broadcast
    end
  end

  # Rearm the block so subsequent `#wait` calls block again.
  def rearm
    @mutex.synchronize { @open = false }
  end

  # Wait until exactly `count` worker threads are blocked in `#wait`.
  def wait_for_waiters(count)
    Timeout.timeout(5) do
      sleep(0.005) until @mutex.synchronize { @waiting_count >= count }
    end
  end
end

# Holds the `BroadcastBlock` currently in effect. Both the subscription
# resolvers and the backend go through this indirection so that each test
# can install a fresh block without redefining the schema.
class BroadcastBlockHolder
  attr_accessor :current

  def initialize(block)
    @current = block
  end

  def wait
    @current.wait
  end
end

# An in-memory subscriptions backend which evaluates each broadcastable
# fingerprint group asynchronously, on a dedicated worker thread. The
# shared query for a group is evaluated once, then its result is
# delivered to every subscriber that is still part of the group.
class AsyncInMemorySubscriptions < GraphQL::Subscriptions
  attr_reader :deliveries, :pushes, :execution_log, :events, :queries, :worker

  def initialize(schema:, block_holder:, **rest)
    super
    @block_holder = block_holder
    @mutex = Mutex.new
    @queries = {}
    # { topic => { fingerprint => [subscription_id, ...] } }
    @events = Hash.new { |h, k| h[k] = Hash.new { |h2, k2| h2[k2] = [] } }
    @deliveries = Hash.new { |h, k| h[k] = [] }
    # One entry per shared query that was actually evaluated.
    @execution_log = []
    @pushes = []
    @job_queue = Queue.new
    @enqueued_jobs = 0
    @processed_jobs = 0
    @worker = Thread.new { work_loop }
    @worker.abort_on_exception = true
  end

  def write_subscription(query, events)
    subscription_id = query.context[:subscription_id] = build_id
    @mutex.synchronize do
      @queries[subscription_id] = query
      events.each do |ev|
        @events[ev.topic][ev.fingerprint] << subscription_id
      end
    end
  end

  def read_subscription(subscription_id)
    query = @mutex.synchronize { @queries[subscription_id] }
    if query
      {
        query_string: query.query_string,
        operation_name: query.operation_name,
        variables: query.provided_variables,
        context: {
          socket: query.context[:socket],
          segment: query.context[:segment],
        },
      }
    else
      nil
    end
  end

  def delete_subscription(subscription_id)
    @mutex.synchronize do
      @queries.delete(subscription_id)
      @events.each do |topic, sub_ids_by_fp|
        sub_ids_by_fp.each do |fp, sub_ids|
          sub_ids.delete(subscription_id)
          if sub_ids.empty?
            sub_ids_by_fp.delete(fp)
            @events.delete(topic) if sub_ids_by_fp.empty?
          end
        end
      end
    end
  end

  # Enqueue one job per fingerprint group. Subscribers sharing a
  # fingerprint reuse the single result computed for that group.
  def execute_all(event, object)
    topic = event.topic
    fingerprints = @mutex.synchronize { @events[topic].keys }
    fingerprints.each do |fingerprint|
      @mutex.synchronize { @enqueued_jobs += 1 }
      @job_queue << [topic, fingerprint, event, object]
    end
  end

  def deliver(subscription_id, result)
    socket = @mutex.synchronize do
      query = @queries[subscription_id]
      query && query.context[:socket]
    end
    # The subscription may have been removed while the shared query was
    # being computed. Never deliver to a subscriber that is gone.
    return if socket.nil?
    @mutex.synchronize { @deliveries[socket] << result }
  end

  # Record which underlying query was evaluated, then run the update.
  def execute_update(subscription_id, event, object)
    @mutex.synchronize do
      query = @queries[subscription_id]
      @pushes << query.context[:socket] if query
    end
    super
  end

  # Wait until all jobs enqueued so far have been processed.
  def drain
    Timeout.timeout(5) do
      sleep(0.005) until @mutex.synchronize { @processed_jobs >= @enqueued_jobs }
    end
  end

  # Terminate the worker thread and wait for it to finish. Idempotent.
  def shutdown
    return unless @worker.alive?
    @job_queue << :stop
    @worker.join
  end

  # Reset all per-test state (the worker thread is reused).
  def reset
    @mutex.synchronize do
      @enqueued_jobs = 0
      @processed_jobs = 0
      @queries.clear
      @events.clear
      @deliveries.clear
      @execution_log.clear
      @pushes.clear
    end
  end

  private

  def work_loop
    loop do
      job = @job_queue.pop
      break if job == :stop
      process_job(job)
      @mutex.synchronize { @processed_jobs += 1 }
    end
  end

  def process_job(job)
    topic, fingerprint, event, object = job

    subscription_id = @mutex.synchronize do
      sub_ids = @events[topic][fingerprint]
      sub_ids && sub_ids.first
    end

    # Nobody is listening anymore (e.g. the whole group was cancelled
    # while the job was queued); there is nothing to compute.
    return if subscription_id.nil?

    # The shared query execution, performed once for the whole group.
    # The block makes its asynchronous progress deterministic.
    @block_holder.wait
    result = execute_update(subscription_id, event, object)
    return if result.nil?

    # Snapshot the current members of the group while holding the lock,
    # then deliver outside the lock (deliver itself needs the mutex).
    # Subscribers which were cancelled, or whose scope changed, while the
    # shared query was being computed are no longer present and get nothing.
    current_sub_ids = @mutex.synchronize do
      query = @queries[subscription_id]
      @execution_log << {
        topic: topic,
        fingerprint: fingerprint,
        socket: query && query.context[:socket],
      }
      (@events[topic][fingerprint] || []).dup
    end

    current_sub_ids.each { |sub_id| deliver(sub_id, result) }
  end
end

describe "GraphQL::Subscriptions async broadcasts" do
  # Resolver-level state.
  COUNTERS = Hash.new(0)
  COUNTERS_MUTEX = Mutex.new

  # The holder is constant for the schema's lifetime; each test installs
  # a fresh block on it so that no state leaks between tests.
  BLOCK_HOLDER = BroadcastBlockHolder.new(BroadcastBlock.new)

  class AsyncBroadcastSchema < GraphQL::Schema
    class Query < GraphQL::Schema::Object
      field :int, Integer, null: false
    end

    # A broadcastable, scope-aware subscription. Only subscribers with
    # exactly matching scope and arguments land in the same group.
    class NewsFlash < GraphQL::Schema::Subscription
      subscription_scope :segment
      argument :segment_id, ID, required: false

      field :headline, String, null: false

      def update(segment_id: nil)
        BLOCK_HOLDER.wait
        { headline: object[:headline] }
      end
    end

    # A broadcastable counter with no scope: identical queries always
    # share a result regardless of request context.
    class Counter < GraphQL::Schema::Subscription
      field :value, Integer, null: false

      def update
        BLOCK_HOLDER.wait
        value = COUNTERS_MUTEX.synchronize { COUNTERS[:counter] += 1 }
        { value: value }
      end
    end

    class Subscription < GraphQL::Schema::Object
      field :news_flash, subscription: NewsFlash
      field :counter, subscription: Counter
    end

    query(Query)
    subscription(Subscription)
    use AsyncInMemorySubscriptions, block_holder: BLOCK_HOLDER,
      broadcast: true, default_broadcastable: true
    use GraphQL::Execution::Next
  end

  let(:schema) { AsyncBroadcastSchema }
  let(:subscriptions) { schema.subscriptions }
  let(:block) { @block }

  before do
    COUNTERS_MUTEX.synchronize { COUNTERS.clear }
    @block = BroadcastBlock.new
    BLOCK_HOLDER.current = @block
    subscriptions.reset
  end

  after do
    @block.release
    subscriptions.drain
  end

  def exec_query(query_str, **options)
    schema.execute(query_str, **options)
  end

  def data_for(socket)
    subscriptions.deliveries[socket].map { |r| r["data"] }
  end

  describe "three subscriptions on one event" do
    let(:query_str) { "subscription { newsFlash { headline } }" }

    it "shares one broadcast result between matching clients and isolates the differently-scoped subscription" do
      # Two subscriptions with identical query, variables and scope:
      # they may reuse one broadcast result.
      res_1 = exec_query(query_str, context: { socket: "1", segment: "standard" })
      exec_query(query_str, context: { socket: "2", segment: "standard" })
      # The third subscription accesses a different scope, so it is kept
      # in its own fingerprint group despite the matching query string.
      res_3 = exec_query(query_str, context: { socket: "3", segment: "vip" })

      topic = res_1.context.namespace(:subscriptions)[:events].first.topic
      vip_topic = res_3.context.namespace(:subscriptions)[:events].first.topic
      refute_equal topic, vip_topic
      # The standard group holds two subscribers, the vip group one.
      assert_equal 2, subscriptions.events[topic].values.first.size
      assert_equal 1, subscriptions.events[vip_topic].values.first.size

      # One event update per scope.
      subscriptions.trigger(:news_flash, {}, { headline: "Standard" }, scope: "standard")
      subscriptions.trigger(:news_flash, {}, { headline: "VIP only" }, scope: "vip")

      # Two groups are computed asynchronously, one per scope. The single
      # worker processes them one at a time, so release after the first
      # group blocks, then rearm and wait for the second group to block.
      block.wait_for_waiters(1)
      block.release
      block.rearm
      block.wait_for_waiters(1)
      block.release
      subscriptions.drain

      # Two shared query runs total (one per group).
      assert_equal 2, subscriptions.execution_log.size
      assert_equal 2, subscriptions.pushes.size

      # Every active subscriber received exactly one update, and no more.
      assert_equal [1, 1, 1], %w[1 2 3].map { |socket| subscriptions.deliveries[socket].size }

      # Sockets 1 and 2 received the very same result object.
      result_1 = subscriptions.deliveries["1"].first
      result_2 = subscriptions.deliveries["2"].first
      assert_same result_1, result_2
      assert_equal({ "newsFlash" => { "headline" => "Standard" } }, result_1["data"])

      # Socket 3 got its own independently computed result.
      result_3 = subscriptions.deliveries["3"].first
      refute_same result_1, result_3
      assert_equal({ "newsFlash" => { "headline" => "VIP only" } }, result_3["data"])
    end
  end

  describe "cancelling a client while the shared query computes" do
    let(:query_str) { "subscription { counter { value } }" }

    it "does not deliver to the cancelled subscriber but still delivers the shared result to the other" do
      exec_query(query_str, context: { socket: "1" })
      res_2 = exec_query(query_str, context: { socket: "2" })

      subscriptions.trigger(:counter, {}, {})

      # The worker is now blocked inside the shared query execution.
      # Cancel one of the two clients before it completes.
      block.wait_for_waiters(1)
      subscriptions.delete_subscription(res_2.context[:subscription_id])
      assert_empty subscriptions.deliveries["2"]

      block.release
      subscriptions.drain

      # The shared query was evaluated only once...
      assert_equal 1, subscriptions.execution_log.size
      assert_equal 1, subscriptions.pushes.size

      # ...and only the still-subscribed client receives it.
      assert_equal 1, subscriptions.deliveries["1"].size
      assert_equal({ "counter" => { "value" => 1 } },
        subscriptions.deliveries["1"].first["data"])
      assert_empty subscriptions.deliveries["2"]

      # The cancelled client is fully gone from the registry.
      assert_nil subscriptions.read_subscription(res_2.context[:subscription_id])
    end
  end

  describe "switching scope while the shared query computes" do
    let(:query_str) { "subscription { newsFlash { headline } }" }

    it "skips the subscriber whose scope no longer matches the broadcast group" do
      exec_query(query_str, context: { socket: "1", segment: "standard" })
      res_2 = exec_query(query_str, context: { socket: "2", segment: "standard" })
      exec_query(query_str, context: { socket: "3", segment: "vip" })

      # Trigger only the "standard" scope group.
      subscriptions.trigger(:news_flash, {}, { headline: "Breaking" }, scope: "standard")

      block.wait_for_waiters(1)
      # Socket 2 leaves the "standard" scope while the shared query is
      # still in flight.
      subscriptions.delete_subscription(res_2.context[:subscription_id])

      block.release
      subscriptions.drain

      # Only the "standard" group was triggered and computed.
      assert_equal 1, subscriptions.execution_log.size

      # Socket 1 gets the shared result; socket 2 gets nothing; the
      # differently-scoped socket 3 was never part of this broadcast.
      assert_equal [{ "newsFlash" => { "headline" => "Breaking" } }], data_for("1")
      assert_empty subscriptions.deliveries["2"]
      assert_empty subscriptions.deliveries["3"]
    end
  end

  describe "the same event name with different variables" do
    let(:query_str) do
      <<~GRAPHQL
        subscription($id: ID!) {
          newsFlash(segmentId: $id) { headline }
        }
      GRAPHQL
    end

    it "computes one broadcast per distinct variable set and delivers each subscriber its own result" do
      exec_query(query_str, context: { socket: "1", segment: "s" }, variables: { "id" => "100" })
      exec_query(query_str, context: { socket: "2", segment: "s" }, variables: { "id" => "100" })
      exec_query(query_str, context: { socket: "3", segment: "s" }, variables: { "id" => "200" })

      # Same event name, but the variable sets differ.
      subscriptions.trigger(:news_flash, { segment_id: "100" }, { headline: "One hundred" }, scope: "s")
      subscriptions.trigger(:news_flash, { segment_id: "200" }, { headline: "Two hundred" }, scope: "s")

      # Two distinct variable groups are computed asynchronously. The
      # single worker handles them one at a time, so gate each group.
      block.wait_for_waiters(1)
      block.release
      block.rearm
      block.wait_for_waiters(1)
      block.release
      subscriptions.drain

      # Two distinct fingerprints -> two shared query executions.
      assert_equal 2, subscriptions.execution_log.size
      assert_equal 2, subscriptions.pushes.size
      # Each active subscriber got exactly its own update and nothing else.
      assert_equal [1, 1, 1], %w[1 2 3].map { |socket| subscriptions.deliveries[socket].size }

      # Sockets 1 and 2 share the "100" result...
      assert_same subscriptions.deliveries["1"].first, subscriptions.deliveries["2"].first
      assert_equal [{ "newsFlash" => { "headline" => "One hundred" } }], data_for("1")
      assert_equal [{ "newsFlash" => { "headline" => "One hundred" } }], data_for("2")

      # ...and socket 3 receives only its own "200" result.
      assert_equal [{ "newsFlash" => { "headline" => "Two hundred" } }], data_for("3")
    end
  end
end

# Don't leak the backend's worker thread once the whole file is done.
Minitest.after_run do
  AsyncBroadcastSchema.subscriptions.shutdown
end
