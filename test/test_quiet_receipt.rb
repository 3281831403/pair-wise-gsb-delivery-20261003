# frozen_string_literal: true

require_relative 'helper'

describe Dalli::QuietReceipt do
  let(:receipt) { Dalli::QuietReceipt.new }

  it 'starts empty and settled' do
    assert_empty receipt.confirmed
    assert_empty receipt.failed
    assert_empty receipt.inconclusive
    assert_empty receipt.pending
    assert_predicate receipt, :settled?
    assert_nil receipt.status('a')
    assert_nil receipt['a']
  end

  it 'tracks registered keys as pending until they settle' do
    receipt.register('a')
    receipt.register('b')

    assert_equal %w[a b], receipt.pending
    assert_equal %w[a b], receipt.keys
    refute_predicate receipt, :settled?
    assert_equal :pending, receipt.status('a')
  end

  it 'confirms an entry' do
    entry = receipt.register('a')
    entry.confirm!

    assert_equal %w[a], receipt.confirmed
    assert_equal :confirmed, receipt['a']
    assert_predicate receipt, :settled?
  end

  it 'fails an entry with the server status' do
    entry = receipt.register('a')
    entry.fail!('NS')

    assert_equal %w[a], receipt.failed.keys
    assert_equal 'NS', receipt.failed['a'].code
    assert_includes receipt.failed['a'].to_s, 'NS'
    assert_equal :failed, receipt['a']
  end

  it 'marks an entry inconclusive' do
    entry = receipt.register('a')
    entry.inconclusive!

    assert_equal %w[a], receipt.inconclusive
    assert_equal :inconclusive, receipt['a']
  end

  it 'settles each entry exactly once' do
    entry = receipt.register('a')
    entry.fail!('EX')
    entry.confirm!
    entry.inconclusive!

    assert_equal :failed, receipt['a']

    other = receipt.register('b')
    other.confirm!
    other.fail!('NS')

    assert_equal :confirmed, receipt['b']
  end

  it 'replaces the entry when a key is registered again' do
    first = receipt.register('a')
    receipt.register('a')
    first.inconclusive!

    # The orphaned entry's fate doesn't leak into the receipt
    assert_equal :pending, receipt['a']
  end

  it 'compares failures by their status code' do
    assert_equal Dalli::QuietReceipt::Failure.new('NS'), Dalli::QuietReceipt::Failure.new('NS')
    refute_equal Dalli::QuietReceipt::Failure.new('NS'), Dalli::QuietReceipt::Failure.new('NF')
  end

  it 'is settled by transitions made from another thread' do
    entries = Array.new(10) { |i| receipt.register("k#{i}") }

    threads = entries.map { |entry| Thread.new { entry.confirm! } }
    threads.each(&:join)

    assert_predicate receipt, :settled?
    assert_equal entries.size, receipt.confirmed.size
  end
end
