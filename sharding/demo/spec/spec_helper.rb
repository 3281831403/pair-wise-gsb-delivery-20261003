# Shared instrumentation so the acceptance harness can assert that the context
# lifecycle of a top-level group runs exactly once across the whole batch, and
# that every example runs exactly once across all replayed shards.
module ShardObservability
  LOG_PATH = ENV['RSPEC_SHARD_LOG']

  def self.record(line)
    return unless LOG_PATH

    File.open(LOG_PATH, 'a') { |file| file.puts(line) }
  end
end

RSpec.configure do |config|
  config.include ShardObservability
end

RSpec.configure do |config|
  config.before(:each) do
    ShardObservability.record("example #{RSpec.current_example.id}")
  end
end
