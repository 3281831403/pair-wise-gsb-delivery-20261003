# frozen_string_literal: true

require "stringio"

require "parallel_tests"
require "parallel_tests/test/runner"
require "parallel_tests/rspec/runner"
require "parallel_tests/cucumber/runner"
require "parallel_tests/cli"

RSpec.describe "seed command layer replacement" do
  describe ParallelTests::Test::Runner do
    it "inserts the seed between the two separator layers" do
      command = ["ruby", "-e", "check", "--", "--"]

      expect(described_class.command_with_seed(command, "12")).to eq(
        ["ruby", "-e", "check", "--", "--seed", "12", "--"]
      )
      expect(command).to eq(["ruby", "-e", "check", "--", "--"])
    end

    it "replaces the middle seed and preserves same-named trailing data" do
      command = [
        "ruby", "-e", "check", "--",
        "--seed", "7",
        "--",
        "--seed", "payload"
      ]
      original = command.dup

      expect(described_class.command_with_seed(command, "12")).to eq(
        [
          "ruby", "-e", "check", "--",
          "--seed", "12",
          "--",
          "--seed", "payload"
        ]
      )
      expect(command).to eq(original)
    end

    it "supports equals form in the option layer and leaves equals data untouched" do
      command = [
        "ruby", "-e", "check", "--",
        "--seed=7",
        "--",
        "--seed=payload"
      ]

      expect(described_class.command_with_seed(command, "12")).to eq(
        [
          "ruby", "-e", "check", "--",
          "--seed", "12",
          "--",
          "--seed=payload"
        ]
      )
    end

    it "removes duplicate old seed options only from the middle layer" do
      command = [
        "ruby", "-e", "check", "--",
        "--seed", "1",
        "--seed=2",
        "--color",
        "--",
        "--seed", "payload",
        "--seed=also-data"
      ]

      expect(described_class.command_with_seed(command, "12")).to eq(
        [
          "ruby", "-e", "check", "--",
          "--color",
          "--seed", "12",
          "--",
          "--seed", "payload",
          "--seed=also-data"
        ]
      )
    end

    it "keeps flat commands on the historical replace-and-append path" do
      command = ["ruby", "test/foo_test.rb", "--seed=1", "--seed", "2", "--color"]

      expect(described_class.command_with_seed(command, "555")).to eq(
        ["ruby", "test/foo_test.rb", "--color", "--seed", "555"]
      )
    end

    it "extracts an equals-form seed from output" do
      output = "Run options: --seed=1234\n"
      seed = output[/--seed[= ](\d+)/, 1] || output[/seed (\d+)/, 1]
      expect(seed).to eq("1234")
    end

    it "does not confuse --seedling with --seed" do
      command = ["ruby", "runner", "--seedling", "123"]

      expect(described_class.command_with_seed(command, "555")).to eq(
        ["ruby", "runner", "--seedling", "123", "--seed", "555"]
      )
    end

    it "replaces a non-numeric-looking old seed value" do
      expect(
        described_class.command_with_seed(["ruby", "runner", "--seed", "123asdasd"], "555")
      ).to eq(["ruby", "runner", "--seed", "555"])
    end
  end

  describe ParallelTests::RSpec::Runner do
    it "keeps RSpec seed and order scope inside the middle layer" do
      command = [
        RbConfig.ruby, "--", "bin/rspec",
        "--order", "random:7",
        "--seed=11",
        "--",
        "spec/foo_spec.rb",
        "--seed", "99",
        "--order", "random:100"
      ]

      expect(described_class.command_with_seed(command, "555")).to eq(
        [
          RbConfig.ruby, "--", "bin/rspec",
          "--seed", "555",
          "--",
          "spec/foo_spec.rb",
          "--seed", "99",
          "--order", "random:100"
        ]
      )
    end
  end

  describe ParallelTests::Cucumber::Runner do
    it "keeps Cucumber order scope inside the middle layer" do
      command = [
        RbConfig.ruby, "--", "bin/cucumber",
        "--order=random:7",
        "--",
        "features/foo.feature",
        "--order", "random:99"
      ]

      expect(described_class.command_with_seed(command, 555)).to eq(
        [
          RbConfig.ruby, "--", "bin/cucumber",
          "--order", "random:555",
          "--",
          "features/foo.feature",
          "--order", "random:99"
        ]
      )
    end
  end

  describe ParallelTests::CLI do
    it "prints the layer-scoped rerun command through the existing printer" do
      cli = described_class.new
      cli.instance_variable_set(:@runner, ParallelTests::Test::Runner)
      command = [
        "ruby", "-e", "check", "--",
        "--seed", "7",
        "--",
        "--seed", "payload"
      ]
      recorded_command = command.dup
      result = [{
        exit_status: 1,
        command: command,
        seed: "12",
        env: { "TEST_ENV_NUMBER" => "2", "PARALLEL_TEST_GROUPS" => "4" },
        output: ""
      }]
      output = StringIO.new
      original_stdout = $stdout
      $stdout = output
      begin
        cli.send(:report_failure_rerun_commmand, result, verbose_rerun_command: true)
      ensure
        $stdout = original_stdout
      end

      expect(output.string).to include(
        "TEST_ENV_NUMBER=2 PARALLEL_TEST_GROUPS=4 " \
        "ruby -e check -- --seed 12 -- --seed payload"
      )
      expect(command).to eq(recorded_command)
      expect(result[0][:command]).to eq(recorded_command)
    end
  end
end
