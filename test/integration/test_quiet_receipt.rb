# frozen_string_literal: true

require_relative '../helper'

describe 'Quiet receipts' do
  MemcachedManager.supported_protocols.each do |p|
    describe "using the #{p} protocol" do
      it 'confirms the operations the batch end reached and reports the one that failed' do
        memcached_persistent(p) do |dc|
          dc.close
          dc.flush
          dc.set('existing', 'old')

          receipt = Dalli::QuietReceipt.new
          dc.quiet(receipt: receipt) do
            assert_nil dc.set('a', 1)
            assert_nil dc.add('existing', 2) # memcached answers NS
            assert_nil dc.set('c', 3)
          end

          assert_equal %w[a c], receipt.confirmed
          assert_equal %w[existing], receipt.failed.keys
          assert_equal 'NS', receipt.failed['existing'].code
          assert_empty receipt.inconclusive
          assert_empty receipt.pending
          assert_predicate receipt, :settled?
          assert_equal :confirmed, receipt.status('a')
          assert_equal :failed, receipt.status('existing')

          # The failure was reported, not applied
          assert_equal 'old', dc.get('existing')
          assert_equal 1, dc.get('a')
          assert_equal 3, dc.get('c')
        end
      end

      it 'yields a new receipt with receipt: true and keeps the block return value' do
        memcached_persistent(p) do |dc|
          dc.close
          dc.flush

          yielded = nil
          ret = dc.quiet(receipt: true) do |receipt|
            yielded = receipt
            dc.set('a', 1)
            :block_value
          end

          assert_equal :block_value, ret
          assert_kind_of Dalli::QuietReceipt, yielded
          assert_equal %w[a], yielded.confirmed
        end
      end

      it 'rejects a receipt that is not a Dalli::QuietReceipt' do
        memcached_persistent(p) do |dc|
          assert_raises(ArgumentError) { dc.quiet(receipt: []) { dc.set('a', 1) } }
        end
      end

      it 'marks quiet deletes and increments of missing keys as failed' do
        memcached_persistent(p) do |dc|
          dc.close
          dc.flush

          receipt = Dalli::QuietReceipt.new
          dc.quiet(receipt: receipt) do
            dc.set('a', 1)
            dc.delete('missing')
            dc.incr('counter', 1)
          end

          assert_equal %w[a], receipt.confirmed
          assert_equal %w[counter missing], receipt.failed.keys.sort
          assert receipt.failed.values.all? { |f| f.code == 'NF' }
        end
      end

      it 'leaves operations inconclusive when the connection closes before the batch end' do
        memcached_mock(lambda { |sock|
          while (line = sock.gets)
            case line
            when /\Aversion/
              sock.write("VERSION 1.6.45\r\n")
            when /\Ams /
              sock.read(line.split[2].to_i + 2) # the value and its CRLF
            when /\Amn/
              # Answer the second quiet set, then drop the connection
              # without the batch's MN
              sock.write("NS Oq2\r\n")
              sock.close
              break
            end
          end
        }) do
          dc = Dalli::Client.new('localhost:19123', raw: true)
          receipt = Dalli::QuietReceipt.new
          dc.quiet(receipt: receipt) do
            dc.set('a', '1')
            dc.set('b', '2')
            dc.set('c', '3')
          end

          assert_equal %w[b], receipt.failed.keys
          # Unconfirmed by the missing batch end, a and c must not pass as applied
          assert_equal %w[a c], receipt.inconclusive.sort
          assert_empty receipt.confirmed
        end
      end

      it 'settles a deferred receipt when the replies are drained later' do
        memcached_persistent(p, 21_345, '', { defer_drain: true }) do |dc|
          dc.close
          dc.flush

          receipt = Dalli::QuietReceipt.new
          dc.quiet(receipt: receipt) { dc.set('a', 1) }

          assert_equal %w[a], receipt.pending
          refute_predicate receipt, :settled?

          dc.drain_deferred_responses

          assert_equal %w[a], receipt.confirmed
          assert_predicate receipt, :settled?
        end
      end

      it 'settles the receipt when another request drains the replies' do
        memcached_persistent(p) do |dc|
          dc.close
          dc.flush
          dc.set('existing', 'old')

          receipt = Dalli::QuietReceipt.new
          entered = Queue.new
          release = Queue.new
          thread = Thread.new do
            dc.quiet(receipt: receipt) do
              dc.set('a', 1)
              dc.add('existing', 2)
              entered << true
              release.pop
            end
          end
          entered.pop

          assert_equal %w[a existing], receipt.pending.sort

          # This thread's plain request first reads the quiet block's replies
          assert_equal 'old', dc.get('existing')
          assert_equal %w[a], receipt.confirmed
          assert_equal %w[existing], receipt.failed.keys

          release << true
          thread.join
        end
      end

      it 'distinguishes a locally cancelled wait from a server rejection' do
        memcached_persistent(p) do |dc|
          dc.close
          dc.flush

          receipt = Dalli::QuietReceipt.new
          assert_raises(Dalli::DeadlineExceededError) do
            dc.with_deadline(0) do
              dc.quiet(receipt: receipt) { dc.set('a', 1) }
            end
          end

          # The wait was cancelled locally; nothing was rejected by the server
          assert_empty receipt.failed
          assert_empty receipt.confirmed
        end
      end

      it 'leaves operations inconclusive when a deadline cuts the drain short' do
        memcached_mock(lambda { |sock|
          while (line = sock.gets)
            case line
            when /\Aversion/
              sock.write("VERSION 1.6.45\r\n")
            when /\Ams /
              sock.read(line.split[2].to_i + 2) # the value and its CRLF
            when /\Amn/
              sleep 2 # never answers the batch's noop in time
            end
          end
        }) do
          dc = Dalli::Client.new('localhost:19123', raw: true)
          receipt = Dalli::QuietReceipt.new
          assert_raises(Dalli::DeadlineExceededError) do
            dc.with_deadline(0.2) do
              dc.quiet(receipt: receipt) { dc.set('a', '1') }
            end
          end

          # The local wait was cancelled; the server neither confirmed nor rejected
          assert_equal %w[a], receipt.inconclusive
          assert_empty receipt.failed
          assert_empty receipt.confirmed
        end
      end

      it 'lets diagnostic reads of a settled receipt leave the next batch alone' do
        memcached_persistent(p) do |dc|
          dc.close
          dc.flush

          first = Dalli::QuietReceipt.new
          dc.quiet(receipt: first) { dc.set('a', 1) }
          assert_equal %w[a], first.confirmed

          second = Dalli::QuietReceipt.new
          dc.quiet(receipt: second) do
            dc.set('b', 2)
            # Inspecting the previous receipt must not consume this batch's replies
            first.confirmed
            first.failed
            first.settled?
          end

          assert_equal %w[b], second.confirmed
          assert_equal 1, dc.get('a')
          assert_equal 2, dc.get('b')
        end
      end

      describe 'nested quiet blocks' do
        def record_noops(client)
          noops = []
          client.send(:ring).servers.each do |server|
            original = server.method(:request)
            server.define_singleton_method(:request) do |opkey, *args|
              noops << opkey if opkey == :noop
              original.call(opkey, *args)
            end
          end
          noops
        end

        it 'gives each scope its own operations and drains once at the outermost end' do
          memcached_persistent(p) do |dc|
            dc.close
            dc.flush
            noops = record_noops(dc)

            outer = Dalli::QuietReceipt.new
            inner = Dalli::QuietReceipt.new
            dc.quiet(receipt: outer) do
              dc.set('a', 1)
              dc.quiet(receipt: inner) { dc.set('b', 2) }
              dc.set('c', 3)
            end

            assert_equal %w[a c], outer.confirmed.sort
            assert_equal %w[b], inner.confirmed
            assert_equal 1, noops.size
            assert_equal 1, dc.get('a')
            assert_equal 2, dc.get('b')
            assert_equal 3, dc.get('c')
          end
        end

        it 'registers inner operations on the outer receipt when the inner block has none' do
          memcached_persistent(p) do |dc|
            dc.close
            dc.flush

            outer = Dalli::QuietReceipt.new
            dc.quiet(receipt: outer) do
              dc.set('a', 1)
              dc.quiet { dc.set('b', 2) }
            end

            assert_equal %w[a b], outer.confirmed.sort
          end
        end
      end
    end
  end
end
