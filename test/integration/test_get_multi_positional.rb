# frozen_string_literal: true

require_relative '../helper'

describe 'get_multi_positional' do
  MemcachedManager.supported_protocols.each do |p|
    describe "using the #{p} protocol" do
      # Marks an item stale at the wire level, as in
      # test_get_multi_with_metadata.rb
      def tombstone(port, key, ttl: 30)
        sock = TCPSocket.new('127.0.0.1', port)
        sock.write("md #{key} I T#{ttl}\r\n")
        response = sock.gets("\r\n").to_s.chomp
        sock.close
        raise "unexpected md response: #{response.inspect}" unless response == 'HD'
      end

      it 'returns one receipt per entry, in request order' do
        memcached_persistent(p) do |dc|
          dc.flush
          dc.set('a', 'val_a')
          dc.set('b', 'val_b')

          results = dc.get_multi_positional('b', 'absent', 'a')

          assert_equal 3, results.size
          assert_equal %w[b absent a], results.map(&:key)
          assert_equal %i[hit miss hit], results.map(&:status)
          assert_equal 'val_b', results[0].value
          assert_equal 'val_a', results[2].value
        end
      end

      it 'distinguishes a stored nil from a miss' do
        memcached_persistent(p) do |dc|
          dc.flush
          dc.set('nil_key', nil)

          results = dc.get_multi_positional('nil_key', 'absent')

          assert results[0].hit?
          assert_nil results[0].value, 'a stored nil is a hit, not a miss'
          assert results[1].miss?
          assert_nil results[1].value
        end
      end

      it 'gives duplicate entries their own receipts over one physical read' do
        memcached_persistent(p) do |dc|
          dc.flush
          dc.set('a', 'val_a')

          results = dc.get_multi_positional('a', 'absent', 'a')

          assert_equal %i[hit miss hit], results.map(&:status)
          assert_equal 'val_a', results[0].value
          assert_equal 'val_a', results[2].value
          assert_equal results[0].cas, results[2].cas
        end
      end

      it 'keeps two slots for one key submitted with different routing tokens' do
        memcached_persistent(p) do |dc|
          dc.flush
          dc.set('a', 'val_a')

          results = dc.get_multi_positional('a', ['a', { p_token: 'pod1' }])

          assert_equal 2, results.size
          assert results.all?(&:hit?)
          assert_nil results[0].req_options
          assert_equal({ p_token: 'pod1' }, results[1].req_options)
        end
      end

      it 'applies batch req_options to bare keys' do
        memcached_persistent(p) do |dc|
          dc.flush
          dc.set('a', 'val_a')

          results = dc.get_multi_positional('a', 'absent', req_options: { l_token: 'zone2' })

          assert_equal %i[hit miss], results.map(&:status)
        end
      end

      it 'reports a tombstoned item as a stale hit, not a miss' do
        memcached_persistent(p) do |_dc, port|
          dc = single_server_client(port)
          dc.flush
          dc.set('tomb', 'original')
          dc.set('fresh', 'untouched')
          tombstone(port, 'tomb')

          results = dc.get_multi_positional('tomb', 'fresh', 'absent')

          assert results[0].hit?
          assert results[0].stale?, 'a tombstoned item is a stale hit'
          refute results[0].miss?
          refute results[1].stale?
          assert results[2].miss?
          refute results[2].stale?
        end
      end

      it 'returns an empty array for no entries' do
        memcached_persistent(p) do |dc|
          assert_equal [], dc.get_multi_positional
        end
      end

      it 'validates its entries' do
        memcached_persistent(p) do |dc|
          assert_raises(ArgumentError) { dc.get_multi_positional(nil) }
          assert_raises(ArgumentError) { dc.get_multi_positional(['a', 'not-a-hash']) }
          assert_raises(ArgumentError) { dc.get_multi_positional(['a', { p_token: "bad token" }]) }
          assert_raises(ArgumentError) { dc.get_multi_positional('a', req_options: { p_token: 12 }) }
        end
      end

      it 'keeps the caller key, not the namespaced one' do
        memcached_persistent(p) do |_dc, port|
          dc = single_server_client(port, namespace: 'ns')
          dc.flush
          dc.set('a', 'val_a')

          results = dc.get_multi_positional('a', 'absent')

          assert_equal %w[a absent], results.map(&:key)
          assert_equal %i[hit miss], results.map(&:status)
        end
      end

      it 'returns values unmarshalled in raw mode' do
        memcached_persistent(p) do |_dc, port|
          dc = single_server_client(port, raw: true)
          dc.flush
          dc.set('rk', 'raw_value')

          results = dc.get_multi_positional('rk', 'absent')

          assert results[0].hit?
          assert_equal 'raw_value', results[0].value
          assert_operator results[0].cas, :positive?
        end
      end

      it 'handles keys requiring base64 encoding' do
        memcached_persistent(p) do |dc|
          dc.flush
          dc.set('contains space', 'space_val')
          dc.set('ƒ©åÍÎ', 'unicode_val')

          results = dc.get_multi_positional('contains space', 'ƒ©åÍÎ', 'missing')

          assert_equal %i[hit hit miss], results.map(&:status)
          assert_equal 'space_val', results[0].value
          assert_equal 'unicode_val', results[1].value
        end
      end

      it 'round-trips non-string values' do
        memcached_persistent(p) do |dc|
          dc.flush
          dc.set('num', 123)
          dc.set('arr', %w[a b c])

          results = dc.get_multi_positional('num', 'arr')

          assert_equal 123, results[0].value
          assert_equal %w[a b c], results[1].value
        end
      end

      # Like get, raises Dalli::UnmarshalError for a value that can't be
      # deserialized, once the rest of the replies are read, so the
      # connection stays in step
      it 'raises when a value cannot be deserialized' do
        memcached_persistent(p) do |_dc, port|
          dc = single_server_client(port)
          dc.flush
          dc.set('good', 'val')
          store_undeserializable(port, 'bad')

          assert_raises(Dalli::UnmarshalError) { dc.get_multi_positional('bad', 'good') }
          assert_equal 'val', dc.get('good')
        end
      end
    end
  end

  # A server that stops during the call leaves its entries :unknown rather
  # than failing the batch or reporting them as misses -- the difference
  # from the rest of the get_multi family, which raises Dalli::NetworkError
  # there. Entries another server confirmed keep their results.
  describe 'when a server stops while connected' do
    def keys = @keys ||= Array.new(40) { |i| "positional-lost-server-key-#{i}" }

    def with_servers(count, **options)
      ports = [30_933, 30_934].first(count)
      ports.each { |port| MemcachedManager.start(port, '') }
      client_options = { socket_timeout: 0.2, socket_failure_delay: 0.01 }.merge(options)
      client = Dalli::Client.new(ports.map { |port| "localhost:#{port}" }, client_options)
      client.flush
      keys.each { |key| client.set(key, "value-#{key}") }
      yield client
    ensure
      client&.close
      ports&.each { |port| MemcachedManager.stop(port) }
    end

    # Stops the server holding the later group of keys, leaving the client's
    # connection to it open. Returns the keys that were on it.
    def stop_later_server(client)
      groups = client.send(:ring).keys_grouped_by_server(keys)

      assert_equal 2, groups.size

      lost = groups.keys.last

      assert_predicate lost, :connected?
      MemcachedManager.stop(lost.port)
      groups[lost]
    end

    it 'leaves the lost server\'s entries unknown without failover' do
      with_servers(2, failover: false) do |client|
        lost_keys = stop_later_server(client)

        results = client.get_multi_positional(keys)

        kept, lost = results.partition { |result| !lost_keys.include?(result.key) }
        assert kept.all?(&:hit?), 'entries the surviving server answered stay hits'
        assert lost.all?(&:unknown?), 'the stopped server\'s entries are unknown, not misses'
        assert_equal keys, results.map(&:key), 'every position keeps its receipt'
      end
    end

    it 'confirms the moved keys on another server with failover' do
      with_servers(2, failover: true) do |client|
        lost_keys = stop_later_server(client)

        results = client.get_multi_positional(keys)

        assert results.none?(&:unknown?)
        results.each do |result|
          if lost_keys.include?(result.key)
            assert result.miss?, "#{result.key} was never written to the surviving server"
          else
            assert result.hit?
            assert_equal "value-#{result.key}", result.value
          end
        end
      end
    end

    it 'leaves every entry unknown when its only server stops' do
      with_servers(1) do |client|
        MemcachedManager.stop(30_933)

        results = client.get_multi_positional(keys.first(3))

        assert results.all?(&:unknown?)
      end
    end
  end
end
