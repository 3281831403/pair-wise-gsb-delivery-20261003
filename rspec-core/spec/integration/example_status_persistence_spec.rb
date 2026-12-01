require 'support/aruba_support'
require 'rspec/core/example_status_persister'

RSpec.describe 'Example status persistence with brackets in spec paths' do
  include_context "aruba support"

  let(:worker_path) { "spec/[fast]/worker_spec.rb" }
  let(:legacy_path) { "spec/[fast]/legacy[not-scoped]" }

  before do
    write_file_formatted "spec/spec_helper.rb", "
      RSpec.configure do |c|
        c.example_status_persistence_file_path = 'examples.txt'
      end
    "

    examples = (1..10).map do |index|
      expectation = [2, 10].include?(index) ? "expect(#{index}).to eq(0)" : "expect(#{index}).to eq(#{index})"
      "  example('example #{index}') { #{expectation} }"
    end.join("\n")

    write_file worker_path, <<-RUBY
RSpec.describe 'worker' do
#{examples}
end
    RUBY

    write_file legacy_path, ""
  end

  it 'keeps failed examples when previous statuses use relative paths' do
    statuses = [
      example_status("./#{worker_path}", "1:2"),
      example_status("./#{worker_path}", "1:10"),
      example_status("spec/[fast]/deleted_spec.rb", "1:2"),
      example_status("./#{legacy_path}")
    ]
    write_file "examples.txt", RSpec::Core::ExampleStatusDumper.dump(statuses)

    run_only_failures(worker_path)

    expect(last_cmd_stdout).to include("2 examples, 2 failures")
    expect(last_cmd_stdout).to include("example 2", "example 10")
    expect_persisted_ids(expected_persisted_ids)
  end

  it 'matches previous statuses that use absolute paths and preserves the located examples' do
    absolute_worker_path = cd('.') { File.expand_path(worker_path) }
    statuses = [
      example_status("./#{worker_path}", "1:2"),
      example_status(absolute_worker_path, "1:10"),
      example_status("spec/[fast]/deleted_spec.rb", "1:2"),
      example_status("./#{legacy_path}")
    ]
    write_file "examples.txt", RSpec::Core::ExampleStatusDumper.dump(statuses)

    run_only_failures(absolute_worker_path)

    expect(last_cmd_stdout).to include("2 examples, 2 failures")
    expect(last_cmd_stdout).to include("example 2", "example 10")
    expect_persisted_ids(expected_persisted_ids)

    run_failed_rerun_entry
    expect(last_cmd_stdout).to include("1 example, 1 failure")
  end

  def example_status(path, scoped_id=nil)
    id = scoped_id ? "#{path}[#{scoped_id}]" : path
    { :example_id => id, :status => "failed", :run_time => "1 second" }
  end

  def run_only_failures(path)
    run_command "--require ./spec/spec_helper --only-failures --order defined #{path}"
  end

  def expect_persisted_ids(expected_ids)
    persisted = RSpec::Core::ExampleStatusParser.parse(File.read("examples.txt"))
    expect(persisted.map { |status| status.fetch(:example_id) }).to eq(expected_ids)
  end

  def expected_persisted_ids
    ["./#{legacy_path}", *(1..10).map { |index| "./#{worker_path}[1:#{index}]" }]
  end

  def run_failed_rerun_entry
    command = last_cmd_stdout[/Failed examples:\s+rspec (\S+) #/, 1]
    run_command command
  end
end
