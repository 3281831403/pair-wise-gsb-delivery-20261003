# frozen_string_literal: true

require 'minitest/autorun'
require 'dalli'

describe Dalli::RecacheResult do
  it 'carries the computed value and the new CAS when stored' do
    result = Dalli::RecacheResult.new(value: 'v', cas: 9, stored: true, stored_cas: 10, routing_generation: 3)

    assert_equal 'v', result.value
    assert_equal 9, result.cas
    assert_equal 10, result.stored_cas
    assert_equal 3, result.routing_generation
    assert_predicate result, :stored?
    refute_predicate result, :route_changed?
    refute_predicate result, :superseded?
  end

  it 'reports a route change without a write or new CAS' do
    result = Dalli::RecacheResult.new(value: 'v', cas: 9, stored: false,
                                      routing_generation: 3, route_changed: true)

    refute_predicate result, :stored?
    assert_predicate result, :route_changed?
    refute_predicate result, :superseded?
    assert_nil result.stored_cas
  end

  it 'reports being superseded on the same route when the CAS moved' do
    result = Dalli::RecacheResult.new(value: 'v', cas: 9, stored: false,
                                      routing_generation: 3, superseded: true)

    refute_predicate result, :stored?
    assert_predicate result, :superseded?
    refute_predicate result, :route_changed?
    assert_nil result.stored_cas
  end

  it 'is immutable' do
    result = Dalli::RecacheResult.new(value: 'v', cas: 9, stored: true, stored_cas: 10)

    assert_predicate result, :frozen?
  end

  it 'rejects a stored result without a new CAS' do
    error = assert_raises(ArgumentError) do
      Dalli::RecacheResult.new(value: 'v', cas: 9, stored: true)
    end

    assert_match(/new CAS/, error.message)
  end

  it 'rejects being marked both route-changed and superseded' do
    error = assert_raises(ArgumentError) do
      Dalli::RecacheResult.new(value: 'v', cas: 9, stored: false,
                               route_changed: true, superseded: true)
    end

    assert_match(/route-changed and superseded/, error.message)
  end
end
