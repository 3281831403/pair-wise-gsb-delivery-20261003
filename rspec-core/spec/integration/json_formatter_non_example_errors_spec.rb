require 'support/aruba_support'
require 'json'

RSpec.describe 'JSON formatter errors outside of examples' do
  include_context "aruba support"

  let(:failure_exit_code) { rand(2..98) }
  let(:error_exit_code) { failure_exit_code + 1 } # 3..100

  before do
    RSpec.configure do |c|
      c.filter_gems_from_backtrace "gems/aruba"
      c.filter_gems_from_backtrace "gems/bundler"
      c.backtrace_exclusion_patterns << %r{/rspec-core/spec/} << %r{rspec_with_simplecov}
      c.failure_exit_code = failure_exit_code
      c.error_exit_code = error_exit_code
    end
  end

  def parsed_json_output
    JSON.parse(last_cmd_stdout)
  end

  it 'reports suite hook failures alongside ordinary example results' do
    write_file_formatted "the_spec.rb", "
      RSpec.configure do |c|
        c.after(:suite) { raise 'suite hook boom' }
      end

      RSpec.describe 'Math' do
        it('fails')  { expect(1).to eq(2) }
        it('passes') { expect(1).to eq(1) }
      end
    "

    run_command "--order defined --format json the_spec.rb"
    expect(last_cmd_exit_status).to eq(error_exit_code)

    parsed = parsed_json_output
    expect(parsed["summary"]).to include(
      "example_count" => 2,
      "failure_count" => 1,
      "errors_outside_of_examples_count" => 1
    )

    examples = parsed["examples"]
    expect(examples.map { |e| e["id"] }).to eq ["./the_spec.rb[1:1]", "./the_spec.rb[1:2]"]
    expect(examples.map { |e| e["status"] }).to eq %w[failed passed]

    errors = parsed["errors_outside_of_examples"]
    expect(errors.size).to eq 1
    expect(errors.first["sequence"]).to eq 1
    expect(errors.first["phase"]).to eq "suite_hook"
    expect(errors.first["source"]).to eq "An error occurred in an `after(:suite)` hook."
    expect(errors.first["exception"]["class"]).to eq "RuntimeError"
    expect(errors.first["exception"]["message"]).to eq "suite hook boom"
    expect(errors.first["exception"]["backtrace"].first).to include("./the_spec.rb:2")
  end

  it 'reports load errors without fabricating failures for examples that never ran' do
    write_file_formatted "broken_spec.rb", "
      RSpec.describe 'Defined before the error' do
        it('never runs') { expect(1).to eq(1) }
      end

      boom
    "

    write_file_formatted "other_spec.rb", "
      RSpec.describe 'Defined in a loadable file' do
        it('never runs either') { expect(1).to eq(1) }
      end
    "

    run_command "--order defined --format json broken_spec.rb other_spec.rb"
    expect(last_cmd_exit_status).to eq(error_exit_code)

    parsed = parsed_json_output
    expect(parsed["summary"]).to include(
      "example_count" => 0,
      "failure_count" => 0,
      "errors_outside_of_examples_count" => 1
    )
    expect(parsed["examples"]).to eq []

    errors = parsed["errors_outside_of_examples"]
    expect(errors.size).to eq 1
    expect(errors.first["sequence"]).to eq 1
    expect(errors.first["phase"]).to eq "load"
    expect(errors.first["source"]).to eq "An error occurred while loading ./broken_spec.rb."
    expect(errors.first["exception"]["class"]).to eq "NameError"
    expect(errors.first["exception"]["backtrace"].first).to include("./broken_spec.rb:5")
  end

  it 'serializes custom exceptions with nested causes' do
    write_file_formatted "custom_error_spec.rb", "
      class WidgetError < StandardError; end

      begin
        raise 'the root cause'
      rescue StandardError
        raise WidgetError, 'widget exploded'
      end
    "

    run_command "--order defined --format json custom_error_spec.rb"
    expect(last_cmd_exit_status).to eq(error_exit_code)

    errors = parsed_json_output["errors_outside_of_examples"]
    expect(errors.size).to eq 1
    expect(errors.first["phase"]).to eq "load"
    expect(errors.first["exception"]["class"]).to eq "WidgetError"
    expect(errors.first["exception"]["message"]).to eq "widget exploded"
    expect(errors.first["exception"]["cause"]["class"]).to eq "RuntimeError"
    expect(errors.first["exception"]["cause"]["message"]).to eq "the root cause"
  end

  it 'attributes repeated events for the same exception object to their own context' do
    write_file_formatted "the_spec.rb", "
      RSpec.configure do |c|
        c.before(:suite) do
          begin
            raise 'shared boom'
          rescue RuntimeError => e
            $shared_exception = e
            raise
          end
        end

        c.after(:suite) { raise $shared_exception }
      end

      RSpec.describe { it { } }
    "

    run_command "--order defined --format json the_spec.rb"
    expect(last_cmd_exit_status).to eq(error_exit_code)

    errors = parsed_json_output["errors_outside_of_examples"]
    expect(errors.map { |e| e["sequence"] }).to eq [1, 2]
    expect(errors.map { |e| e["phase"] }).to eq %w[suite_hook suite_hook]
    expect(errors.map { |e| e["source"] }).to eq [
      "An error occurred in a `before(:suite)` hook.",
      "An error occurred in an `after(:suite)` hook."
    ]
    expect(errors.map { |e| e["exception"]["message"] }).to eq ["shared boom", "shared boom"]
  end

  it 'delivers the same events in the same order to a pre-registered formatter' do
    write_file_formatted "event_recorder_formatter.rb", "
      class EventRecorderFormatter
        RSpec::Core::Formatters.register self, :start, :message, :example_passed,
                                         :example_failed, :stop, :dump_summary, :close

        def self.events
          @events ||= []
        end

        def initialize(_output)
        end

        [:start, :message, :example_passed, :example_failed, :stop, :dump_summary, :close].each do |event|
          define_method(event) do |_notification|
            EventRecorderFormatter.events << event
          end
        end
      end
    "

    write_file_formatted "the_spec.rb", "
      RSpec.configure do |c|
        c.after(:suite) { raise 'suite hook boom' }
      end

      RSpec.describe 'Math' do
        it('fails')  { expect(1).to eq(2) }
        it('passes') { expect(1).to eq(1) }
      end
    "

    run_command "--order defined --require ./event_recorder_formatter --format EventRecorderFormatter --format json the_spec.rb"
    expect(last_cmd_exit_status).to eq(error_exit_code)

    expect(EventRecorderFormatter.events).to eq [
      :start, :example_failed, :example_passed, :message, :stop, :dump_summary, :close
    ]

    # The JSON report is unaffected by the presence of the other formatter.
    expect(parsed_json_output["errors_outside_of_examples"].first["phase"]).to eq "suite_hook"
  end
end
