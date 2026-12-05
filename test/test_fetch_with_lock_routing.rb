# frozen_string_literal: true

require 'minitest/autorun'
require 'dalli'

# Unit tests for the fetch_with_lock write-back guard. They drive the client
# through recording doubles instead of memcached, so the value handed to the
# block and the exact write that landed can each be recomputed from the
# recorded call log, including a route that moves while the block is running.
describe 'fetch_with_lock routing guard' do
  # A stand-in for a Dalli server. It answers the first meta_get from a fixed
  # result and records every request, so a test can assert the precise CAS a
  # write carried and that a server was never written to.
  class RecordingServer
    attr_reader :calls

    def initialize(name, meta_result, set_result)
      @name = name
      @meta_result = meta_result
      @set_result = set_result
      @calls = []
    end

    def hostname = @name
    def port = 11_211
    def socket_type = :tcp

    def request(op, *args)
      @calls << [op, *args]
      return @meta_result if op == :meta_get

      @set_result
    end

    def writes
      @calls.select { |call| call[0] == :set }
    end
  end

  # A stand-in for the ring whose routing generation and target server can be
  # swapped mid-block, modelling a router moving the key to another server.
  class MutableRing
    attr_accessor :routing_generation

    def initialize(server, generation)
      @server = server
      @routing_generation = generation
    end

    def server_for_key(_key)
      @server
    end

    def move_to(server, generation)
      @server = server
      @routing_generation = generation
    end
  end

  def client_with_ring(ring)
    client = Dalli::Client.new('127.0.0.1:1')
    client.define_singleton_method(:ring) { ring }
    client
  end

  def meta_result(cas:, won:)
    { value: 'stub-value', cas: cas, won_recache: won, stale: false, miss: false }
  end

  it 'stores on the same route while the locked CAS is unchanged' do
    server = RecordingServer.new('A', meta_result(cas: 9, won: true), 10)
    ring = MutableRing.new(server, 1)
    client = client_with_ring(ring)
    block_arguments = []

    result = client.fetch_with_lock_result('key', ttl: 100) do |*args|
      block_arguments << args
      'computed'
    end

    assert_kind_of Dalli::RecacheResult, result
    assert_equal 'computed', result.value
    assert_predicate result, :stored?
    assert_equal 10, result.stored_cas
    refute_predicate result, :route_changed?
    refute_predicate result, :superseded?
    # fetch_with_lock's block contract takes no arguments, so it receives none.
    assert_equal [[]], block_arguments
    # Exactly one write, a compare-and-swap on the locked CAS 9.
    assert_equal [[:set, 'key', 'computed', 100, 9, nil]], server.writes
  end

  it 'keeps the scalar fetch_with_lock return value while reporting via the result form' do
    server = RecordingServer.new('A', meta_result(cas: 9, won: true), 10)
    ring = MutableRing.new(server, 1)
    client = client_with_ring(ring)

    returned = client.fetch_with_lock('key', ttl: 100) { 'computed' }

    assert_equal 'computed', returned
    assert_equal [[:set, 'key', 'computed', 100, 9, nil]], server.writes
  end

  it 'does not write after the route moves to B, even though B also shows CAS 9' do
    server_a = RecordingServer.new('A', meta_result(cas: 9, won: true), 10)
    # B independently holds a different value at the same CAS number.
    server_b = RecordingServer.new('B', meta_result(cas: 9, won: false), 20)
    ring = MutableRing.new(server_a, 1)
    client = client_with_ring(ring)

    result = client.fetch_with_lock_result('key', ttl: 100) do
      ring.move_to(server_b, 2)
      'computed-on-a'
    end

    assert_equal 'computed-on-a', result.value
    refute_predicate result, :stored?
    assert_predicate result, :route_changed?
    refute_predicate result, :superseded?
    assert_nil result.stored_cas
    # A only served the lock grant; B was never contacted, so its value stands.
    assert_empty server_a.writes
    assert_empty server_b.calls
    assert_equal 1, result.routing_generation
  end

  it 'never re-acquires the recache lock on the new route when it only reads the generation' do
    server_a = RecordingServer.new('A', meta_result(cas: 9, won: true), 10)
    server_b = RecordingServer.new('B', meta_result(cas: 9, won: true), 20)
    ring = MutableRing.new(server_a, 1)
    client = client_with_ring(ring)

    client.fetch_with_lock_result('key') do
      ring.move_to(server_b, 2)
      'computed-on-a'
    end

    # The post-block check reads ring.routing_generation only: no second
    # meta_get (which would re-vivify) and no write land on B.
    assert_empty server_b.calls
  end

  it 'prefers the generation guard over a CAS that would match on the new server' do
    server_a = RecordingServer.new('A', meta_result(cas: 9, won: true), 10)
    # B would answer a compare-and-swap at CAS 9 successfully, proving the
    # decision is driven by the generation, not the CAS number alone.
    server_b = RecordingServer.new('B', meta_result(cas: 9, won: false), 20)
    ring = MutableRing.new(server_a, 1)
    client = client_with_ring(ring)

    result = client.fetch_with_lock_result('key', ttl: 100) do
      ring.move_to(server_b, 2)
      'computed-on-a'
    end

    assert_predicate result, :route_changed?
    refute_predicate result, :stored?
    assert_equal 9, result.cas
    # B is never reached, so its accepting CAS is never consulted.
    assert_empty server_b.calls
  end

  it 'does not overwrite a later refresh that finished on the same route' do
    # The CAS compare-and-swap comes back false: a later writer already
    # replaced the slot this client had locked at CAS 9.
    server = RecordingServer.new('A', meta_result(cas: 9, won: true), false)
    ring = MutableRing.new(server, 1)
    client = client_with_ring(ring)

    result = client.fetch_with_lock_result('key', ttl: 100) { 'late-value' }

    refute_predicate result, :stored?
    assert_predicate result, :superseded?
    refute_predicate result, :route_changed?
    assert_nil result.stored_cas
    # The single write still targeted the locked CAS, so memcached declined it.
    assert_equal [[:set, 'key', 'late-value', 100, 9, nil]], server.writes
  end

  it 'returns the cached value and skips the block when the recache race was lost' do
    server = RecordingServer.new('A', meta_result(cas: 5, won: false), 10)
    ring = MutableRing.new(server, 1)
    client = client_with_ring(ring)
    block_ran = false

    returned = client.fetch_with_lock_result('key', ttl: 100) do
      block_ran = true
      'should-not-run'
    end

    assert_equal 'stub-value', returned
    refute block_ran
    assert_empty server.writes
  end

  it 'returns the computed value to the caller even when the write is skipped' do
    server_a = RecordingServer.new('A', meta_result(cas: 9, won: true), 10)
    server_b = RecordingServer.new('B', meta_result(cas: 9, won: false), 20)
    ring = MutableRing.new(server_a, 1)
    client = client_with_ring(ring)

    result = client.fetch_with_lock_result('key', ttl: 100) do
      ring.move_to(server_b, 2)
      'computed-on-a'
    end

    assert_equal 'computed-on-a', result.value
    assert_predicate result, :route_changed?
    refute_predicate result, :stored?
    assert_empty server_a.writes
    assert_empty server_b.calls
  end
end
