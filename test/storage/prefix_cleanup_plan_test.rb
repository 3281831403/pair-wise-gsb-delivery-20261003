# frozen_string_literal: true

require "minitest/autorun"
require "fileutils"
require "stringio"

require "shrine"
require "shrine/storage/memory"
require "shrine/storage/file_system"

module PrefixCleanupContractTests
  def build_storage
    raise NotImplementedError
  end

  def setup
    @storage = build_storage
  end

  def teardown
    return unless defined?(@fs_dir) && @fs_dir && File.directory?(@fs_dir)

    GC.start
    FileUtils.rm_rf(@fs_dir)
  end

  def upload(id, content)
    @storage.upload(StringIO.new(content.b), id)
  end

  def read(id)
    io = @storage.open(id)
    begin
      io.read
    ensure
      io.close if io.respond_to?(:close) && !io.closed?
    end
  end

  def remaining_ids
    @storage.list_prefix_ids("").sort
  end

  def test_plan_lists_exactly_the_boundary_matched_batch
    upload("run/a", "a")
    upload("run/b", "b")
    upload("runs/c", "c")
    upload("runx/d", "d")

    plan = @storage.plan_prefix("run/")

    assert_equal "run", plan.prefix
    assert_equal ["run/a", "run/b"], plan.ids
    assert_equal ["run/a", "run/b"], @storage.list_prefix_ids("run")
    assert_equal ["runs/c"], @storage.list_prefix_ids("runs/")
    assert_equal ["runx/d"], @storage.list_prefix_ids("runx/")
  end

  def test_plan_summary_is_inspectable_and_json_round_trippable
    upload("run/a", "alpha")
    upload("run/b", "beta")

    plan = @storage.plan_prefix("run/")
    summary = JSON.parse(plan.to_json)

    assert_equal plan.token, summary["token"]
    assert_equal "run", summary["prefix"]
    assert_equal 2, summary["count"]
    entry_ids = summary["entries"].map { |entry| entry["id"] }
    assert_equal %w[run/a run/b], entry_ids
    summary["entries"].each do |entry|
      assert_kind_of Integer, entry["generation"]
      assert_kind_of Integer, entry["size"]
      assert_match(/\A[0-9a-f]{64}\z/, entry["digest"])
    end

    restored = Shrine::Storage::PrefixCleanup::Plan.from_h(plan.to_json)
    assert_equal plan.ids, restored.ids
    assert_equal plan.entries.map(&:generation), restored.entries.map(&:generation)
    assert_equal plan.entries.map(&:digest), restored.entries.map(&:digest)
  end

  def test_plan_is_a_frozen_snapshot_unaffected_by_later_objects
    upload("run/a", "a1")
    upload("run/b", "b1")
    plan = @storage.plan_prefix("run/")

    upload("run/new", "new")

    assert_equal ["run/a", "run/b"], plan.ids
    assert_raises(FrozenError) { plan.entries << Object.new }
  end

  def test_execution_skips_same_id_overwrite_and_identical_rewrite
    upload("run/a", "original-a")
    upload("run/b", "same-bytes")
    upload("runs/c", "neighbor")
    plan = @storage.plan_prefix("run/")

    planned_a = plan.entry_for("run/a").generation
    planned_b = plan.entry_for("run/b").generation

    upload("run/new", "added-later")
    upload("run/a", "overwritten-different")
    @storage.delete("run/b")
    upload("run/b", "same-bytes")

    assert_operator @storage.generation_of("run/a"), :>, planned_a
    assert_operator @storage.generation_of("run/b"), :>, planned_b
    b_io = @storage.open("run/b")
    begin
      assert_equal plan.entry_for("run/b").size, b_io.size
    ensure
      b_io.close
    end

    result = @storage.execute_plan(plan)

    assert_equal({ total: 2, deleted: 0, already_deleted: 0, skipped: 2, pending: 0 },
                 result.counts)
    assert_equal ["run/a", "run/b"], result.skipped_ids
    assert_equal %i[generation_changed generation_changed],
                 result.outcomes.map(&:reason)
    assert result.complete?

    assert_equal ["run/a", "run/b", "run/new", "runs/c"], remaining_ids
    assert_equal "overwritten-different", read("run/a")
    assert_equal "same-bytes", read("run/b")
    assert_equal "added-later", read("run/new")
    assert_equal "neighbor", read("runs/c")
  end

  def test_re_executing_same_plan_is_idempotent_and_deletes_nothing_extra
    upload("run/a", "a1")
    upload("run/b", "b1")
    upload("runs/c", "c")
    plan = @storage.plan_prefix("run/")

    result = @storage.execute_plan(plan)
    assert_equal ["run/a", "run/b"], result.deleted_ids
    assert_equal ["runs/c"], remaining_ids

    again = @storage.execute_plan(plan)
    assert_equal ["run/a", "run/b"], again.already_deleted_ids
    assert_equal({ total: 2, deleted: 0, already_deleted: 2, skipped: 0, pending: 0 },
                 again.counts)
    assert_equal ["runs/c"], remaining_ids
  end

  def test_interruption_after_delete_then_resume_distinguishes_processed
    upload("run/d", "unchanged")
    plan = @storage.plan_prefix("run/d")

    interrupted = false
    error = assert_raises(RuntimeError) do
      @storage.execute_plan(plan) do |outcome, entry|
        if entry.id == "run/d" && outcome.deleted?
          interrupted = true
          raise "simulated interruption after run/d"
        end
      end
    end
    assert_match(/simulated interruption/, error.message)
    assert interrupted
    refute @storage.exists?("run/d")

    resumed = @storage.execute_plan(plan)
    assert_equal ["run/d"], resumed.already_deleted_ids
    assert_equal ["run/d"], resumed.processed_ids
    assert_equal [], resumed.skipped_ids
    assert_equal [], remaining_ids
  end

  def test_limit_partial_run_then_resume_mixes_processed_and_skipped
    upload("run/extra/e1", "e1")
    upload("run/extra/e2", "e2")
    plan = @storage.plan_prefix("run/extra/")

    partial = @storage.execute_plan(plan, limit: 1)
    assert_equal ["run/extra/e1"], partial.deleted_ids
    assert_equal ["run/extra/e2"], partial.pending_ids
    assert partial.interrupted
    refute partial.complete?

    upload("run/extra/e2", "e2-rewritten")
    continued = @storage.execute_plan(plan)

    assert_equal ["run/extra/e1"], continued.already_deleted_ids
    assert_equal ["run/extra/e2"], continued.skipped_ids
    assert_equal [:already_deleted, :skipped], continued.outcomes.map(&:status)
    assert_equal ["run/extra/e2"], remaining_ids
  end

  def test_execute_plan_rejects_non_plan
    assert_raises(ArgumentError) { @storage.execute_plan({}) }
  end

  def test_legacy_single_delete_and_prefix_delete_keep_working
    upload("legacy/one", "one")
    upload("legacy/two", "two")
    upload("legacy-similar/three", "three")

    @storage.delete("legacy/one")
    refute @storage.exists?("legacy/one")
    @storage.delete("legacy/one")

    @storage.delete_prefixed("legacy/")
    refute @storage.exists?("legacy/two")
    assert @storage.exists?("legacy-similar/three")
  end

  def test_plan_and_result_serialize_to_json
    upload("run/a", "a")
    plan = @storage.plan_prefix("run/")
    result = @storage.execute_plan(plan)

    plan_json = JSON.parse(plan.to_json)
    result_json = JSON.parse(result.to_json)

    assert_equal plan.token, plan_json["token"]
    assert_equal "deleted", result_json["outcomes"].first["status"]
    assert_equal "generation_matched", result_json["outcomes"].first["reason"]
    assert_equal 1, result_json["counts"]["deleted"]
  end
end

class MemoryPrefixCleanupPlanTest < Minitest::Test
  include PrefixCleanupContractTests

  def build_storage
    Shrine::Storage::Memory.new
  end
end

class FileSystemPrefixCleanupPlanTest < Minitest::Test
  include PrefixCleanupContractTests

  def build_storage
    @fs_dir = File.expand_path("../../tmp/prefix-cleanup-minitest-#{Process.pid}-#{object_id}", __dir__)
    FileUtils.mkdir_p(@fs_dir)
    Shrine::Storage::FileSystem.new(@fs_dir)
  end

  def test_registry_sidecar_is_not_listed_as_an_object
    upload("run/a", "a")
    assert File.file?(File.join(@fs_dir, Shrine::Storage::PrefixCleanup::REGISTRY_FILENAME))
    assert_equal ["run/a"], remaining_ids
  end

  def test_generation_survives_a_new_storage_instance_on_same_directory
    upload("run/a", "a")
    plan = @storage.plan_prefix("run/")
    generation = plan.entry_for("run/a").generation

    reopened = Shrine::Storage::FileSystem.new(@fs_dir)
    assert_equal generation, reopened.generation_of("run/a")

    reopened.upload(StringIO.new("a-overwrite"), "run/a")
    assert_operator reopened.generation_of("run/a"), :>, generation

    on_disk = Shrine::Storage::FileSystem.new(@fs_dir)
    assert_equal reopened.generation_of("run/a"), on_disk.generation_of("run/a")
  end

  def test_works_with_storage_prefix_option
    prefix_dir = File.join(@fs_dir, "uploads")
    storage = Shrine::Storage::FileSystem.new(@fs_dir, prefix: "uploads")
    storage.upload(StringIO.new("a"), "run/a")
    storage.upload(StringIO.new("c"), "runs/c")

    plan = storage.plan_prefix("run/")
    assert_equal ["run/a"], plan.ids
    result = storage.execute_plan(plan)
    assert_equal ["run/a"], result.deleted_ids
    assert storage.exists?("runs/c")
    assert File.directory?(prefix_dir)
  end
end
