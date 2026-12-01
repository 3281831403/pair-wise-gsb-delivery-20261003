# frozen_string_literal: true

# End-to-end, backend-agnostic verification for the prefix-cleanup plan
# contract. Runs the exact maintenance narrative from the task against both
# Shrine::Storage::Memory and Shrine::Storage::FileSystem:
#
#   1. Seed run/a, run/b and the similar-prefix neighbor runs/c.
#   2. Preview/plan deletion of run/ (the approver batch = a, b only).
#   3. While waiting: add run/new; overwrite run/a with different bytes;
#      delete run/b and re-upload the identical bytes.
#   4. Execute the frozen plan: a and b are skipped on generation change;
#      run/new and runs/c remain.
#   5. Add an unchanged run/d, plan it, and interrupt execution right after
#      d is deleted; resume with the same plan (d = already_deleted/processed,
#      nothing extra is deleted).
#
# Run from the repository root:
#   ruby -Ilib test/storage/prefix_cleanup_scenario.rb
#
# The script exits non-zero on the first failed assertion and prints a JSON
# report per backend plus a final ALL_SCENARIOS_PASSED marker.

$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))

require "json"
require "fileutils"
require "stringio"
require "shrine"
require "shrine/storage/memory"
require "shrine/storage/file_system"

module PrefixCleanupScenario
  module Assertions
    def assert(condition, message)
      raise ScenarioFailure, message unless condition
      puts "  ok - #{message}"
    end

    def assert_equal(expected, actual, message)
      raise ScenarioFailure, "#{message} (expected=#{expected.inspect}, actual=#{actual.inspect})" unless expected == actual
      puts "  ok - #{message}"
    end

    def refute(condition, message)
      assert(!condition, message)
    end
  end

  class ScenarioFailure < StandardError; end

  FIXED_MTIME = Time.utc(2020, 1, 2, 3, 4, 5)

  def self.upload(storage, id, content)
    storage.upload(StringIO.new(content.b), id)
  end

  def self.read(storage, id)
    io = storage.open(id)
    begin
      io.read
    ensure
      io.close if io.respond_to?(:close) && !io.closed?
    end
  end

  # Normalizes the observed id set the way a maintenance listing would see it.
  def self.remaining_ids(storage)
    storage.list_prefix_ids("").sort
  end

  def self.run_backend(backend_name, storage, workspace_dir)
    extend Assertions
    puts "== #{backend_name} =="

    # --- Step 1: initial fixture -------------------------------------------------
    upload(storage, "run/a", "a-original-bytes")
    upload(storage, "run/b", "b-identical-bytes")
    upload(storage, "runs/c", "c-neighbor-bytes")

    # Similar-prefix coverage is part of the contract: the boundary-aware
    # `run/` prefix must never match `runs/c`.
    assert_equal ["run/a", "run/b"], storage.list_prefix_ids("run/"),
                 "list_prefix_ids('run/') covers run/ but not runs/"
    assert_equal ["runs/c"], storage.list_prefix_ids("runs/"),
                 "list_prefix_ids('runs/') sees the similar prefix"
    assert_equal ["run/a", "run/b"], storage.list_prefix_ids("run"),
                 "prefix without trailing slash normalizes to a directory boundary"

    # --- Step 2: approval preview / frozen plan ---------------------------------
    plan = storage.plan_prefix("run/")
    plan_summary = JSON.parse(plan.to_json)
    puts "  PLAN_SUMMARY #{JSON.generate(plan_summary)}"

    assert_equal "run", plan.prefix, "plan prefix is normalized"
    assert_equal ["run/a", "run/b"], plan.ids, "approved batch is exactly a and b"
    assert_equal 2, plan.count, "plan count is 2"
    plan_entries = plan_summary["entries"]
    assert_equal %w[run/a run/b], plan_entries.map { |e| e["id"] },
                 "plan summary entries match the approved ids"
    planned_generation = plan_entries.to_h { |e| [e["id"], e["generation"]] }
    assert(planned_generation.values.all? { |g| g.is_a?(Integer) },
           "plan entries carry integer generations")

    # The plan is inspectable and round-trippable as JSON (approval record).
    restored = Shrine::Storage::PrefixCleanup::Plan.from_h(plan.to_json)
    assert_equal plan.ids, restored.ids, "plan survives JSON round-trip"
    assert_equal planned_generation,
                 restored.entries.to_h { |e| [e.id, e.generation] },
                 "round-tripped plan keeps generations"

    # --- Step 3: drift while the plan awaits confirmation ----------------------
    upload(storage, "run/new", "new-object-after-plan")

    # Same id overwritten with different content -> new generation.
    upload(storage, "run/a", "a-overwritten-different-bytes")
    # Delete and rewrite the very same bytes -> still a new generation, so the
    # decision cannot rely on content length/hash or timestamps.
    storage.delete("run/b")
    upload(storage, "run/b", "b-identical-bytes")

    if backend_name == "file_system"
      # Force identical, non-current timestamps on every object so the run
      # cannot possibly be explained by mtime differences.
      storage.list_prefix_ids("").each do |id|
        File.utime(FIXED_MTIME, FIXED_MTIME, storage.path(id))
      end
    end

    assert_equal "a-overwritten-different-bytes", read(storage, "run/a"),
                 "a now holds the overwritten content"
    assert_equal "b-identical-bytes", read(storage, "run/b"),
                 "b was rewritten with the same bytes"
    assert(storage.generation_of("run/a") != planned_generation["run/a"],
           "a generation changed after same-id overwrite")
    assert(storage.generation_of("run/b") != planned_generation["run/b"],
           "b generation changed after delete+identical reupload")
    b_io = storage.open("run/b")
    begin
      assert_equal plan.entry_for("run/b").size, b_io.size,
                   "b content length is unchanged (generation must be the guard)"
    ensure
      b_io.close
    end

    # --- Step 4: execute the original plan --------------------------------------
    result = storage.execute_plan(plan)
    result_report = JSON.parse(result.to_json)
    puts "  EXECUTE_RESULT #{JSON.generate(result_report)}"

    counts = result.counts
    assert_equal({ total: 2, deleted: 0, already_deleted: 0, skipped: 2, pending: 0 },
                 counts, "first execution reports two skipped and zero deletions")
    assert_equal ["run/a", "run/b"], result.skipped_ids,
                 "both planned objects are skipped"
    assert result.outcomes.all? { |o| o.reason == :generation_changed },
           "skip reason is generation_changed for both"
    assert(result.complete?, "result is complete (no pending entries)")

    remaining_after_drift = remaining_ids(storage)
    assert_equal ["run/a", "run/b", "run/new", "runs/c"], remaining_after_drift,
                 "drifted a/b, planned-missed new, and similar-prefix c all remain"
    assert storage.exists?("run/a") && storage.exists?("run/b"),
           "generation-drifted objects were not deleted"
    assert storage.exists?("run/new"), "run/new (missing from plan) was not swept"
    assert storage.exists?("runs/c"), "runs/c (similar prefix) was not swept"
    assert_equal "c-neighbor-bytes", read(storage, "runs/c"), "runs/c content intact"
    assert_equal "new-object-after-plan", read(storage, "run/new"), "run/new content intact"

    # Re-executing the same frozen plan changes nothing and keeps skipping.
    second = storage.execute_plan(plan)
    assert_equal ["run/a", "run/b"], second.skipped_ids,
                 "re-running the same plan still skips drifted entries"
    assert_equal remaining_after_drift, remaining_ids(storage),
                 "re-running the plan deletes no additional objects"

    # --- Step 5: unchanged object + interrupted execution + resume --------------
    upload(storage, "run/d", "d-unchanged-bytes")
    plan_d = storage.plan_prefix("run/d")
    puts "  PLAN_D_SUMMARY #{JSON.generate(JSON.parse(plan_d.to_json))}"
    assert_equal ["run/d"], plan_d.ids, "interrupt phase plans only the unchanged d"

    interrupted = false
    begin
      storage.execute_plan(plan_d) do |outcome, entry|
        if entry.id == "run/d" && outcome.deleted?
          interrupted = true
          raise ScenarioFailure, "simulated interruption immediately after deleting run/d"
        end
      end
    rescue ScenarioFailure => error
      raise unless error.message.include?("simulated interruption")
      puts "  ok - simulated interruption observed after run/d deletion"
    end
    assert interrupted, "interruption hook fired after deleting d"
    refute storage.exists?("run/d"), "d deletion was durable before the interruption"

    # Continue with the SAME plan: d is reconciled as already processed; the
    # call must not raise and must not touch any other object.
    resumed = storage.execute_plan(plan_d)
    resumed_report = JSON.parse(resumed.to_json)
    puts "  RESUME_RESULT #{JSON.generate(resumed_report)}"
    assert_equal({ total: 1, deleted: 0, already_deleted: 1, skipped: 0, pending: 0 },
                 resumed.counts, "resume classifies d as already_deleted/processed")
    assert_equal ["run/d"], resumed.processed_ids, "processed ids contain d"
    assert_equal [], resumed.skipped_ids, "resume has no skips for this plan"
    assert_equal ["run/a", "run/b", "run/new", "runs/c"], remaining_ids(storage),
                 "resuming the same plan deletes no extra objects"

    # --- Step 6: mixed processed/skipped in one resumable multi-entry plan -------
    upload(storage, "run/extra/e1", "e1-stable")
    upload(storage, "run/extra/e2", "e2-stable")
    mixed = storage.plan_prefix("run/extra/")
    assert_equal ["run/extra/e1", "run/extra/e2"], mixed.ids, "mixed plan snapshots e1 and e2"

    # Graceful partial run via limit: deletes e1, leaves e2 pending.
    partial = storage.execute_plan(mixed, limit: 1)
    assert_equal ["run/extra/e1"], partial.deleted_ids, "limit run deleted only e1"
    assert_equal ["run/extra/e2"], partial.pending_ids, "e2 is pending after limit"
    assert partial.interrupted, "partial result is marked interrupted"
    refute storage.exists?("run/extra/e1"), "e1 gone after partial run"
    assert storage.exists?("run/extra/e2"), "e2 still present after partial run"

    # Drift e2 before resuming the same plan -> it must be skipped, not deleted.
    upload(storage, "run/extra/e2", "e2-rewritten-different")
    continued = storage.execute_plan(mixed)
    puts "  MIXED_RESUME #{JSON.generate(JSON.parse(continued.to_json))}"
    assert_equal ["run/extra/e1"], continued.already_deleted_ids,
                 "e1 is already_deleted on resume"
    assert_equal ["run/extra/e2"], continued.skipped_ids,
                 "e2 is skipped because its generation changed"
    assert_equal ["run/a", "run/b", "run/extra/e2", "run/new", "runs/c"],
                 remaining_ids(storage),
                 "final remaining set is exactly the drift/new/neighbor objects plus e2"

    # --- Step 7: legacy entry points still work ----------------------------------
    upload(storage, "legacy/one", "legacy-one")
    upload(storage, "legacy/two", "legacy-two")
    storage.delete("legacy/one")
    refute storage.exists?("legacy/one"), "legacy single-object delete works"
    storage.delete("legacy/one") # idempotent
    storage.delete_prefixed("legacy/")
    refute storage.exists?("legacy/two"), "legacy delete_prefixed still removes its prefix"
    assert storage.exists?("runs/c"), "legacy cleanup did not touch unrelated runs/c"

    {
      backend: backend_name,
      ok: true,
      plan_summary: plan_summary,
      first_result: result_report,
      resume_result: resumed_report,
      final_remaining: remaining_ids(storage),
      registry: backend_name == "file_system" ? File.exist?(File.join(workspace_dir, Shrine::Storage::PrefixCleanup::REGISTRY_FILENAME)) : true
    }
  end
end

def run
  repo_root = File.expand_path("../..", __dir__)
  scenario_root = File.join(repo_root, "tmp", "prefix-cleanup-scenario")
  FileUtils.mkdir_p(scenario_root)

  reports = []
  begin
    memory = Shrine::Storage::Memory.new
    reports << PrefixCleanupScenario.run_backend("memory", memory, nil)

    fs_dir = File.join(scenario_root, "file-system-#{Process.pid}")
    FileUtils.mkdir_p(fs_dir)
    file_system = Shrine::Storage::FileSystem.new(fs_dir)
    reports << PrefixCleanupScenario.run_backend("file_system", file_system, fs_dir)
  ensure
    FileUtils.rm_rf(scenario_root) if Dir.exist?(scenario_root)
  end

  reports.each { |report| puts "BACKEND_REPORT #{JSON.generate(report)}" }
  puts "ALL_SCENARIOS_PASSED"
rescue PrefixCleanupScenario::ScenarioFailure => error
  warn "SCENARIO_FAILED: #{error.message}"
  exit 1
rescue => error
  warn "SCENARIO_ERROR: #{error.class}: #{error.message}"
  warn error.backtrace.first(12).join("\n")
  exit 2
end

run
