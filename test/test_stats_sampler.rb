# frozen_string_literal: true

require 'minitest/autorun'
require 'dalli'

class StatsSamplerTest < Minitest::Test
  class FakeClock
    def initialize(seconds = 0.0)
      @seconds = seconds
    end

    def call
      Time.at(@seconds)
    end

    def tick(seconds)
      @seconds += seconds
    end
  end

  class FakeServer
    attr_reader :name

    def initialize(name, steps, clock)
      @name = name
      @steps = steps
      @clock = clock
      @index = 0
    end

    def alive?
      true
    end

    def request(operation, *_args)
      return true if operation == :reset_stats

      step = @steps.fetch(@index)
      @index += 1
      @clock.tick(step[:delay] || 0)
      raise step[:error] if step[:error]

      step[:stats]
    end
  end

  class FakeRing
    attr_reader :servers

    def initialize(servers)
      @servers = servers
    end

    def close; end
  end

  def test_reports_current_and_previous_with_staggered_sampling_times
    clock = FakeClock.new
    a = FakeServer.new('a:11211', [
                         { stats: stats(pid: 101, uptime: 10, time: 1000, hits: 40), delay: 2 },
                         { stats: stats(pid: 101, uptime: 12, time: 1002, hits: 44), delay: 1 },
                         { stats: stats(pid: 101, uptime: 14, time: 1004, hits: 48), delay: 1 },
                         { stats: stats(pid: 101, uptime: 16, time: 1006, hits: 52), delay: 1 }
                       ], clock)
    b = FakeServer.new('b:11211', [
                         { stats: stats(pid: 201, uptime: 10, time: 1000, hits: 18), delay: 3 },
                         { stats: nil, delay: 0 },
                         { stats: stats(pid: 201, uptime: 13, time: 1003, hits: 2), delay: 1 },
                         { stats: stats(pid: 201, uptime: 15, time: 1005, hits: 6), delay: 1 }
                       ], clock)
    sampler = Dalli::StatsSampler.new([a, b], clock: clock)

    first = sampler.sample
    assert_equal :first_sample, first[:servers]['a:11211'][:status]
    assert_equal :first_sample, first[:servers]['b:11211'][:status]
    refute first[:servers]['a:11211'][:comparable]
    assert_empty first[:aggregate][:intervals]

    second = sampler.sample
    a_node = second[:servers]['a:11211']
    b_node = second[:servers]['b:11211']

    assert_equal 44, a_node[:current]['get_hits'].to_i
    assert_equal 40, a_node[:previous]['get_hits'].to_i
    assert_equal :continuous, a_node[:status]
    assert a_node[:comparable]
    assert_equal 4, a_node[:interval][:delta]['get_hits']
    assert_in_delta 4.0, a_node[:interval][:duration], 0.001
    assert_in_delta 1.0, a_node[:interval][:rate]['get_hits'], 0.001

    assert_nil b_node[:current]
    assert_equal 18, b_node[:previous]['get_hits'].to_i
    assert_equal :unavailable, b_node[:status]
    refute b_node[:comparable]
    assert_nil b_node[:interval]

    assert_equal ['a:11211'], second[:aggregate][:contributors]
    assert_equal 4, second[:aggregate][:delta]['get_hits']
    assert_in_delta 1.0, second[:aggregate][:rate]['get_hits'], 0.001
    refute second[:aggregate][:complete]

    third = sampler.sample
    b_node = third[:servers]['b:11211']
    assert_equal 2, b_node[:current]['get_hits'].to_i
    assert_equal 18, b_node[:previous]['get_hits'].to_i
    assert_equal :reset, b_node[:status]
    assert b_node[:reset]
    refute b_node[:comparable]
    assert_nil b_node[:interval]
    assert_equal 2, b_node[:generation]
    assert_equal 1, b_node[:previous_generation]
    assert_equal ['a:11211'], third[:aggregate][:contributors]

    fourth = sampler.sample
    b_node = fourth[:servers]['b:11211']
    assert_equal :continuous, b_node[:status]
    assert b_node[:comparable]
    assert_equal 4, b_node[:interval][:delta]['get_hits']
    assert_equal %w[a:11211 b:11211], fourth[:aggregate][:contributors]
  end

  def test_unknown_identity_keeps_uncertainty_and_excludes_interval
    clock = FakeClock.new
    server = FakeServer.new('unknown:11211', [
                              { stats: { 'get_hits' => '10' }, delay: 1 },
                              { stats: { 'get_hits' => '12' }, delay: 1 }
                            ], clock)
    sampler = Dalli::StatsSampler.new([server], clock: clock)

    sampler.sample
    report = sampler.sample
    node = report[:servers]['unknown:11211']

    assert_equal :identity_unknown, node[:status]
    refute node[:identity_known]
    refute node[:comparable]
    assert_nil node[:interval]
    assert_empty report[:aggregate][:intervals]
    assert_equal :identity_unknown, report[:aggregate][:excluded]['unknown:11211']
  end

  def test_recovery_after_a_missed_round_is_a_new_baseline
    clock = FakeClock.new
    server = FakeServer.new('gap:11211', [
                              { stats: stats(pid: 501, uptime: 10, time: 1000, hits: 18), delay: 1 },
                              { stats: nil, delay: 0 },
                              { stats: stats(pid: 501, uptime: 13, time: 1003, hits: 20), delay: 1 },
                              { stats: stats(pid: 501, uptime: 15, time: 1005, hits: 24), delay: 1 }
                            ], clock)
    sampler = Dalli::StatsSampler.new([server], clock: clock)

    sampler.sample
    unavailable = sampler.sample
    assert_equal :unavailable, unavailable[:servers]['gap:11211'][:status]

    recovered = sampler.sample
    node = recovered[:servers]['gap:11211']
    assert_equal 20, node[:current]['get_hits'].to_i
    assert_equal 18, node[:previous]['get_hits'].to_i
    assert_equal :continuity_unknown, node[:status]
    assert node[:gap]
    refute node[:comparable]
    assert_nil node[:interval]
    assert_empty recovered[:aggregate][:intervals]

    next_report = sampler.sample
    node = next_report[:servers]['gap:11211']
    assert_equal :continuous, node[:status]
    assert node[:comparable]
    assert_equal 4, node[:interval][:delta]['get_hits']
  end

  def test_one_failed_server_does_not_hide_another_servers_sample
    clock = FakeClock.new
    failed = FakeServer.new('failed:11211', [
                              { error: RuntimeError.new('boom'), delay: 1 }
                            ], clock)
    healthy = FakeServer.new('healthy:11211', [
                               { stats: stats(pid: 601, uptime: 10, time: 1000, hits: 30), delay: 2 }
                             ], clock)
    sampler = Dalli::StatsSampler.new([failed, healthy], clock: clock)

    report = sampler.sample
    failed_node = report[:servers]['failed:11211']
    healthy_node = report[:servers]['healthy:11211']

    assert_equal :unavailable, failed_node[:status]
    assert_nil failed_node[:current]
    assert_equal 'RuntimeError', failed_node[:error][:class]
    assert_equal :first_sample, healthy_node[:status]
    assert_equal 30, healthy_node[:current]['get_hits'].to_i
    assert_equal %w[failed:11211 healthy:11211], report[:aggregate][:excluded].keys
    refute report[:aggregate][:complete]
  end

  def test_a_server_missing_from_the_configuration_breaks_continuity
    clock = FakeClock.new
    server = FakeServer.new('removed:11211', [
                              { stats: stats(pid: 701, uptime: 10, time: 1000, hits: 18), delay: 1 },
                              { stats: stats(pid: 701, uptime: 13, time: 1003, hits: 20), delay: 1 }
                            ], clock)
    sampler = Dalli::StatsSampler.new([server], clock: clock)

    sampler.sample
    sampler.servers = []
    sampler.sample
    sampler.servers = [server]
    report = sampler.sample
    node = report[:servers]['removed:11211']

    assert_equal :continuity_unknown, node[:status]
    assert node[:spans_gap]
    refute node[:comparable]
    assert_nil node[:interval]
  end

  def test_client_reset_stats_starts_a_new_generation
    clock = FakeClock.new
    server = FakeServer.new('client-reset:11211', [
                              { stats: stats(pid: 801, uptime: 10, time: 1000, hits: 40), delay: 1 },
                              { stats: stats(pid: 801, uptime: 12, time: 1002, hits: 2), delay: 1 },
                              { stats: stats(pid: 801, uptime: 14, time: 1004, hits: 6), delay: 1 }
                            ], clock)
    client = Dalli::Client.new('localhost:11211',
                               stats_clock: clock,
                               stats_monotonic_clock: clock)
    ring = FakeRing.new([server])
    client.define_singleton_method(:ring) { ring }

    first = client.stats_report
    assert_equal :first_sample, first[:servers]['client-reset:11211'][:status]

    assert_equal [true], client.reset_stats
    after_reset = client.stats_report
    node = after_reset[:servers]['client-reset:11211']
    assert_equal :reset, node[:status]
    assert_equal 2, node[:generation]
    refute node[:comparable]

    next_report = client.stats_report
    node = next_report[:servers]['client-reset:11211']
    assert_equal :continuous, node[:status]
    assert node[:comparable]
    assert_equal 4, node[:interval][:delta]['get_hits']
  ensure
    client&.close
  end

  def test_replaced_instance_starts_a_new_generation
    clock = FakeClock.new
    server = FakeServer.new('replace:11211', [
                              { stats: stats(pid: 301, uptime: 10, time: 1000, hits: 20), delay: 1 },
                              { stats: stats(pid: 302, uptime: 2, time: 1002, hits: 3), delay: 1 },
                              { stats: stats(pid: 302, uptime: 4, time: 1004, hits: 7), delay: 1 }
                            ], clock)
    sampler = Dalli::StatsSampler.new([server], clock: clock)

    sampler.sample
    replaced = sampler.sample
    node = replaced[:servers]['replace:11211']
    assert_equal :instance_replaced, node[:status]
    assert node[:instance_replaced]
    assert_equal 2, node[:generation]
    refute node[:comparable]

    next_report = sampler.sample
    node = next_report[:servers]['replace:11211']
    assert_equal :continuous, node[:status]
    assert_equal 2, node[:generation]
    assert node[:comparable]
    assert_equal 4, node[:interval][:delta]['get_hits']
  end

  def test_explicit_reset_invalidates_the_next_comparison
    clock = FakeClock.new
    server = FakeServer.new('reset:11211', [
                              { stats: stats(pid: 401, uptime: 10, time: 1000, hits: 10), delay: 1 },
                              { stats: stats(pid: 401, uptime: 12, time: 1002, hits: 14), delay: 1 },
                              { stats: stats(pid: 401, uptime: 14, time: 1004, hits: 20), delay: 1 },
                              { stats: stats(pid: 401, uptime: 16, time: 1006, hits: 24), delay: 1 }
                            ], clock)
    sampler = Dalli::StatsSampler.new([server], clock: clock)

    2.times { sampler.sample }
    sampler.invalidate('reset:11211')
    report = sampler.sample
    node = report[:servers]['reset:11211']
    assert_equal :reset, node[:status]
    assert node[:reset]
    assert_equal 2, node[:generation]
    refute node[:comparable]

    fourth = sampler.sample
    node = fourth[:servers]['reset:11211']
    assert_equal :continuous, node[:status]
    assert node[:comparable]
    assert_equal 4, node[:interval][:delta]['get_hits']
  end

  private

  def stats(pid:, uptime:, time:, hits:)
    {
      'pid' => pid.to_s,
      'uptime' => uptime.to_s,
      'time' => time.to_s,
      'cmd_get' => hits.to_s,
      'get_hits' => hits.to_s
    }
  end
end
