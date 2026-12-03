# frozen_string_literal: true

require "time"
require "securerandom"
require "sidekiq"
require "sidekiq/metrics/shared"

# This file contains the components which track execution metrics within Sidekiq.
module Sidekiq
  module Metrics
    # One immutable batch of counters removed from the live tracker. A batch
    # remembers both its original time window and exactly which write segments
    # have been acknowledged by Redis. It is safe to retry a failed segment
    # without replaying earlier successful segments, and new executions keep
    # accumulating in the tracker's live counters while the batch is pending.
    class FlushBatch
      attr_reader :time, :id, :segments

      def initialize(time, jobs, grams, mid_term, short_term)
        @time = time.utc
        @id = SecureRandom.hex(8)
        @segments = grams.each_value.map { |gram| [:histogram, gram] }

        nowmid = @time.strftime("%y%m%d|%-H:%M")[0..-2]
        nowshort = @time.strftime("%y%m%d|%-H:%M")
        @segments << [:stats, "j|#{nowmid}", jobs, mid_term]
        @segments << [:stats, "j|#{nowshort}", jobs, short_term]
        @next_segment = 0
      end

      def done?
        @next_segment >= @segments.size
      end

      def current_segment
        @segments[@next_segment]
      end

      def current_segment_id
        @next_segment
      end

      def advance
        @next_segment += 1
      end

      # Dedup records are deliberately independent of the metric time window:
      # a delayed retry may happen in a later minute but still needs to
      # identify this exact batch and segment.
      def dedup_key
        "m|flush|#{@id}"
      end
    end

    class ExecutionTracker
      include Sidekiq::Component

      DEDUP_SCRIPT = <<~LUA
        local marker = KEYS[1]
        if redis.call("HEXISTS", marker, ARGV[1]) == 1 then
          return 0
        end
        local i = 3
        while i <= #ARGV do
          local argc = tonumber(ARGV[i + 1])
          local args = {}
          for j = 1, argc do
            args[j] = ARGV[i + 1 + j]
          end
          redis.call(ARGV[i], unpack(args))
          i = i + argc + 2
        end
        redis.call("HSET", marker, ARGV[1], "1")
        redis.call("EXPIRE", marker, ARGV[2])
        return 1
      LUA

      # LONG_TERM = 90 * 24 * 60 * 60
      MID_TERM = 3 * 24 * 60 * 60
      SHORT_TERM = 8 * 60 * 60

      # Under a prolonged Redis outage we stop taking new snapshots and let
      # the live counters keep accumulating. This preserves the original
      # window of every batch already pending, without growing memory forever
      # or folding unrelated windows together.
      MAX_PENDING_BATCHES = 64

      def initialize(config)
        @config = config
        @jobs = Hash.new(0)
        @totals = Hash.new(0)
        @grams = Hash.new { |hash, key| hash[key] = Histogram.new(key) }
        @lock = Mutex.new
        @flush_lock = Mutex.new
        @pending = []
        @dedup_sha = nil
      end

      def track(queue, klass)
        start = mono_ms
        time_ms = 0
        begin
          begin
            yield
          ensure
            finish = mono_ms
            time_ms = finish - start
          end
          # We don't track time for failed jobs as they can have very unpredictable
          # execution times. more important to know average time for successful jobs so we
          # can better recognize when a perf regression is introduced.
          track_time(klass, time_ms)
        rescue JobRetry::Skip
          # This is raised when iterable job is interrupted.
          track_time(klass, time_ms)
          raise
        rescue Exception
          @lock.synchronize {
            @jobs["#{klass}|f"] += 1
            @totals["f"] += 1
          }
          raise
        ensure
          @lock.synchronize {
            @jobs["#{klass}|p"] += 1
            @totals["p"] += 1
          }
        end
      end

      def flush(time = Time.now)
        @flush_lock.synchronize do
          snapshot(time)
          return nil if @pending.empty?

          count = 0
          redis do |conn|
            until @pending.empty?
              batch = @pending.first
              count += persist_batch(conn, batch) until batch.done?
              clear_dedup(conn, batch)
              @pending.shift
            end
          end
          logger.debug "Flushed #{count} metrics"
          count
        end
      end

      private

      def snapshot(time)
        @lock.synchronize do
          procd = @totals["p"]
          fails = @totals["f"]
          return if procd == 0 && fails == 0
          return if @pending.size >= MAX_PENDING_BATCHES

          @pending << FlushBatch.new(time, @jobs, @grams, MID_TERM, SHORT_TERM)
          reset_instance_variables
        end
      end

      def persist_batch(conn, batch)
        kind, *rest = batch.current_segment
        count = 0
        if kind == :histogram
          gram = rest.first
          _key, commands = gram.redis_commands(batch.time)
        else
          key, rows, ttl = rest
          commands = []
          rows.each_pair do |field, value|
            commands << [:hincrby, [key, field, value]]
            count += 1
          end
          commands << [:expire, [key, ttl]]
        end

        persist_commands(conn, batch, commands)
        batch.advance
        count
      end

      def persist_commands(conn, batch, commands)
        if dedup_supported?(conn)
          argv = [batch.current_segment_id.to_s, MID_TERM.to_s]
          commands.each do |name, args|
            argv << name.to_s << args.size.to_s
            argv.concat(args.map(&:to_s))
          end
          execute_dedup(conn, batch, argv)
        else
          conn.pipelined do |pipe|
            commands.each { |name, args| pipe.public_send(name, *args) }
          end
        end
      end

      def dedup_supported?(conn)
        conn.respond_to?(:evalsha) && conn.respond_to?(:script)
      end

      def execute_dedup(conn, batch, argv)
        sha = @dedup_sha ||= conn.script(:load, DEDUP_SCRIPT)
        conn.evalsha(sha, [batch.dedup_key], argv)
      rescue => ex
        raise unless ex.message.include?("NOSCRIPT")

        @dedup_sha = conn.script(:load, DEDUP_SCRIPT)
        conn.evalsha(@dedup_sha, [batch.dedup_key], argv)
      end

      def clear_dedup(conn, batch)
        return unless dedup_supported?(conn) && conn.respond_to?(:del)

        conn.del(batch.dedup_key)
      rescue
        # The marker has a TTL and is bounded by MAX_PENDING_BATCHES while
        # a batch is pending. Cleanup failure must not turn an acknowledged
        # flush into a false failure.
      end

      def track_time(klass, time_ms)
        @lock.synchronize {
          @grams[klass].record_time(time_ms)
          @jobs["#{klass}|ms"] += time_ms
          @totals["ms"] += time_ms
        }
      end

      def reset_instance_variables
        @totals = Hash.new(0)
        @jobs = Hash.new(0)
        @grams = Hash.new { |hash, key| hash[key] = Histogram.new(key) }
      end
    end

    class Middleware
      include Sidekiq::ServerMiddleware

      def initialize(options)
        @exec = options
      end

      def call(_instance, hash, queue, &block)
        @exec.track(queue, hash["wrapped"] || hash["class"], &block)
      end
    end
  end
end

Sidekiq.configure_server do |config|
  exec = Sidekiq::Metrics::ExecutionTracker.new(config)
  config.server_middleware do |chain|
    chain.add Sidekiq::Metrics::Middleware, exec
  end
  config.on(:beat) do
    exec.flush
  end
  config.on(:exit) do
    exec.flush
  end
end
