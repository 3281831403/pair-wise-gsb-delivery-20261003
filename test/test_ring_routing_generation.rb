# frozen_string_literal: true

require 'minitest/autorun'
require 'dalli'

describe 'Dalli::Ring routing generation' do
  # Building a ring does not open sockets; the servers connect lazily, so the
  # generation can be exercised without a running memcached.
  it 'assigns each new ring layout a distinct, increasing generation' do
    first = Dalli::Ring.new(['localhost:12345'], {})
    second = Dalli::Ring.new(['localhost:12345', 'localhost:12346'], {})
    third = Dalli::Ring.new(['localhost:12345'], {})

    assert_operator first.routing_generation, :<, second.routing_generation
    assert_operator second.routing_generation, :<, third.routing_generation
  end

  it 'keeps a generation stable for the lifetime of a ring' do
    ring = Dalli::Ring.new(['localhost:12345'], {})
    generation = ring.routing_generation

    assert_equal generation, ring.routing_generation
  end

  it 'hands out generations through the class counter' do
    before = Dalli::Ring.next_routing_generation
    after = Dalli::Ring.next_routing_generation

    assert_operator before, :<, after
  end
end
