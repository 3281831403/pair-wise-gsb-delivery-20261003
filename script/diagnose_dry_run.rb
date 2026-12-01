#!/usr/bin/env ruby
# frozen_string_literal: true

require "fileutils"
require "json"
require "rbconfig"
require "shellwords"

REPO_ROOT = File.expand_path("..", __dir__)
RSPEC_EXE = File.join(REPO_ROOT, "rspec-core", "exe", "rspec")
LOCAL_LOAD_PATHS = %w[
  rspec-support/lib
  rspec-core/lib
  rspec-expectations/lib
  rspec-mocks/lib
].map { |path| File.join(REPO_ROOT, path) }

DEFINITION_MARKER = "load:shared-example-included"
CONTEXT_HOOK_MARKER = "execute:outer-context-hook"
TARGET_MARKER = "execute:target-example"
EXCLUDED_MARKER = "execute:excluded-example"

SPEC_HELPER = <<~'RUBY'
  # frozen_string_literal: true

  module DryRunDiagnosticMarkers
    def mark_execution(marker)
      File.open(ENV.fetch("RSPEC_DIAGNOSTIC_MARKERS"), "a") do |file|
        file.puts(marker)
      end
    end
  end

  RSpec.configure do |config|
    config.example_status_persistence_file_path =
      File.expand_path("../tmp/examples.txt", __dir__)
    config.include DryRunDiagnosticMarkers
  end
RUBY

DIAGNOSTIC_SPEC = <<~'RUBY'
  # frozen_string_literal: true

  require_relative "spec_helper"

  RSpec.shared_examples "a diagnostic shared group" do
    File.open(ENV.fetch("RSPEC_DIAGNOSTIC_MARKERS"), "a") do |file|
      file.puts("load:shared-example-included")
    end

    it "fails as the rerun target", :diagnostic_target do
      mark_execution "execute:target-example"
      sleep 0.01
      raise "intentional diagnostic failure"
    end
  end

  RSpec.describe "outer context" do
    before(:context) do
      mark_execution "execute:outer-context-hook"
    end

    include_examples "a diagnostic shared group"

    it "is excluded by metadata", :diagnostic_excluded do
      mark_execution "execute:excluded-example"
    end
  end
RUBY

RSPEC_OPTIONS = <<~TEXT
  --require ./spec/spec_helper
  --order defined
TEXT

def write_fixture(directory)
  FileUtils.mkdir_p(File.join(directory, "spec"))
  FileUtils.mkdir_p(File.join(directory, "tmp"))
  File.write(File.join(directory, ".rspec"), RSPEC_OPTIONS)
  File.write(File.join(directory, "spec", "spec_helper.rb"), SPEC_HELPER)
  File.write(File.join(directory, "spec", "diagnostic_spec.rb"), DIAGNOSTIC_SPEC)
end

def rspec_command(arguments)
  load_path_arguments = LOCAL_LOAD_PATHS.flat_map { |path| ["-I", path] }
  [RbConfig.ruby, *load_path_arguments, RSPEC_EXE, *arguments]
end

def read_markers(marker_path)
  return [] unless File.exist?(marker_path)

  File.readlines(marker_path, :chomp => true).reject(&:empty?)
end

def parse_status_rows(content)
  lines = content.lines.map(&:chomp)
  return [] if lines.length < 3

  headers = lines.first.split(/\s*\|\s*/).map(&:strip)
  lines.drop(2).reject(&:empty?).map do |line|
    values = line.split(/\s*\|\s*/).map(&:strip)
    Hash[headers.zip(values)]
  end
end

def status_snapshot(directory)
  path = File.join(directory, "tmp", "examples.txt")
  return { "exists" => false, "content" => nil, "rows" => [] } unless File.exist?(path)

  content = File.binread(path)
  {
    "exists" => true,
    "content" => content,
    "rows" => parse_status_rows(content)
  }
end

def row_changes(before, after)
  before_by_id = before["rows"].each_with_object({}) do |row, memo|
    memo[row.fetch("example_id")] = row
  end
  after_by_id = after["rows"].each_with_object({}) do |row, memo|
    memo[row.fetch("example_id")] = row
  end

  (before_by_id.keys | after_by_id.keys).sort.filter_map do |example_id|
    old_row = before_by_id[example_id]
    new_row = after_by_id[example_id]
    next if old_row == new_row

    {
      "example_id" => example_id,
      "before" => old_row,
      "after" => new_row
    }
  end
end

def run_rspec(directory, arguments)
  marker_path = File.join(directory, "markers.txt")
  result_path = File.join(directory, "result.json")
  stdout_path = File.join(directory, "rspec.stdout")
  stderr_path = File.join(directory, "rspec.stderr")
  File.write(marker_path, "")

  before = status_snapshot(directory)
  command_arguments = arguments + [
    "--format", "progress",
    "--format", "json",
    "--out", result_path,
    "--no-color"
  ]
  started = system(
    { "RSPEC_DIAGNOSTIC_MARKERS" => marker_path },
    *rspec_command(command_arguments),
    :chdir => directory,
    :out => stdout_path,
    :err => stderr_path
  )
  raise "could not start rspec: #{Shellwords.join(rspec_command(command_arguments))}" if started.nil?
  exit_code = $?.exitstatus

  after = status_snapshot(directory)
  stdout = File.exist?(stdout_path) ? File.read(stdout_path) : ""
  stderr = File.exist?(stderr_path) ? File.read(stderr_path) : ""

  parsed_result =
    if File.exist?(result_path)
      raw_result = File.read(result_path)
      raw_result.empty? ? nil : JSON.parse(raw_result)
    else
      nil
    end
  all_row_changes = row_changes(before, after)

  {
    "arguments" => arguments,
    "command" => Shellwords.join(["rspec", *command_arguments]),
    "exit_code" => exit_code,
    "stdout" => stdout,
    "stderr" => stderr,
    "rspec_version" => parsed_result ? parsed_result["version"] : nil,
    "markers" => read_markers(marker_path),
    "json_examples" => parsed_result ? parsed_result.fetch("examples", []) : [],
    "json_summary" => parsed_result ? parsed_result["summary"] : nil,
    "persistence" => {
      "path" => "tmp/examples.txt",
      "before" => before,
      "after" => after,
      "changed" => before["content"] != after["content"],
      "row_changes" => all_row_changes,
      "status_changes" => all_row_changes.select do |change|
        (change["before"] || {})["status"] != (change["after"] || {})["status"]
      end
    }
  }
end

def prepare_case(parent_dir, name, seed_status_path)
  directory = File.join(parent_dir, name)
  write_fixture(directory)
  FileUtils.cp(seed_status_path, File.join(directory, "tmp", "examples.txt"))
  [name, directory]
end

def example_pairs(result)
  result.fetch("json_examples").map do |example|
    {
      "id" => example.fetch("id"),
      "status" => example.fetch("status")
    }
  end
end

def format_example_pairs(result)
  pairs = example_pairs(result)
  return "(none)" if pairs.empty?

  pairs.map { |pair| "#{pair.fetch('id')} => #{pair.fetch('status')}" }.join(", ")
end

def format_markers(result)
  result.fetch("markers").empty? ? "(none)" : result.fetch("markers").join(", ")
end

def print_result(label, result)
  summary = result.fetch("json_summary") || {}
  persistence = result.fetch("persistence")

  puts "  #{label}:"
  puts "    command: #{result.fetch('command')}"
  puts "    markers: #{format_markers(result)}"
  puts "    JSON examples: #{format_example_pairs(result)}"
  puts "    JSON summary: example_count=#{summary['example_count']} " \
       "failure_count=#{summary['failure_count']} pending_count=#{summary['pending_count']}"
  puts "    exit code: #{result.fetch('exit_code')}"
  puts "    persistence changed: #{persistence.fetch('changed')} " \
       "(row changes: #{persistence.fetch('row_changes').length}, " \
       "status changes: #{persistence.fetch('status_changes').length})"

  if persistence.fetch("changed")
    puts "    persistence before: #{persistence.dig('before', 'rows').inspect}"
    puts "    persistence after:  #{persistence.dig('after', 'rows').inspect}"
  end

  zero_candidate = summary.fetch("example_count", nil) == 0
  if zero_candidate
    no_candidate_lines = result.fetch("stdout").lines.map(&:strip).reject(&:empty?)
    puts "    no-candidate output: #{no_candidate_lines.join(' | ')}"
  end

  return if result.fetch("stderr").empty?

  puts "    stderr: #{result.fetch('stderr').lines.map(&:strip).reject(&:empty?).join(' | ')}"
end

def invariant_failures(seed, failed_rerun, zero_filter)
  failures = []
  seed_target = seed.fetch("json_examples").find { |example| example["status"] == "failed" }
  unless seed_target
    failures << "seed run did not produce a failed target example"
    return failures
  end

  target_id = seed_target.fetch("id")
  seed_persisted = seed.dig("persistence", "after", "rows").find do |row|
    row["example_id"] == target_id
  end
  unless seed_persisted && seed_persisted["status"] == "failed"
    failures << "seed run did not persist the target as failed"
  end
  failures << "seed run did not execute the target" unless seed.fetch("markers").include?(TARGET_MARKER)

  dry = failed_rerun.fetch("dry_run")
  normal = failed_rerun.fetch("normal")

  unless example_pairs(dry) == [{ "id" => target_id, "status" => "passed" }]
    failures << "dry-run did not select only the target with a synthetic passed status"
  end
  unless dry.fetch("exit_code") == 0
    failures << "dry-run should exit 0 for a selected target"
  end
  unless dry.fetch("markers") == [DEFINITION_MARKER]
    failures << "dry-run should only leave the shared-example definition marker"
  end
  if dry.dig("persistence", "changed")
    failures << "dry-run should not change the persistence file"
  end

  unless example_pairs(normal) == [{ "id" => target_id, "status" => "failed" }]
    failures << "normal rerun did not select and fail only the target"
  end
  unless normal.fetch("exit_code") == 1
    failures << "normal rerun should exit 1 for the failing target"
  end
  unless normal.fetch("markers") == [DEFINITION_MARKER, CONTEXT_HOOK_MARKER, TARGET_MARKER]
    failures << "normal rerun should execute the outer context hook and target example"
  end
  unless normal.dig("persistence", "status_changes").empty?
    failures << "normal rerun should preserve the target's failed status"
  end
  unless normal.dig("persistence", "changed")
    failures << "normal rerun should rewrite the persistence file"
  end

  [dry, normal, *zero_filter.values].each do |result|
    next unless result.fetch("markers").include?(EXCLUDED_MARKER)

    failures << "filtered example unexpectedly executed: #{result.fetch('markers').inspect}"
  end

  zero_filter.each do |name, result|
    summary = result.fetch("json_summary") || {}
    unless summary.fetch("example_count", nil) == 0 && example_pairs(result).empty?
      failures << "#{name} did not report zero selected examples"
    end
    unless result.fetch("exit_code") == 0
      failures << "#{name} should exit 0 when the filter selects no examples"
    end
    unless result.fetch("markers") == [DEFINITION_MARKER]
      failures << "#{name} should load the spec but execute no hooks or examples"
    end
    unless result.fetch("stdout").include?("0 examples, 0 failures")
      failures << "#{name} did not report '0 examples, 0 failures'"
    end
  end

  failures
end

def caller_boundary
  {
    "selection_observations" => [
      "Use result.json examples[].id and summary.example_count to identify candidates " \
        "selected by filters and --only-failures.",
      "Loading happens before filtering in both entries, so a definition-time marker is " \
        "not evidence that an example was selected.",
      "--only-failures narrows files using the persistence file; metadata filters such as " \
        "tags can still remove every candidate."
    ],
    "execution_observations" => [
      "Only markers appended by hooks or example bodies, plus side effects from that user " \
        "code, show that the code actually executed.",
      "A normal run's exit code and result.json status reflect the examples it executed.",
      "A zero-candidate run loads the spec file but executes no hooks or examples."
    ],
    "do_not_infer" => [
      "Do not treat --dry-run status 'passed', 0 failures, or exit code 0 as proof that " \
        "user code ran or that a failure was fixed.",
      "Do not use the shared-example definition marker as selection or execution evidence.",
      "Do not use --dry-run to rewrite or advance the persistence file."
    ]
  }
end

def phase_comparison(failed_rerun, zero_filter)
  dry_rerun = failed_rerun.fetch("dry_run")
  normal_rerun = failed_rerun.fetch("normal")
  dry_zero = zero_filter.fetch("dry_run")
  normal_zero = zero_filter.fetch("normal")

  {
    "loading" => {
      "evidence" => "definition marker written while the shared example is included",
      "failed_rerun" => {
        "dry_run" => dry_rerun.fetch("markers").include?(DEFINITION_MARKER),
        "normal" => normal_rerun.fetch("markers").include?(DEFINITION_MARKER)
      },
      "zero_candidate_filter" => {
        "dry_run" => dry_zero.fetch("markers").include?(DEFINITION_MARKER),
        "normal" => normal_zero.fetch("markers").include?(DEFINITION_MARKER)
      }
    },
    "filtering" => {
      "evidence" => "JSON examples[].id, status, and summary.example_count",
      "failed_rerun" => {
        "dry_run" => example_pairs(dry_rerun),
        "normal" => example_pairs(normal_rerun)
      },
      "zero_candidate_filter" => {
        "dry_run" => example_pairs(dry_zero),
        "normal" => example_pairs(normal_zero)
      }
    },
    "execution" => {
      "evidence" => "markers appended by the outer context hook or example bodies",
      "failed_rerun" => {
        "dry_run" => dry_rerun.fetch("markers"),
        "normal" => normal_rerun.fetch("markers")
      },
      "zero_candidate_filter" => {
        "dry_run" => dry_zero.fetch("markers"),
        "normal" => normal_zero.fetch("markers")
      }
    },
    "exit" => {
      "evidence" => "process exit code",
      "failed_rerun" => {
        "dry_run" => dry_rerun.fetch("exit_code"),
        "normal" => normal_rerun.fetch("exit_code")
      },
      "zero_candidate_filter" => {
        "dry_run" => dry_zero.fetch("exit_code"),
        "normal" => normal_zero.fetch("exit_code")
      }
    }
  }
end

def main
  timestamp = Time.now.utc.strftime("%Y%m%dT%H%M%SZ")
  output_root = File.expand_path(
    ARGV[0] || File.join(REPO_ROOT, "tmp", "dry_run_diagnostic-#{timestamp}-#{Process.pid}")
  )
  raise "output path already exists: #{output_root}" if File.exist?(output_root)

  FileUtils.mkdir_p(output_root)

  seed_dir = File.join(output_root, "seed")
  write_fixture(seed_dir)
  seed = run_rspec(
    seed_dir,
    [
      "--tag", "~diagnostic_excluded"
    ]
  )
  seed_status_path = File.join(seed_dir, "tmp", "examples.txt")
  raise "seed run did not create #{seed_status_path}" unless File.exist?(seed_status_path)

  failed_rerun_dir = File.join(output_root, "failed-rerun")
  FileUtils.mkdir_p(failed_rerun_dir)
  case_arguments = [
    "--only-failures",
    "--tag", "~diagnostic_excluded"
  ]
  _, dry_rerun_dir = prepare_case(failed_rerun_dir, "dry-run", seed_status_path)
  _, normal_rerun_dir = prepare_case(failed_rerun_dir, "normal", seed_status_path)
  failed_rerun = {
    "dry_run" => run_rspec(dry_rerun_dir, case_arguments + ["--dry-run"]),
    "normal" => run_rspec(normal_rerun_dir, case_arguments)
  }

  zero_filter_dir = File.join(output_root, "zero-candidate-filter")
  FileUtils.mkdir_p(zero_filter_dir)
  zero_arguments = [
    "--only-failures",
    "--tag", "diagnostic_zero_candidate"
  ]
  _, zero_dry_dir = prepare_case(zero_filter_dir, "dry-run", seed_status_path)
  _, zero_normal_dir = prepare_case(zero_filter_dir, "normal", seed_status_path)
  zero_filter = {
    "dry_run" => run_rspec(zero_dry_dir, zero_arguments + ["--dry-run"]),
    "normal" => run_rspec(zero_normal_dir, zero_arguments)
  }

  failures = invariant_failures(seed, failed_rerun, zero_filter)
  report = {
    "ruby" => RUBY_DESCRIPTION,
    "rspec_version" => seed["rspec_version"],
    "repository" => REPO_ROOT,
    "output_directory" => output_root,
    "fixture" => {
      "definition_marker" => DEFINITION_MARKER,
      "context_hook_marker" => CONTEXT_HOOK_MARKER,
      "target_marker" => TARGET_MARKER,
      "excluded_marker" => EXCLUDED_MARKER
    },
    "seed" => seed,
    "failed_rerun" => failed_rerun,
    "zero_candidate_filter" => zero_filter,
    "phase_comparison" => phase_comparison(failed_rerun, zero_filter),
    "invariant_failures" => failures,
    "caller_boundary" => caller_boundary
  }

  report_json_path = File.join(output_root, "report.json")
  File.write(report_json_path, JSON.pretty_generate(report))

  puts "RSpec dry-run/real-run diagnostic"
  puts "Ruby: #{RUBY_DESCRIPTION}"
  puts "Output: #{output_root}"
  puts
  puts "Seed (real run, generates persistence):"
  print_result("seed", seed)
  puts
  puts "Failed rerun entry (--only-failures --tag ~diagnostic_excluded):"
  print_result("dry-run", failed_rerun.fetch("dry_run"))
  print_result("normal", failed_rerun.fetch("normal"))
  puts
  puts "Zero-candidate filter (--only-failures --tag diagnostic_zero_candidate):"
  print_result("dry-run", zero_filter.fetch("dry_run"))
  print_result("normal", zero_filter.fetch("normal"))
  puts
  puts "Caller boundary:"
  puts "  Selection: use JSON examples[].id and summary.example_count."
  puts "  Execution: use markers written by hooks/example bodies and real-run side effects."
  puts "  Never infer execution from --dry-run status, zero failures, or exit code 0."
  puts
  puts "Machine-readable report: #{report_json_path}"

  return if failures.empty?

  warn
  warn "Diagnostic invariants failed:"
  failures.each { |failure| warn "  - #{failure}" }
  exit 1
end

main
