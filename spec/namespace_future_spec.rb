# encoding: utf-8

# These specs exercise Redis::Namespace's handling of the Redis::Future
# placeholders returned while commands are queued inside a pipeline. They use a
# tiny in-memory connection that hands back real Redis::Future objects, so they
# never need a running Redis server.
require 'redis'
require 'redis/namespace'

# A minimal connection that records queued commands as Redis::Future objects
# and resolves them from an in-memory store when the pipeline flushes.
class InMemoryFutureConnection
  attr_reader :queued

  def initialize(store)
    @store = store
    @queued = []
  end

  def get(key)
    queue { @store[key] }
  end

  def keys(pattern = '*')
    queue { @store.keys.grep(glob_to_regexp(pattern)) }
  end

  def scan(cursor, options)
    queue { ['0', @store.keys.grep(glob_to_regexp(options[:match]))] }
  end

  def flush!
    @queued.each { |future, resolve| future._set(resolve.call) }
  end

  private

  def queue(&resolve)
    future = Redis::Future.new([:queued], nil, true)
    @queued << [future, resolve]
    future
  end

  def glob_to_regexp(pattern)
    source = Regexp.escape(pattern).gsub('\*', '.*').gsub('\?', '.')
    /\A#{source}\z/
  end
end

class InMemoryRedis
  def initialize(store)
    @store = store
  end

  def pipelined(*)
    connection = InMemoryFutureConnection.new(@store)
    returned = yield(connection)
    connection.flush!
    returned
  end

  # Synchronous calls resolve a single queued command immediately.
  def method_missing(name, *args, &block)
    connection = InMemoryFutureConnection.new(@store)
    future = connection.send(name, *args, &block)
    connection.flush!
    future.value
  end

  def respond_to_missing?(*)
    true
  end
end

describe Redis::Namespace do
  let(:store) do
    {
      'active:alpha'  => 'alpha-value',
      # A plain business value that merely shares characters with a key name.
      'active:ns:foo' => 'active:ns:foo',
      'archive:zeta'  => 'zeta-value',
    }
  end
  let(:connection) { InMemoryRedis.new(store) }
  let(:namespaced) { Redis::Namespace.new(:active, redis: connection, warning: false) }

  describe 'pipelined futures' do
    def queue_pipeline
      scan_future = keys_future = get_future = plain_future = nil

      batch = namespaced.pipelined do |r|
        # The scan field is queued first, while the namespace is still :active.
        scan_future = r.scan(0, match: '*')
        keys_future = r.keys('*')
        # GET documents a value, not a key, so it must be delivered untouched.
        get_future = r.get('alpha')
        plain_future = r.get('ns:foo')

        # The caller repoints the same namespace object before results land.
        namespaced.namespace = :archive

        [scan_future, keys_future, get_future, plain_future]
      end

      [batch, scan_future, keys_future, get_future, plain_future]
    end

    it 'keeps behaving like a Redis::Future for existing callers' do
      _, scan_future, *_ = queue_pipeline
      expect(scan_future).to be_a(Redis::Future)
      expect(scan_future.class).to eq(Redis::Future)
    end

    it 'decodes the queued scan with the namespace active at queue time' do
      _, scan_future, *_ = queue_pipeline
      _cursor, keys = scan_future.value
      expect(keys.sort).to eq(%w[alpha ns:foo])
    end

    it 'decodes key lists using the queue-time naming convention' do
      _, _, keys_future, *_ = queue_pipeline
      expect(keys_future.value.sort).to eq(%w[alpha ns:foo])
    end

    it 'returns documented non-key business values untouched' do
      _, _, _, get_future, plain_future = queue_pipeline
      expect(get_future.value).to eq('alpha-value')
      # A value composed of the same characters as a key is still plain text.
      expect(plain_future.value).to eq('active:ns:foo')
    end

    it 'reads the same item identically from the future and the batch array' do
      batch, scan_future, keys_future, get_future, _ = queue_pipeline
      _cursor, batch_keys = batch[0].value
      expect(batch_keys.sort).to eq(scan_future.value.last.sort)
      expect(batch[1].value.sort).to eq(keys_future.value.sort)
      expect(batch[2].value).to eq(get_future.value)
    end

    it 'does not let the final namespace govern earlier queued commands' do
      batch, *_ = queue_pipeline
      # Both queued before the switch, so both decode against :active.
      expect(batch[0].value.last.sort).to eq(%w[alpha ns:foo])
      expect(batch[1].value.sort).to eq(%w[alpha ns:foo])

      # A command queued after the switch uses the new :archive convention.
      archived = namespaced.pipelined { |r| [r.keys('*')] }
      expect(archived[0].value).to eq(%w[zeta])
    end

    it 'raises FutureNotReady before the pipeline executes' do
      pending = Redis::Future.new([:get, 'x'], nil, true)
      wrapped = namespaced.send(:namespaced_future, pending, :all)
      expect { wrapped.value }.to raise_error(Redis::FutureNotReady)
    end

    it 'preserves errors raised by the underlying future' do
      failing = Redis::Future.new([:boom], nil, true)
      wrapped = namespaced.send(:namespaced_future, failing, :all)
      error = RuntimeError.new('kaboom')
      expect { failing._set(error) }.to raise_error(RuntimeError, 'kaboom')
      expect { wrapped.value }.to raise_error(RuntimeError, 'kaboom')
    end

    it 'passes stored error objects through without decoding them' do
      # With exception: false a failure resolves to the error instead of raising.
      failing = Redis::Future.new([:boom], nil, false)
      wrapped = namespaced.send(:namespaced_future, failing, :all)
      error = RuntimeError.new('soft failure')
      failing._set(error)
      expect(wrapped.value).to equal(error)
    end
  end

  describe 'synchronous decoding' do
    it 'still strips the current namespace from key results' do
      namespaced.namespace = :archive
      expect(namespaced.keys('*')).to eq(%w[zeta])
    end
  end
end
