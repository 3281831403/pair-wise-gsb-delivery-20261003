# frozen_string_literal: true

$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))

require "minitest/autorun"
require "redis"
require "redis/distributed"
require_relative "../support/himport_fake_node.rb"

# These tests never open a socket: two HimportFakeNode instances stand in for the two ring
# nodes and each keeps its own inspectable command log. That lets the rotation protocol's
# prepare/publish ordering, per-connection acknowledgements and partial-failure retries be
# asserted directly instead of through an external Redis.
class TestDistributedHimportRotation < Minitest::Test
  FIELDSET = "users"
  OLD_FIELDS = %w[name email].freeze
  NEW_FIELDS = %w[email name].freeze

  def setup
    @node_a = HimportFakeNode.new("node-a")
    @node_b = HimportFakeNode.new("node-b")
    @ring = build_ring(@node_a, @node_b)
    @key_a = key_routed_to(0)
    @key_b = key_routed_to(1)
  end

  def test_prepare_then_publish_switches_both_nodes_together
    publish_initial_generation

    ready = @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    assert ready
    assert @ring.himport_rotation_ready?(FIELDSET)

    generation = @ring.publish_himport_rotation(FIELDSET)
    assert_equal 2, generation

    # Both logs show the same new definition being PREPAREd under generation 2 before any
    # generation-2 SET could take effect, and the old generation-1 fieldset is untouched.
    [@node_a, @node_b].each do |node|
      assert_equal [
        ["__redis_rb_rotation__users:1", OLD_FIELDS],
        ["__redis_rb_rotation__users:2", NEW_FIELDS],
      ], node.prepare_commands
    end

    @ring.himport_set(@key_a, FIELDSET, %w[alice a@example.com])
    paired = @node_a.set_commands.last.last
    assert_equal({ "email" => "alice", "name" => "a@example.com" }, paired)
  end

  def test_partial_failure_does_not_publish_and_retry_only_prepares_the_rejecting_node
    publish_initial_generation
    gen2_name = "__redis_rb_rotation__users:2"
    @node_b.reject_prepare!(gen2_name)

    assert_raises(Redis::CommandError) do
      @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    end

    # A accepted, B rejected: the new layout is not a valid publish, and SETs still land on
    # the original generation-1 field order.
    refute @ring.himport_rotation_ready?(FIELDSET)
    assert_raises(Redis::Distributed::HimportRotationNotReady) do
      @ring.publish_himport_rotation(FIELDSET)
    end

    @ring.himport_set(@key_b, FIELDSET, %w[bob b@example.com])
    assert_equal({ "name" => "bob", "email" => "b@example.com" },
                 @node_b.set_commands.last.last)

    # Retry on B only. A is not asked to prepare generation 2 a second time.
    ready = @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    assert ready
    # B's log keeps the rejected first attempt followed by the successful retry; A was never
    # asked to redo generation 2.
    # Generation 2 specifically: B logged the rejected attempt plus the successful retry,
    # while A was never asked to prepare it a second time.
    assert_equal [
      [gen2_name, NEW_FIELDS],
      [gen2_name, NEW_FIELDS],
    ], @node_b.prepare_commands.select { |(name, _)| name == gen2_name }
    assert_equal [[gen2_name, NEW_FIELDS]],
                 @node_a.prepare_commands.select { |(name, _)| name == gen2_name }
    assert_equal 1, count_prepares(@node_a, gen2_name)
    assert_equal 2, count_prepares(@node_b, gen2_name)

    assert_equal 2, @ring.publish_himport_rotation(FIELDSET)
  end

  def test_a_batch_started_before_publish_keeps_the_old_field_order
    publish_initial_generation
    batch = @ring.himport_batch(FIELDSET)
    assert_equal 1, batch.generation

    @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    @ring.publish_himport_rotation(FIELDSET)

    # Plain calls now use generation 2; the pinned batch still writes generation 1, so the
    # first two values are never swapped for the batch's rows.
    batch.himport_set(@key_a, %w[alice a@example.com])
    @ring.himport_set(@key_a, FIELDSET, %w[carol c@example.com])

    batch_set, fresh_set = @node_a.set_commands[-2..]
    assert_equal "__redis_rb_rotation__users:1", batch_set[2]
    assert_equal({ "name" => "alice", "email" => "a@example.com" }, batch_set[3])
    assert_equal "__redis_rb_rotation__users:2", fresh_set[2]
    assert_equal({ "email" => "carol", "name" => "c@example.com" }, fresh_set[3])
  end

  def test_finish_discards_only_the_predecessor_generation
    publish_initial_generation
    batch = @ring.himport_batch(FIELDSET)
    @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    @ring.publish_himport_rotation(FIELDSET)

    batch.himport_set(@key_a, %w[alice a@example.com])

    cleaned = @ring.finish_himport_rotation(FIELDSET)
    assert_equal 1, cleaned
    [@node_a, @node_b].each do |node|
      assert_includes node.commands, [:discard, "__redis_rb_rotation__users:1"]
    end

    # The batch's generation is gone; its next write fails rather than silently mapping onto
    # the new layout.
    error = assert_raises(Redis::Distributed::HimportRotationError) do
      batch.himport_set(@key_a, %w[dave d@example.com])
    end
    assert_match(/no longer available/, error.message)

    # A second finish is an explicit error instead of a silent no-op.
    assert_raises(Redis::Distributed::HimportRotationError) do
      @ring.finish_himport_rotation(FIELDSET)
    end
  end

  def test_discarding_an_unpublished_rotation_keeps_the_active_generation
    publish_initial_generation
    @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)

    discarded = @ring.discard_himport_rotation(FIELDSET)
    assert_equal 2, discarded
    [@node_a, @node_b].each do |node|
      assert_includes node.commands, [:discard, "__redis_rb_rotation__users:2"]
    end

    @ring.himport_set(@key_a, FIELDSET, %w[alice a@example.com])
    assert_equal "__redis_rb_rotation__users:1", @node_a.set_commands.last[2]
  end

  def test_an_acknowledgement_on_a_replaced_connection_cannot_be_borrowed
    publish_initial_generation
    gen2_name = "__redis_rb_rotation__users:2"
    @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    assert_equal 1, count_prepares(@node_b, gen2_name)

    # B's physical connection is replaced: its session (and the generation-2 fieldset) is
    # destroyed, so the earlier acknowledgement is no longer valid.
    @node_b.replace_connection!
    refute @ring.himport_rotation_ready?(FIELDSET)
    assert_raises(Redis::Distributed::HimportRotationNotReady) do
      @ring.publish_himport_rotation(FIELDSET)
    end

    # Re-preparing sends generation 2 to B again; A's still-valid acknowledgement is reused.
    assert @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    assert_equal 2, count_prepares(@node_b, gen2_name)
    assert_equal 1, count_prepares(@node_a, gen2_name)
    assert_equal 2, @ring.publish_himport_rotation(FIELDSET)
  end

  def test_reconnect_after_publish_surfaces_missing_fieldset
    publish_initial_generation
    @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    @ring.publish_himport_rotation(FIELDSET)

    # B loses its session. The client asked for the active generation name, so the failure is
    # the server's "no such fieldset" and the layout itself never silently changed.
    @node_b.replace_connection!
    error = assert_raises(Redis::CommandError) do
      @ring.himport_set(@key_b, FIELDSET, %w[bob b@example.com])
    end
    assert_match(/no such fieldset/, error.message)
  end

  def test_unrelated_legacy_fieldsets_get_no_extra_prepare_requests
    # Ordinary, single-definition fieldset prepared through the unchanged fan-out API.
    @ring.himport_prepare("plain", %w[one two])
    [@node_a, @node_b].each do |node|
      assert_equal [["plain", %w[one two]]], node.prepare_commands
    end

    publish_initial_generation
    @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    @ring.publish_himport_rotation(FIELDSET)

    # Rotating "users" never re-prepares or discards the unrelated "plain" fieldset.
    [@node_a, @node_b].each do |node|
      plain = node.commands.select { |command| command[1] == "plain" }
      assert_equal [[:prepare, "plain", %w[one two]]], plain
    end

    # And plain writes still pair by the original definition.
    @ring.himport_set(@key_a, "plain", %w[x y])
    assert_equal({ "one" => "x", "two" => "y" }, @node_a.set_commands.last.last)
  end

  def test_himport_discard_removes_rotated_generations_and_registry
    publish_initial_generation
    @ring.himport_prepare("plain", %w[one])

    @ring.himport_discard(FIELDSET)
    [@node_a, @node_b].each do |node|
      assert_includes node.commands, [:discard, "__redis_rb_rotation__users:1"]
    end

    error = assert_raises(Redis::Distributed::HimportRotationError) do
      @ring.himport_batch(FIELDSET)
    end
    assert_match(/no rotation registered/, error.message)

    # The unrelated legacy fieldset survives.
    @ring.himport_set(@key_a, "plain", %w[z])
    assert_equal({ "one" => "z" }, @node_a.set_commands.last.last)
  end

  def test_a_node_joining_after_publish_receives_only_the_active_generation
    publish_initial_generation
    @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    @ring.publish_himport_rotation(FIELDSET)

    node_c = HimportFakeNode.new("node-c")
    @ring.send(:register_ring_node, node_c)

    # Only the published generation 2 is replayed; the predecessor generation 1 is not.
    assert_equal [["__redis_rb_rotation__users:2", NEW_FIELDS]], node_c.prepare_commands
  end

  def test_discard_all_tears_down_rotated_state_and_keeps_legacy_commands
    publish_initial_generation
    @ring.himport_prepare("plain", %w[one])

    results = @ring.himport_discard_all
    assert_equal [2, 2], results

    # Both generated fieldsets were removed by the single DISCARDALL on each connection.
    [@node_a, @node_b].each do |node|
      assert_includes node.commands, [:discard_all]
    end
    assert_empty @ring.instance_variable_get(:@himport_coordinators)

    error = assert_raises(Redis::Distributed::HimportRotationError) do
      @ring.himport_batch(FIELDSET)
    end
    assert_match(/no rotation registered/, error.message)
  end

  def test_a_pending_rotation_blocks_publish_after_a_node_joins
    publish_initial_generation
    @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    assert @ring.himport_rotation_ready?(FIELDSET)

    node_c = HimportFakeNode.new("node-c")
    @ring.send(:register_ring_node, node_c)

    # The newcomer only received the active generation 1, not the pending generation 2, so the
    # pending layout is not a valid ring-wide publish until the prepare runs again.
    refute @ring.himport_rotation_ready?(FIELDSET)
    assert_raises(Redis::Distributed::HimportRotationNotReady) do
      @ring.publish_himport_rotation(FIELDSET)
    end

    assert @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    assert_equal [
      ["__redis_rb_rotation__users:1", OLD_FIELDS],
      ["__redis_rb_rotation__users:2", NEW_FIELDS],
    ], node_c.prepare_commands
    assert_equal 2, @ring.publish_himport_rotation(FIELDSET)
  end

  def test_rotation_prepare_rejects_empty_fields
    assert_raises(ArgumentError) { @ring.prepare_himport_rotation(FIELDSET) }
    assert_raises(ArgumentError) { @ring.prepare_himport_rotation(FIELDSET, []) }
  end

  def test_a_rejected_prepare_keeps_the_pending_generation_open_for_retry
    publish_initial_generation
    gen2_name = "__redis_rb_rotation__users:2"
    @node_b.reject_prepare!(gen2_name)

    assert_raises(Redis::CommandError) do
      @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    end

    # The generation number is not consumed: a successful retry still publishes generation 2.
    refute @ring.himport_rotation_ready?(FIELDSET)
    assert @ring.prepare_himport_rotation(FIELDSET, NEW_FIELDS)
    assert_equal 2, @ring.publish_himport_rotation(FIELDSET)
  end

  def test_batch_requires_a_published_generation
    @ring.prepare_himport_rotation(FIELDSET, OLD_FIELDS)
    error = assert_raises(Redis::Distributed::HimportRotationError) do
      @ring.himport_batch(FIELDSET)
    end
    assert_match(/no published generation/, error.message)
  end

  private

  def build_ring(*nodes)
    # Build without Redis.new: inject the fake nodes straight into a fresh hash ring.
    ring = Redis::Distributed.allocate
    ring.instance_variable_set(:@tag, /^\{(.+?)\}/)
    ring.instance_variable_set(:@ring, Redis::HashRing.new)
    ring.instance_variable_set(:@node_configs, [])
    ring.instance_variable_set(:@default_options, {})
    ring.instance_variable_set(:@himport_fieldsets, {})
    ring.instance_variable_set(:@himport_coordinators, {})
    ring.instance_variable_set(:@subscribed_node, nil)
    ring.instance_variable_set(:@watch_key, nil)
    nodes.each { |node| ring.send(:register_ring_node, node) }
    ring
  end

  def publish_initial_generation
    @ring.prepare_himport_rotation(FIELDSET, OLD_FIELDS)
    @ring.publish_himport_rotation(FIELDSET)
  end

  def count_prepares(node, concrete_name)
    node.prepare_commands.count { |(name, _)| name == concrete_name }
  end

  # Find a key the hash ring places on the node at +index+, so each SET targets a known log.
  def key_routed_to(index)
    target = @ring.nodes[index]
    (0..1000).map { |i| "rotation:#{i}" }.find { |key| @ring.node_for(key).equal?(target) }
  end
end

