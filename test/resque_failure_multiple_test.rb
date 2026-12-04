require 'test_helper'
require 'resque/failure/multiple'
require 'resque/failure/redis'
require 'resque/failure/redis_multi_queue'

describe 'Resque::Failure::Multiple' do
  class BrokenBackend < Resque::Failure::Base
    class OriginalError < RuntimeError
    end

    def save
      raise OriginalError, "Raise error always"
    end
  end

  # In-memory failure backend used to exercise identity based removal without
  # touching Redis. Each subclass owns an independent list, so two backends can
  # store the same failures in different orders.
  class InMemoryBackend < Resque::Failure::Base
    class << self
      attr_accessor :records

      def reset!
        @records = []
        @fail_all = false
        @fail_remove = false
      end

      def fail_all!
        @fail_all = true
      end

      def fail_remove!
        @fail_remove = true
      end

      def count(_queue = nil)
        records.length
      end

      def all(offset = 0, _limit = 1, _queue = nil)
        raise "storage temporarily unavailable" if @fail_all
        records[offset]
      end

      def each(offset = 0, limit = count, _queue = nil)
        raise "storage temporarily unavailable" if @fail_all
        records[offset, limit].each_with_index do |item, i|
          yield offset + i, item
        end
      end

      def remove(index, _queue = nil)
        raise "storage temporarily unavailable" if @fail_remove
        records.delete_at(index)
      end
    end
    reset!

    def save
      self.class.records << {
        'payload'    => payload,
        'queue'      => queue,
        'failure_id' => failure_id
      }
    end
  end

  class FirstStore  < InMemoryBackend; reset!; end
  class SecondStore < InMemoryBackend; reset!; end

  let(:exception) { StandardError.exception('some error') }
  let(:worker)    { Resque::Worker.new(:test) }
  let(:payload)   { { 'class' => 'Object', 'args' => 3 } }

  def record(failure_id, name)
    {
      'failure_id' => failure_id,
      'payload'    => { 'class' => 'Object', 'args' => name },
      'queue'      => 'queue'
    }
  end

  def reset_stores
    FirstStore.reset!
    SecondStore.reset!
    Resque::Failure::Multiple.classes = [FirstStore, SecondStore]
  end

  before do
    reset_stores
  end

  it 'saves every backend under an assigned failure_id' do
    Resque::Failure::Multiple.classes = [Resque::Failure::Redis, Resque::Failure::RedisMultiQueue]
    multiple = Resque::Failure::Multiple.new(exception, worker, 'queue', payload)
    multiple.failure_id = 'shared-id'
    multiple.save

    backends = multiple.instance_variable_get(:@backends)
    assert_equal ['shared-id', 'shared-id'], backends.map(&:failure_id)
  end

  it 'saves every backend under its own generated failure_id' do
    Resque::Failure::Multiple.classes = [Resque::Failure::Redis, Resque::Failure::RedisMultiQueue]
    multiple = Resque::Failure::Multiple.new(exception, worker, 'queue', payload)
    multiple.save

    generated = multiple.failure_id
    backends = multiple.instance_variable_get(:@backends)
    assert_equal [generated, generated], backends.map(&:failure_id)
  end

  it 'records the same failure_id in every backend' do
    with_failure_backend(Resque::Failure::Multiple) do
      Resque::Failure::Multiple.classes = [Resque::Failure::Redis, Resque::Failure::RedisMultiQueue]
      Resque::Failure.create(:exception => exception, :worker => worker,
                             :queue => 'queue', :payload => payload)

      from_redis = Resque::Failure::Redis.all(0)
      from_multi_queue = Resque::Failure::RedisMultiQueue.all(0, 1, Resque::Failure.failure_queue_name('queue'))

      refute_nil from_redis['failure_id']
      assert_equal from_redis['failure_id'], from_multi_queue['failure_id']
    end
  end

  it 'does not require its backends to accept a failure_id' do
    backend_class = Class.new do
      def initialize(exception, worker, queue, payload); end
      def save; end
    end

    Resque::Failure::Multiple.classes = [backend_class]
    multiple = Resque::Failure::Multiple.new(exception, worker, 'queue', payload)
    multiple.failure_id = 'shared-id'
    multiple.save # should not raise

    assert_equal 'shared-id', multiple.failure_id
  end

  it 'requeue_all and does not raise an exception' do
    with_failure_backend(Resque::Failure::Multiple) do
      Resque::Failure::Multiple.classes = [Resque::Failure::Redis]

      Resque::Failure.create({:exception => exception, :worker => worker, :queue => 'queue', :payload => payload})
      Resque::Failure::Multiple.requeue_all # should not raise an error
    end
  end

  it 'call #save to all backends even if some backends fail' do
    with_failure_backend(Resque::Failure::Multiple) do
      Resque::Failure::Multiple.classes = [BrokenBackend, Resque::Failure::Redis]
      Resque::Failure::Redis.any_instance.expects(:save)

      assert_raises(Resque::Failure::Multiple::BackendError) {
        Resque::Failure.create({:exception => exception, :worker => worker, :queue => 'queue', :payload => payload})
      }
    end
  end

  it 'raises BackendError with original error when some backends fail' do
    with_failure_backend(Resque::Failure::Multiple) do
      Resque::Failure::Multiple.classes = [BrokenBackend, Resque::Failure::Redis]

      begin
        Resque::Failure.create({:exception => exception, :worker => worker, :queue => 'queue', :payload => payload})
      rescue Resque::Failure::Multiple::BackendError => err
        assert_equal err.original_errors.keys.size, 1
        assert_instance_of BrokenBackend::OriginalError, err.original_errors[BrokenBackend]
      else
        raise "Expect to raise BackendError but not raised"
      end
    end
  end

  it 'requeue_queue delegates to the first class and returns a mapped queue name' do
    with_failure_backend(Resque::Failure::Multiple) do
      mock_class = Minitest::Mock.new
      mock_class.expect(:requeue_queue, 'mapped_queue', ['queue'])
      Resque::Failure::Multiple.classes = [mock_class]
      assert_equal 'mapped_queue', Resque::Failure::Multiple.requeue_queue('queue')
    end
  end

  it 'remove passes the queue on to its backend' do
    with_failure_backend(Resque::Failure::Multiple) do
      mock = Object.new
      def mock.remove(_id, queue)
        @queue = queue
      end

      Resque::Failure::Multiple.classes = [mock]
      Resque::Failure::Multiple.remove(1, :test_queue)
      assert_equal :test_queue, mock.instance_variable_get('@queue')
    end
  end

  it 'keeps the legacy index-only behaviour for the old entry point' do
    reset_stores
    FirstStore.records  = [record('x', 'X'), record('y', 'Y')]
    SecondStore.records = [record('y', 'Y'), record('x', 'X')]

    Resque::Failure::Multiple.remove(0)

    # Without a failure_id the same position is still handed to every backend,
    # exactly as before the feature existed.
    assert_equal [record('y', 'Y')], FirstStore.records
    assert_equal [record('x', 'X')], SecondStore.records
  end

  it 'removes the same event from every backend without sharing an index' do
    reset_stores
    FirstStore.records  = [record('x', 'X'), record('y', 'Y')]
    SecondStore.records = [record('y', 'Y'), record('x', 'X')]

    report = Resque::Failure::Multiple.remove(0, nil, :failure_id => 'x')

    assert_equal [record('y', 'Y')], FirstStore.records
    assert_equal [record('y', 'Y')], SecondStore.records
    assert_equal :removed, report[FirstStore][:status]
    assert_equal :removed, report[SecondStore][:status]
    assert_equal 1, report[SecondStore][:index]
    assert_equal 'x', report[FirstStore][:failure_id]
  end

  it 'does not remove the record that shifted into the selected position' do
    reset_stores
    # The operator selected position 0 in the first store. By the time the
    # second store is checked another record has pushed X to position 1.
    FirstStore.records  = [record('x', 'X'), record('y', 'Y')]
    SecondStore.records = [record('z', 'Z'), record('y', 'Y'), record('x', 'X')]

    report = Resque::Failure::Multiple.remove(0, nil, :failure_id => 'x')

    assert_equal :removed, report[SecondStore][:status]
    assert_equal 2, report[SecondStore][:index]
    assert_equal [record('z', 'Z'), record('y', 'Y')], SecondStore.records
    assert_equal [record('y', 'Y')], FirstStore.records
  end

  it 'reports a backend that never stored the record as missing' do
    reset_stores
    FirstStore.records  = [record('x', 'X')]
    SecondStore.records = [record('y', 'Y')]

    report = Resque::Failure::Multiple.remove_by_failure_id('x', :index_hint => 0)

    assert_equal :removed, report[FirstStore][:status]
    assert_equal :missing, report[SecondStore][:status]
    assert_empty FirstStore.records
    assert_equal [record('y', 'Y')], SecondStore.records
  end

  it 'treats an already removed record as missing and leaves the rest intact' do
    reset_stores
    FirstStore.records  = [record('x', 'X')]
    SecondStore.records = []

    report = Resque::Failure::Multiple.remove_by_failure_id('x')

    assert_equal :removed, report[FirstStore][:status]
    assert_equal :missing, report[SecondStore][:status]
  end

  it 'reports an unreadable backend as unverifiable and retries independently' do
    reset_stores
    FirstStore.records  = [record('x', 'X')]
    SecondStore.records = [record('x', 'X')]
    SecondStore.fail_all!

    report = Resque::Failure::Multiple.remove_by_failure_id('x', :index_hint => 0)

    assert_equal :removed, report[FirstStore][:status]
    assert_equal :unverifiable, report[SecondStore][:status]
    refute_nil report[SecondStore][:error]
    assert_includes report[SecondStore][:reason], 'storage temporarily unavailable'
    # The unverifiable backend is untouched, so a later standalone retry works.
    SecondStore.reset!
    SecondStore.records = [record('x', 'X')]
    retry_report = Resque::Failure::Multiple.remove_by_failure_id('x')
    assert_equal :removed, retry_report[SecondStore][:status]
  end

  it 'reports a backend whose remove raises as unverifiable without guessing' do
    reset_stores
    FirstStore.records  = [record('x', 'X')]
    SecondStore.records = [record('x', 'X')]
    SecondStore.fail_remove!

    report = Resque::Failure::Multiple.remove_by_failure_id('x')

    assert_equal :removed, report[FirstStore][:status]
    assert_equal :unverifiable, report[SecondStore][:status]
    assert_equal [record('x', 'X')], SecondStore.records
  end

  it 'refuses to remove when two records share the same failure_id' do
    reset_stores
    FirstStore.records = [
      record('dup', 'A'),
      record('dup', 'B')
    ]
    SecondStore.records = [record('x', 'X')]

    report = Resque::Failure::Multiple.remove_by_failure_id('dup')

    assert_equal :ambiguous, report[FirstStore][:status]
    assert_equal [0, 1], report[FirstStore][:index]
    assert_equal 2, FirstStore.records.length
    assert_includes report[FirstStore][:reason], 'two different records'
  end

  it 'does not treat the first-store index as a common index for later backends' do
    reset_stores
    FirstStore.records  = [record('x', 'X'), record('y', 'Y')]
    SecondStore.records = [record('y', 'Y'), record('x', 'X')]

    report = Resque::Failure::Multiple.remove_by_failure_id('y', :index_hint => 1)

    assert_equal :removed, report[FirstStore][:status]
    assert_equal 1, report[FirstStore][:index]
    # The second store finds Y by identity at position 0, not at hint 1.
    assert_equal :removed, report[SecondStore][:status]
    assert_equal 0, report[SecondStore][:index]
    assert_equal [record('x', 'X')], SecondStore.records
  end

  it 'scans the first backend when the hinted position holds another record' do
    reset_stores
    FirstStore.records  = [record('z', 'Z'), record('x', 'X')]
    SecondStore.records = [record('x', 'X')]

    report = Resque::Failure::Multiple.remove(0, nil, :failure_id => 'x')

    assert_equal :removed, report[FirstStore][:status]
    assert_equal 1, report[FirstStore][:index]
    assert_equal [record('z', 'Z')], FirstStore.records
  end

  it 'rejects a blank failure_id instead of falling back to index removal' do
    reset_stores

    assert_raises(ArgumentError) do
      Resque::Failure::Multiple.remove_by_failure_id('')
    end
    assert_raises(ArgumentError) do
      Resque::Failure::Multiple.remove(0, nil, :failure_id => '  ')
    end
  end

  it 'exposes identity based removal through the Resque::Failure facade' do
    reset_stores
    FirstStore.records  = [record('x', 'X')]
    SecondStore.records = [record('y', 'Y'), record('x', 'X')]

    with_failure_backend(Resque::Failure::Multiple) do
      report = Resque::Failure.remove(0, nil, :failure_id => 'x')

      assert_equal :removed, report[FirstStore][:status]
      assert_equal :removed, report[SecondStore][:status]
      assert_equal [record('y', 'Y')], SecondStore.records
    end
  end

  it 'keeps index based facade removal for backends without identity support' do
    plain = Object.new
    def plain.remove(id, queue)
      @calls ||= []
      @calls << [id, queue]
    end
    def plain.calls
      @calls
    end

    with_failure_backend(Resque::Failure::Multiple) do
      Resque::Failure::Multiple.classes = [plain]
      Resque::Failure.remove(3, :failed)
      assert_equal [[3, :failed]], plain.calls
    end
  end
end
