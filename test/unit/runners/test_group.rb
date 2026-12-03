require "helper"
require "sshkit"

module SSHKit
  module Runner
    class TestGroup < UnitTest
      def setup
        super
        SSHKit.config.backend = SSHKit::Backend::Printer
      end

      def test_wraps_ruby_standard_error_in_execute_error
        localhost = Host.new(:local)
        runner = Group.new([localhost]) { raise "oh no!" }
        error = assert_raises(SSHKit::Runner::ExecuteError) do
          runner.execute
        end
        assert_match(/while executing.*localhost/, error.message)
      end

      def test_dynamically_refills_slots_with_a_domain_limit
        hosts = hosts_with_domains("x1" => "X", "x2" => "X", "y1" => "Y", "y2" => "Y")
        started = Queue.new
        releases = Hash.new { |hash, key| hash[key] = Queue.new }
        runner = Group.new(hosts, dynamic: true, limit: 2, domain_limit: 1, wait: 0) do |host|
          started << host.hostname
          releases[host.hostname].pop
        end
        execution = Thread.new { runner.execute }

        begin
          assert_equal %w{x1 y1}, [started.pop, started.pop].sort

          releases["y1"] << true
          assert_equal "y2", started.pop
          assert_equal 2, runner.slot_for(hosts[3])
          assert_nil runner.slot_for(hosts[1])

          releases["x1"] << true
          assert_equal "x2", started.pop
          assert_equal 1, runner.slot_for(hosts[1])

          releases["y2"] << true
          releases["x2"] << true
          execution.join(5)
          assert_equal [1, 1, 2, 2], runner.results.map(&:slot)
        ensure
          releases.each { |_hostname, queue| queue << true }
          execution.join(5)
        end
      end

      def test_fail_fast_records_the_failure_and_does_not_admit_remaining_targets
        hosts = hosts_with_domains("a" => "A", "b" => "B", "c" => "C")
        runner = Group.new(hosts, dynamic: true, limit: 1, wait: 0) do |host|
          raise "boom" if host.hostname == "a"
        end

        error = assert_raises(SSHKit::Runner::ExecuteError) { runner.execute }
        assert_equal "boom", error.cause.message

        results = runner.results
        assert_equal :failed, results[0].status
        assert_equal "boom", results[0].error.message
        assert_equal :not_started, results[1].status
        assert_equal :not_started, results[2].status
        assert_match(/fail-fast.*a failed/, results[1].reason)
      end

      def test_continue_policy_admits_remaining_targets_after_a_failure
        hosts = hosts_with_domains("a" => "A", "b" => "B", "c" => "C")
        runner = Group.new(hosts, dynamic: true, limit: 1, wait: 0, on_error: :continue) do |host|
          raise "boom" if host.hostname == "a"
        end

        runner.execute

        assert_equal [:failed, :completed, :completed], runner.results.map(&:status)
        assert_equal "boom", runner.result_for(hosts[0]).error.message
      end

      def test_diagnostics_explain_idle_capacity_caused_by_a_domain_limit
        hosts = hosts_with_domains("x1" => "X", "x2" => "X")
        runner = Group.new(hosts, dynamic: true, limit: 2, domain_limit: 1, wait: 0) {}

        runner.execute

        diagnostics = runner.diagnostics
        assert_equal 1, diagnostics[:peak_concurrency]
        assert_equal 1, diagnostics[:idle_capacity]
        assert_includes diagnostics[:idle_reasons].map { |reason| reason[:reason] }, :domain_limit
        assert_match(/domain X reached 1\/1/, runner.explain)
      end

      def test_an_unresolved_domain_is_not_started_with_a_reason
        hosts = [Host.new("a"), Host.new("b")]
        runner = Group.new(hosts, dynamic: true, limit: 2, domain_limit: 1, wait: 0,
                           domain: lambda { |host| raise "bad domain" if host.hostname == "a"; "B" }) {}

        runner.execute

        assert_equal :not_started, runner.result_for(hosts[0]).status
        assert_match(/domain resolution failed: bad domain/, runner.result_for(hosts[0]).reason)
        assert_equal :completed, runner.result_for(hosts[1]).status
      end

      def test_fixed_groups_remain_available
        runner = Group.new(hosts_with_domains("a" => "A"), strategy: :fixed, wait: 0) {}
        refute runner.dynamic?
      end

      private

      def hosts_with_domains(domains)
        domains.map do |name, domain|
          Host.new(name).tap do |host|
            host.properties.domain = domain
            host.properties.alias = name
          end
        end
      end
    end
  end
end
