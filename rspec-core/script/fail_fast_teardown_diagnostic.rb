#!/usr/bin/env ruby

require "rbconfig"
require "tmpdir"
require "fileutils"

module FailFastTeardownDiagnostic
  ROOT = File.expand_path("../..", __dir__)
  CORE = File.join(ROOT, "rspec-core")
  RSPEC_EXE = File.join(CORE, "exe", "rspec")
  LOAD_PATHS = %w[rspec-core rspec-support rspec-expectations].map do |name|
    File.join(ROOT, name, "lib")
  end
  LOAD_PATH_ARGS = LOAD_PATHS.map { |path| "-I#{path.tr("\\", "/")}" }

  SELECTED_EXAMPLES = [
    "parent group child group first fails",
    "parent group child group second marker is prepared",
    "other top-level group other example marker is prepared"
  ].freeze

  Event = Struct.new(:sequence, :kind, :notification_class, :target, :detail)

  SPEC = <<~'RUBY'
    require_relative "../support/recorder"

    class ExampleBodyFailure < StandardError; end
    class ParentTeardownFailure < StandardError; end

    RSpec.describe "parent group" do
      after(:context) do
        DiagnosticRecorder.marker("parent.after_context")
        if ENV["PARENT_TEARDOWN_FAILURE"] == "1"
          raise ParentTeardownFailure, "PARENT_TEARDOWN_FAILURE"
        end
      end

      context "child group" do
        after(:context) do
          DiagnosticRecorder.marker("child.after_context")
        end

        it "first fails" do
          DiagnosticRecorder.marker("child.first.example")
          raise ExampleBodyFailure, "CHILD_EXAMPLE_FAILURE"
        end

        it "second marker is prepared" do
          DiagnosticRecorder.marker("child.second.example")
        end
      end
    end

    RSpec.describe "other top-level group" do
      after(:context) do
        DiagnosticRecorder.marker("other.after_context")
      end

      it "other example marker is prepared" do
        DiagnosticRecorder.marker("other.example")
      end
    end
  RUBY

  RECORDER = <<~'RUBY'
    module DiagnosticRecorder
      MARKER_PREFIX = "DIAG_MARKER "

      class << self
        def marker(name)
          warn("#{MARKER_PREFIX}#{name}")
          record("marker", "-", name, "channel=stderr")
        end

        def notification(callback, notification, target, detail = "")
          notification_class = if notification.is_a?(Class)
                                 notification.name
                               else
                                 notification.class.name
                               end
          record(
            "notification",
            notification_class,
            target,
            "callback=#{callback} #{detail}".strip
          )
        end

        def record(kind, notification_class, target, detail)
          path = ENV["DIAG_EVENTS"]
          return unless path

          @file ||= File.open(path, "a")
          @file.sync = true
          @sequence = (@sequence || 0) + 1
          fields = [@sequence, kind, notification_class, target, detail]
          @file.puts(fields.map { |field| escape(field) }.join("\t"))
        end

        private

        def escape(value)
          value.to_s
               .gsub("\\", "\\\\")
               .gsub("\t", "\\t")
               .gsub("\r", "\\r")
               .gsub("\n", "\\n")
        end
      end
    end
  RUBY

  FORMATTER = <<~'RUBY'
    require_relative "recorder"

    module DiagnosticEventFormatter
      class Formatter
        RSpec::Core::Formatters.register(
          self,
          :start,
          :example_group_started,
          :example_started,
          :example_finished,
          :example_passed,
          :example_failed,
          :example_pending,
          :message,
          :example_group_finished,
          :stop,
          :dump_summary,
          :close
        )

        def initialize(_output)
        end

        def start(notification)
          record(notification, :start, "suite", "count=#{notification.count}")
        end

        def example_group_started(notification)
          record_group(notification, :example_group_started)
        end

        def example_group_finished(notification)
          record_group(notification, :example_group_finished)
        end

        def example_started(notification)
          record_example(notification, :example_started)
        end

        def example_finished(notification)
          record_example(notification, :example_finished)
        end

        def example_passed(notification)
          record_example(notification, :example_passed)
        end

        def example_failed(notification)
          exception = notification.exception
          detail = "exception=#{exception.class}: #{exception.message}"
          record_example(notification, :example_failed, detail)
        end

        def example_pending(notification)
          record_example(notification, :example_pending)
        end

        def message(notification)
          lines = notification.message.lines.map(&:strip).reject(&:empty?)
          context = lines.find { |line| line.include?("after(:context)") }
          exception = lines.find do |line|
            line.match?(/\A(?:[A-Z]\w*::)*[A-Z]\w*(?:Error|Failure):/)
          end
          detail = [context, exception].compact.join(" | ")
          DiagnosticRecorder.notification(:message, notification, "none", detail)
        end

        def stop(notification)
          detail = "examples=#{notification.examples.size} " \
                   "failed=#{notification.failed_examples.size}"
          DiagnosticRecorder.notification(:stop, notification, "suite", detail)
        end

        def dump_summary(notification)
          detail = "examples=#{notification.example_count} " \
                   "failures=#{notification.failure_count} " \
                   "outside=#{notification.errors_outside_of_examples_count}"
          DiagnosticRecorder.notification(:dump_summary, notification, "suite", detail)
        end

        def close(notification)
          DiagnosticRecorder.notification(:close, notification, "suite")
        end

        private

        def record_group(notification, callback)
          group = notification.group
          description = group.metadata[:full_description]
          target = "group[#{description}]"
          detail = "description=#{description}"
          DiagnosticRecorder.notification(callback, notification, target, detail)
        end

        def record_example(notification, callback, extra = "")
          example = notification.example
          target = "example[#{example.full_description}]"
          detail = "description=#{example.full_description} " \
                   "status=#{example.execution_result.status} " \
                   "location=#{example.location} #{extra}"
          DiagnosticRecorder.notification(callback, notification, target, detail)
        end

        def record(notification, callback, target, detail)
          DiagnosticRecorder.notification(callback, notification, target, detail)
        end
      end
    end

    RSpec.configure do |config|
      config.add_formatter(DiagnosticEventFormatter::Formatter)
    end
  RUBY

  module_function

  def run
    Dir.mktmpdir("rspec-fail-fast-teardown-") do |dir|
      write_fixture(dir)
      runs = run_scenarios(dir)
      print_report(runs)
    end
  rescue StandardError => error
    warn("#{error.class}: #{error.message}")
    warn(error.backtrace)
    exit(2)
  end

  def write_fixture(dir)
    FileUtils.mkdir_p(File.join(dir, "spec"))
    FileUtils.mkdir_p(File.join(dir, "support"))
    File.write(File.join(dir, "spec", "teardown_failure_spec.rb"), SPEC)
    File.write(File.join(dir, "support", "recorder.rb"), RECORDER)
    File.write(File.join(dir, "support", "event_formatter.rb"), FORMATTER)
  end

  def run_scenarios(dir)
    {
      :round1 => execute(
        dir,
        "round1",
        :format => "progress",
        :fail_fast => true,
        :parent_teardown_failure => false,
        :instrument => true
      ),
      :round2 => execute(
        dir,
        "round2",
        :format => "documentation",
        :fail_fast => true,
        :parent_teardown_failure => true,
        :instrument => true
      ),
      :no_fail_fast => execute(
        dir,
        "no_fail_fast",
        :format => "progress",
        :fail_fast => false,
        :parent_teardown_failure => true,
        :instrument => true
      ),
      :without_formatter => execute(
        dir,
        "without_formatter",
        :format => "documentation",
        :fail_fast => true,
        :parent_teardown_failure => true,
        :instrument => false
      )
    }
  end

  def execute(dir, name, options)
    events_path = File.join(dir, "#{name}.events.tsv")
    File.delete(events_path) if File.exist?(events_path)

    env = {
      "RUBYOPT" => nil,
      "SPEC_OPTS" => nil,
      "DIAG_EVENTS" => options[:instrument] ? events_path : nil,
      "PARENT_TEARDOWN_FAILURE" => options[:parent_teardown_failure] ? "1" : nil
    }

    args = ["--no-color", "--order", "defined", "--format", options[:format]]
    args << (options[:fail_fast] ? "--fail-fast" : "--no-fail-fast")
    if options[:instrument]
      args.concat(["--require", File.join(dir, "support", "event_formatter.rb")])
    end
    args << "spec/teardown_failure_spec.rb"

    stdout_path = File.join(dir, "#{name}.stdout.txt")
    stderr_path = File.join(dir, "#{name}.stderr.txt")
    File.delete(stdout_path) if File.exist?(stdout_path)
    File.delete(stderr_path) if File.exist?(stderr_path)

    system(
      env,
      RbConfig.ruby,
      *LOAD_PATH_ARGS,
      RSPEC_EXE,
      *args,
      :out => stdout_path,
      :err => stderr_path,
      :chdir => dir
    )
    status = $?
    raise "could not launch RSpec for #{name}" unless status

    stdout = File.read(stdout_path)
    stderr = File.read(stderr_path)

    {
      :name => name,
      :format => options[:format],
      :fail_fast => options[:fail_fast],
      :instrument => options[:instrument],
      :exit_code => status.exitstatus,
      :stdout => stdout,
      :stderr => stderr,
      :events => read_events(events_path),
      :markers => read_markers(stderr),
      :summary => read_summary("#{stdout}\n#{stderr}"),
      :command => command_for(name, options)
    }
  end

  def command_for(name, options)
    fail_fast = options[:fail_fast] ? "--fail-fast" : "--no-fail-fast"
    require_arg = options[:instrument] ? " --require support/event_formatter" : ""
    "DIAG_EVENTS=#{name}.events.tsv ruby rspec-core/exe/rspec " \
      "--no-color --order defined --format #{options[:format]} " \
      "#{fail_fast}#{require_arg} spec/teardown_failure_spec.rb"
  end

  def read_events(path)
    return [] unless File.exist?(path)

    File.readlines(path, :chomp => true).map do |line|
      fields = line.split("\t", 5)
      Event.new(
        Integer(fields[0]),
        unescape(fields[1]),
        unescape(fields[2]),
        unescape(fields[3]),
        unescape(fields[4])
      )
    end
  end

  def unescape(value)
    value.to_s.gsub(/\\(.)/) do
      { "n" => "\n", "r" => "\r", "t" => "\t", "\\" => "\\" }.fetch(
        Regexp.last_match(1),
        Regexp.last_match(1)
      )
    end
  end

  def read_markers(stderr)
    stderr.lines.filter_map { |line| line[/DIAG_MARKER (\S+)/, 1] }
  end

  def read_summary(output)
    matches = output.scan(
      /^\d+ examples?, \d+ failures?(?:, \d+ errors? occurred outside of examples)?\s*$/
    )
    matches.last&.strip
  end

  def callback(event)
    event.detail[/callback=([^\s]+)/, 1]
  end

  def classification(run)
    events = run[:events]
    starts = events.select { |event| callback(event) == "start" }
    started = events.select { |event| callback(event) == "example_started" }
    finished = events.select { |event| callback(event) == "example_finished" }
    failed = events.select { |event| callback(event) == "example_failed" }
    messages = events.select { |event| callback(event) == "message" }
    selected_count = starts.empty? ? nil : starts.first.detail[/count=(\d+)/, 1].to_i

    started_descriptions = started.map { |event| description(event) }
    unscheduled = SELECTED_EXAMPLES - started_descriptions

    {
      :selected_count => selected_count,
      :started_count => started.size,
      :finished_count => finished.size,
      :failed_examples => failed.map { |event| description(event) },
      :group_errors => messages.map { |event| event.detail },
      :unscheduled => unscheduled
    }
  end

  def description(event)
    event.detail[/description=(.*?) status=/, 1]
  end

  def print_report(runs)
    puts("RSpec fail-fast / after(:context) teardown diagnostic")
    puts("ordering: shared recorder sequence (no wall-clock values)")
    puts("repository: #{ROOT}")

    print_run("round 1: first child example fails, no group-level error", runs[:round1])
    print_run("round 2: same failure plus parent after(:context) raises", runs[:round2])
    print_run("control: round 2 with fail-fast disabled", runs[:no_fail_fast])

    print_comparison(runs)
    print_logger_control(runs[:round2], runs[:without_formatter])
    print_interpretation
  end

  def print_run(title, run)
    puts("\n=== #{title} ===")
    puts("format=#{run[:format]} fail_fast=#{run[:fail_fast]} " \
         "exit=#{run[:exit_code]}")
    puts("command: #{run[:command]}")
    puts("events:")
    if run[:events].empty?
      puts("  (recorder not installed)")
    else
      run[:events].each do |event|
        puts(
          format(
            "  %03d  %-12s %-47s %-45s %s",
            event.sequence,
            event.kind,
            event.notification_class,
            event.target,
            event.detail
          )
        )
      end
    end

    result = classification(run)
    puts("classification:")
    puts("  selected=#{result[:selected_count].inspect} " \
         "started=#{result[:started_count]} finished=#{result[:finished_count]}")
    puts("  failed example entries=#{result[:failed_examples].inspect}")
    puts("  group-level errors=#{result[:group_errors].inspect}")
    puts("  fail-fast unscheduled=#{result[:unscheduled].inspect}")
    puts("  marker order=#{run[:markers].inspect}")
    puts("  CLI summary=#{run[:summary].inspect}")
    puts("  final exit=#{run[:exit_code]}")
  end

  def print_comparison(runs)
    puts("\n=== comparison ===")
    puts("scenario             format         fail-fast  exit  selected  started  failed  group-errors  unscheduled")
    %i[round1 round2 no_fail_fast].each do |name|
      run = runs.fetch(name)
      result = classification(run)
      puts(
        format(
          "%-20s %-14s %-10s %-5d %-9s %-8d %-7d %-13d %d",
          name,
          run[:format],
          run[:fail_fast],
          run[:exit_code],
          result[:selected_count].inspect,
          result[:started_count],
          result[:failed_examples].size,
          result[:group_errors].size,
          result[:unscheduled].size
        )
      )
    end
  end

  def print_logger_control(instrumented, control)
    same_markers = instrumented[:markers] == control[:markers]
    same_summary = instrumented[:summary] == control[:summary]
    same_exit = instrumented[:exit_code] == control[:exit_code]
    passed = same_markers && same_summary && same_exit

    puts("\n=== logger negative control ===")
    puts("instrumented markers=#{instrumented[:markers].inspect}")
    puts("without-formatter markers=#{control[:markers].inspect}")
    puts("same markers=#{same_markers} same summary=#{same_summary} same exit=#{same_exit}")
    puts("result=#{passed ? 'PASS' : 'FAIL'}")
  end

  def print_interpretation
    puts("\n=== interpretation ===")
    puts("* example_started/example_finished/example_failed identify executed example work.")
    puts("* a teardown marker is only a marker event: it has no example_* notification.")
    puts("* an after(:context) exception arrives as MessageNotification; it is not added")
    puts("  to failed_examples and is counted under errors outside examples.")
    puts("* after fail-fast, unstarted examples produce no notification at all; the")
    puts("  difference between StartNotification#count and example_started is their count.")
    puts("* with fail-fast disabled, only scheduling changes: all selected examples run,")
    puts("  while failure/group-error attribution and the default exit code do not.")
  end
end

FailFastTeardownDiagnostic.run
