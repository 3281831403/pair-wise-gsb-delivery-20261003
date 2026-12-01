require 'optparse'
require_relative '../rspec_shard'

module RSpecShard
  # Command line front end. Everything after `--` (or any argument not consumed
  # by the subcommand's own options) is passed through to RSpec untouched so the
  # plan is constrained by the runner's real files, line numbers and tags.
  class CLI
    def self.run(argv, out: $stdout, err: $stderr)
      new(argv, out, err).run
    end

    def initialize(argv, out, err)
      @argv = argv.dup
      @out = out
      @err = err
    end

    def run
      command = @argv.shift
      case command
      when 'generate' then generate
      when 'replay' then replay
      when nil, '-h', '--help', 'help' then help
      else
        @err.puts "Unknown command: #{command}"
        @err.puts
        @err.puts help_text
        1
      end
    end

    private

    def generate
      options = { shards: 1, timing: nil }
      parser = OptionParser.new do |opts|
        opts.banner = 'Usage: rspec-shard generate --plan FILE --shards N [--timing FILE] -- [RSPEC ARGS...]'
        opts.on('--plan FILE', 'Write the generated shard plan to FILE') { |v| options[:plan] = v }
        opts.on('--shards N', Integer, 'Number of shards to produce') { |v| options[:shards] = v }
        opts.on('--timing FILE', 'JSON file of prior example runtimes') { |v| options[:timing] = v }
        opts.on('-h', '--help', 'Show help') { options[:help] = true }
      end
      rspec_args = split_passthrough(parser)
      return print_help(parser) if options[:help]

      unless options[:plan] && options[:shards]
        @err.puts "Both --plan and --shards are required\n\n"
        @err.puts parser.help
        return 1
      end

      return Producer.generate(
        plan_path: options[:plan],
        shard_count: options[:shards],
        timing_path: options[:timing],
        rspec_args: rspec_args,
        out: @out, err: @err
      )
    end

    def replay
      options = { shard: nil, plan: nil, strict: true }
      parser = OptionParser.new do |opts|
        opts.banner = 'Usage: rspec-shard replay --plan FILE --shard N [--no-strict] -- [RSPEC ARGS...]'
        opts.on('--plan FILE', 'Archived plan to replay') { |v| options[:plan] = v }
        opts.on('--shard N', Integer, 'Zero-based shard index to run') { |v| options[:shard] = v }
        opts.on('--[no-]strict', 'Refuse to run when plan and candidates differ (default: true)') do |v|
          options[:strict] = v
        end
        opts.on('-h', '--help', 'Show help') { options[:help] = true }
      end
      rspec_args = split_passthrough(parser)
      return print_help(parser) if options[:help]

      unless options[:plan] && !options[:shard].nil?
        @err.puts "Both --plan and --shard are required\n\n"
        @err.puts parser.help
        return 1
      end

      Replayer.run(
        plan_path: options[:plan],
        shard_index: options[:shard],
        filter_args: rspec_args,
        out: @out, err: @err,
        strict: options[:strict]
      )
    end

    # Parses only the leading options, treating everything after a literal `--`
    # (and any leftover positional args) as the RSpec argument list.
    def split_passthrough(parser)
      separator = @argv.index('--')
      own_args = separator ? @argv[0...separator] : @argv
      passthrough = separator ? @argv[(separator + 1)..] : []
      parser.order!(own_args)
      passthrough + own_args
    end

    def print_help(parser)
      @out.puts parser.help
      0
    end

    def help
      @out.puts help_text
      0
    end

    def help_text
      <<~TEXT
        rspec-shard: archiveable, replayable RSpec shard plans

          rspec-shard generate --plan FILE --shards N [--timing FILE] -- [rspec args...]
          rspec-shard replay   --plan FILE --shard N [--no-strict] -- [rspec args...]

        RSpec args (files, file:line, ids, -t tags) are passed through after `--`
        and constrain both plan generation and replay.
      TEXT
    end
  end

  # Wraps the generation steps so the CLI stays thin.
  module Producer
    module_function

    def generate(plan_path:, shard_count:, timing_path:, rspec_args:, out:, err:)
      timing = Timing.load(timing_path)
      groups = Collector.top_level_groups(rspec_args, err: err, out: out)

      if groups.empty?
        err.puts 'No runnable example groups matched the given RSpec filters; no plan written.'
        return RSpec.configuration.failure_exit_code
      end

      shards = PlanBuilder.build(groups, shard_count: shard_count, timing: timing)
      fingerprint = Collector.filter_fingerprint(RSpec.configuration)
      plan = Plan.build(
        shards, shard_count: shard_count,
                filter_fingerprint: fingerprint, args: rspec_args
      )
      plan.write(plan_path)

      print_summary(plan, out)
      0
    end

    def print_summary(plan, out)
      out.puts "Wrote plan with #{plan.shard_count} shard(s):"
      plan.shards.each do |shard|
        ids = shard.group_ids.join(', ')
        out.puts '  shard %d  ~%6.2fs  %s' % [shard.index, shard.total_weight, ids]
      end
    end
  end
end
