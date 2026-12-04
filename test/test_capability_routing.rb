# -*- ruby encoding: utf-8 -*-
# Standalone tests for route-scoped RootDSE paging capability routing.
#
# These tests use a hand-rolled recording double (no flexmock dependency) so
# they run with the bundled test-unit gem. The double records, for every
# RootDSE probe and every business search, which labeled connected path and
# connection generation carried the request, plus the paging decision that
# was sent on the wire.

require "test/unit"
require "ostruct"
require_relative "../lib/net/ldap"

class TestCapabilityRouting < Test::Unit::TestCase
  PAGED_OID = Net::LDAP::LDAPControls::PAGED_RESULTS

  # A local stand-in for Net::LDAP::Connection / a directory node.
  #
  # +site+ is the label used in the canonical acceptance event stream;
  # +path+ is the stable connected-path identity (host:port) used by the
  # capability registry; +generation+ distinguishes rebuilt connection
  # objects that share the same path.
  class DirectoryDouble
    attr_reader :site, :path, :generation, :root_calls, :events, :trace
    attr_accessor :effective_identity, :capability_record

    def initialize(site:, path:, generation:, paged:, events:, trace:, root_timeouts: 0)
      @site = site
      @path = path
      @generation = generation
      @paged = paged
      @events = events
      @trace = trace
      @root_timeouts = root_timeouts
      @root_calls = 0
      @effective_identity = nil
      @capability_record = nil
    end

    def bind(*_args)
      @trace << ["bind", @path, @generation]
      OpenStruct.new(result_code: Net::LDAP::ResultCodeSuccess, success?: true)
    end

    def close
      @trace << ["close", @path, @generation]
    end

    def capability_path
      @path
    end

    def search(args)
      if args[:base] == ""
        @root_calls += 1
        @events << ["root", @site]
        @trace << ["root", @path, @generation, @root_calls]
        if @root_calls <= @root_timeouts
          raise Errno::ETIMEDOUT, "simulated RootDSE read timeout on #{@path}"
        end

        entry = Net::LDAP::Entry.new("")
        entry[:supportedcontrol] = @paged ? [PAGED_OID] : []
        yield entry if block_given?
        OpenStruct.new(result_code: Net::LDAP::ResultCodeSuccess, success?: true)
      else
        @events << ["search", @site, args[:paged_searches_supported]]
        @trace << ["search", @path, @generation, args[:paged_searches_supported]]
        OpenStruct.new(result_code: Net::LDAP::ResultCodeSuccess, success?: true)
      end
    end
  end

  def setup
    @events = []
    @trace = []
  end

  def build_ldap(directories)
    ldap = Net::LDAP.new(base: "dc=lab")
    queue = Array(directories)
    ldap.define_singleton_method(:new_connection) do
      queue.shift || raise("unexpected extra connection requested")
    end
    ldap
  end

  def record_for(ldap, path, identity = "anonymous")
    ldap.capability_registry.lookup([path, identity])
  end

  # The exact critical-ldap-03 acceptance sequence from the harness probe:
  # one object searches twice on A inside a single open session, then opens
  # a new session against paging-less B.
  def test_critical_a_twice_then_b_probes_separately_and_searches_without_paging
    a = DirectoryDouble.new(site: "A", path: "A:389", generation: 1, paged: true,
                            events: @events, trace: @trace)
    b = DirectoryDouble.new(site: "B", path: "B:389", generation: 1, paged: false,
                            events: @events, trace: @trace)
    ldap = build_ldap([a, b])

    ldap.open do |client|
      assert client.search(return_result: false)
      assert client.search(return_result: false)
    end
    ldap.open do |client|
      assert client.search(return_result: false)
    end

    assert_equal [
      ["root", "A"],
      ["search", "A", true],
      ["search", "A", true],
      ["root", "B"],
      ["search", "B", false],
    ], @events

    # A's successful RootDSE was read exactly once and its verdict adopted
    # by both A business queries on the same connected path/generation.
    a_record = record_for(ldap, "A:389")
    assert a_record.supported?
    assert_equal 1, a_record.attempts
    assert_equal 2, a_record.adoption_count
    assert_equal [PAGED_OID], a_record.controls
    assert_equal "A:389", a_record.path
    assert_equal "anonymous", a_record.identity
    assert_same a_record, a.capability_record

    # B was probed independently and its negative verdict drives a plain search.
    b_record = record_for(ldap, "B:389")
    assert b_record.unsupported?
    refute b_record.paged?
    assert_equal 1, b_record.attempts
    assert_equal 1, b_record.adoption_count
    assert_equal [], b_record.controls
    assert_same b_record, b.capability_record

    # The most recent decision is B's probe and can be explained.
    assert_same b_record, ldap.last_paged_capability
    explanation = ldap.explain_paged_capability
    assert_includes explanation, "B:389"
    assert_includes explanation, "probe #1"
    assert_includes explanation, "did not advertise"
    assert_includes ldap.explain_paged_capability(a_record), "supported by A:389"

    # The double trace proves which connected path carried probe vs queries.
    assert_equal [
      ["bind", "A:389", 1],
      ["root", "A:389", 1, 1],
      ["search", "A:389", 1, true],
      ["search", "A:389", 1, true],
      ["close", "A:389", 1],
      ["bind", "B:389", 1],
      ["root", "B:389", 1, 1],
      ["search", "B:389", 1, false],
      ["close", "B:389", 1],
    ], @trace
  end

  # The basic single-open case from the probe's verified_basic_case.
  def test_single_open_two_consecutive_searches_probe_rootdse_once
    a = DirectoryDouble.new(site: "A", path: "A:389", generation: 7, paged: true,
                            events: @events, trace: @trace)
    ldap = build_ldap([a])

    ldap.open { |client| client.search(return_result: false) }

    assert_equal [["root", "A"], ["search", "A", true]], @events
    assert_equal 1, a.root_calls
    assert_equal 1, @trace.count { |entry| entry[0] == "bind" }
    assert_equal 1, @trace.count { |entry| entry[0] == "close" }
  end

  # Implicit connections (no #open block) create a fresh connection per
  # search. Rebuilding to the same hostname/path must reuse the verified
  # probe with explainable provenance instead of re-reading RootDSE.
  def test_implicit_connections_rebuilding_same_hostname_reuse_probe
    ldap = Net::LDAP.new(base: "dc=lab")
    events = @events
    trace = @trace
    generation = 0
    ldap.define_singleton_method(:new_connection) do
      generation += 1
      DirectoryDouble.new(site: "A", path: "A:389", generation: generation,
                          paged: true, events: events, trace: trace)
    end

    assert ldap.search(return_result: false)
    assert ldap.search(return_result: false)

    assert_equal [
      ["root", "A"],
      ["search", "A", true],
      ["search", "A", true],
    ], @events

    root_traces = @trace.select { |entry| entry[0] == "root" }
    assert_equal 1, root_traces.size
    assert_equal ["root", "A:389", 1, 1], root_traces.first

    search_traces = @trace.select { |entry| entry[0] == "search" }
    assert_equal ["search", "A:389", 1, true], search_traces.first
    assert_equal ["search", "A:389", 2, true], search_traces.last
    assert_equal 2, @trace.count { |entry| entry[0] == "close" }

    record = record_for(ldap, "A:389")
    assert record.supported?
    assert_equal 1, record.attempts
    assert_equal 2, record.adoption_count
    assert_same record, ldap.last_paged_capability
    assert_includes ldap.explain_paged_capability, "probe #1"
    assert_includes ldap.explain_paged_capability, "adopted by 2 business query(ies)"
  end

  # Re-opening a session against a rebuilt connection to the same path also
  # explains both queries from the original verified probe.
  def test_reopen_same_hostname_with_new_connection_reuses_route_record
    first = DirectoryDouble.new(site: "A", path: "A:389", generation: 1, paged: true,
                                events: @events, trace: @trace)
    rebuilt = DirectoryDouble.new(site: "A", path: "A:389", generation: 2, paged: true,
                                  events: @events, trace: @trace)
    ldap = build_ldap([first, rebuilt])

    ldap.open { |client| client.search(return_result: false) }
    ldap.open { |client| client.search(return_result: false) }

    assert_equal [
      ["root", "A"],
      ["search", "A", true],
      ["search", "A", true],
    ], @events
    assert_equal 1, first.root_calls
    assert_equal 0, rebuilt.root_calls
    record = record_for(ldap, "A:389")
    assert_equal 1, record.attempts
    assert_equal 2, record.adoption_count
    assert_same rebuilt.capability_record, record
  end

  # A transient RootDSE timeout on B leaves the route in :unknown, does not
  # inherit A's verdict, and a later query re-probes; the eventual negative
  # verdict records the failed attempt in its provenance history.
  def test_b_timeout_keeps_unknown_and_later_reprobes_without_copying_a
    a = DirectoryDouble.new(site: "A", path: "A:389", generation: 1, paged: true,
                            events: @events, trace: @trace)
    b_timeout = DirectoryDouble.new(site: "B", path: "B:389", generation: 1,
                                    paged: false, root_timeouts: 1,
                                    events: @events, trace: @trace)
    b_recovered = DirectoryDouble.new(site: "B", path: "B:389", generation: 2,
                                      paged: false, root_timeouts: 0,
                                      events: @events, trace: @trace)
    ldap = build_ldap([a, b_timeout, b_recovered])

    ldap.open do |client|
      client.search(return_result: false)
      client.search(return_result: false)
    end

    # First B query: the probe times out. The failure is contained, the
    # business query still runs without paging and the route stays unknown.
    assert ldap.search(return_result: false)
    b_key = ["B:389", "anonymous"]
    unknown_record = ldap.capability_registry.lookup(b_key)
    assert unknown_record.unknown?
    assert_equal 1, unknown_record.attempts
    assert_equal "Errno::ETIMEDOUT", unknown_record.error.class.name
    assert ldap.last_paged_capability.unknown?
    assert_includes ldap.explain_paged_capability, "unknown"
    assert_includes ldap.explain_paged_capability, "re-probes"

    # Second B query runs on a rebuilt connection and probes again; this
    # time RootDSE is read and declares no paging control.
    assert ldap.search(return_result: false)
    b_record = ldap.capability_registry.lookup(b_key)
    assert b_record.unsupported?
    assert_equal 2, b_record.attempts
    assert_equal %i[unknown unsupported], b_record.history.map { |attempt| attempt[:state] }
    assert_includes b_record.history.first[:error], "Errno::ETIMEDOUT"
    assert_same b_recovered.capability_record, b_record

    # A's verified verdict was never merged into or copied onto B.
    a_record = record_for(ldap, "A:389")
    assert a_record.supported?
    refute_same a_record, b_record
    assert_equal [PAGED_OID], a_record.controls
    assert_equal [], b_record.controls

    assert_equal [
      ["root", "A"],
      ["search", "A", true],
      ["search", "A", true],
      ["root", "B"],
      ["search", "B", false],
      ["root", "B"],
      ["search", "B", false],
    ], @events

    # The timed-out probe and the recovery probe were carried by distinct
    # B connection generations on the same path.
    b_roots = @trace.select { |entry| entry[0] == "root" && entry[1] == "B:389" }
    assert_equal [["root", "B:389", 1, 1], ["root", "B:389", 2, 1]], b_roots
  end

  # Different effective bind identities get separate route records and
  # re-probe even when the connected path is identical. Credentials never
  # enter the identity key or the explanation.
  def test_capability_is_scoped_to_effective_identity
    ldap = Net::LDAP.new(base: "dc=lab")
    events = @events
    trace = @trace
    generation = 0
    ldap.define_singleton_method(:new_connection) do
      generation += 1
      DirectoryDouble.new(site: "A", path: "A:389", generation: generation,
                          paged: true, events: events, trace: trace)
    end

    ldap.search(base: "dc=lab", return_result: false,
                auth: { method: :simple, username: "cn=alice,dc=lab", password: "alice-pw" })
    ldap.authenticate("cn=bob,dc=lab", "bob-pw")
    ldap.search(base: "dc=lab", return_result: false)

    assert_equal [["root", "A"], ["search", "A", true],
                  ["root", "A"], ["search", "A", true]], @events

    alice = record_for(ldap, "A:389", "simple:cn=alice,dc=lab")
    bob = record_for(ldap, "A:389", "simple:cn=bob,dc=lab")
    assert alice&.supported?
    assert bob&.supported?
    assert_equal 1, alice.attempts
    assert_equal 1, bob.attempts
    refute_includes alice.explain, "alice-pw"
    refute_includes bob.explain, "bob-pw"
    assert_includes ldap.inspect, "*******"
  end

  # The legacy :force_no_page explicit opt-out must not trigger any
  # RootDSE request, in either open or implicit connection mode, and the
  # predicate itself short-circuits before opening a connection.
  def test_force_no_page_sends_no_extra_rootdse_request
    probing_double = Class.new(DirectoryDouble) do
      def search(args)
        raise "RootDSE must not be probed when :force_no_page is set" if args[:base] == ""
        super
      end
    end

    ldap = Net::LDAP.new(base: "dc=lab", force_no_page: true)
    connection_count = 0
    events = @events
    trace = @trace
    ldap.define_singleton_method(:new_connection) do
      connection_count += 1
      probing_double.new(site: "A", path: "A:389", generation: connection_count,
                         paged: true, events: events, trace: trace)
    end

    refute ldap.paged_searches_supported?
    assert_equal 0, connection_count

    ldap.open { |client| assert client.search(return_result: false) }
    assert ldap.search(base: "dc=lab", return_result: false)

    assert_equal 2, connection_count
    assert @events.none? { |event| event[0] == "root" }
    assert_equal [["search", "A", false], ["search", "A", false]], @events
    assert ldap.last_paged_capability.forced_off?
    assert_includes ldap.explain_paged_capability, "force_no_page"
  end

  # Internal :ignore_server_caps calls (RootDSE/subschema discovery) keep
  # the old contract and do not run the capability resolver.
  def test_ignore_server_caps_does_not_resolve_paging
    a = DirectoryDouble.new(site: "A", path: "A:389", generation: 1, paged: true,
                            events: @events, trace: @trace)
    ldap = build_ldap([a])

    ldap.search(base: "dc=lab", ignore_server_caps: true, return_result: false)

    assert_equal [["search", "A", nil]], @events
    assert_nil ldap.last_paged_capability
  end

  # The legacy boolean entry point remains route-aware inside an open block.
  def test_paged_predicate_uses_the_open_connection_route
    a = DirectoryDouble.new(site: "A", path: "A:389", generation: 1, paged: true,
                            events: @events, trace: @trace)
    b = DirectoryDouble.new(site: "B", path: "B:389", generation: 1, paged: false,
                            events: @events, trace: @trace)
    ldap = build_ldap([a, b])

    ldap.open { |client| assert client.paged_searches_supported? }
    ldap.open { |client| refute client.paged_searches_supported? }

    assert_equal [["root", "A"], ["root", "B"]], @events
    assert_equal 1, a.root_calls
    assert_equal 1, b.root_calls
  end

  # Resetting the registry forces a fresh probe on the next query while the
  # same object keeps its connection configuration.
  def test_registry_reset_forces_reprobe
    first = DirectoryDouble.new(site: "A", path: "A:389", generation: 1, paged: true,
                                events: @events, trace: @trace)
    second = DirectoryDouble.new(site: "A", path: "A:389", generation: 2, paged: true,
                                 events: @events, trace: @trace)
    ldap = build_ldap([first, second])

    ldap.open { |client| client.search(return_result: false) }
    ldap.capability_registry.reset
    ldap.open { |client| client.search(return_result: false) }

    assert_equal [
      ["root", "A"], ["search", "A", true],
      ["root", "A"], ["search", "A", true],
    ], @events
    assert_equal 1, first.root_calls
    assert_equal 1, second.root_calls
  end
end
