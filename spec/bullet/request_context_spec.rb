# frozen_string_literal: true

require 'spec_helper'

module Bullet
  describe RequestContext do
    let(:env) { { 'REQUEST_URI' => 'GET /stream' } }

    def fresh_state
      Bullet.start_request
      Bullet.snapshot_request_state
    ensure
      Bullet.end_request
    end

    describe '#activate' do
      it 'restores the state present before activation' do
        context = described_class.new('ctx-1', env, fresh_state)
        Bullet.start_request
        outside_collector = Bullet.notification_collector

        context.activate do
          expect(Bullet.notification_collector).to eq(
            context.instance_variable_get(:@state)[:bullet_notification_collector]
          )
        end

        expect(Bullet.notification_collector).to eq(outside_collector)
      ensure
        Bullet.end_request
      end

      it 'restores the outer state even when the block raises' do
        context = described_class.new('ctx-2', env, fresh_state)
        Bullet.start_request
        outside_collector = Bullet.notification_collector

        expect do
          context.activate { raise 'boom' }
        end.to raise_error('boom')

        expect(Bullet.notification_collector).to eq(outside_collector)
      ensure
        Bullet.end_request
      end
    end

    describe '#finish' do
      let(:notifier) { Support::CountingNotifier }

      before do
        Bullet.skip_user_in_notification = true
        notifier.reset!
        allow(UniformNotifier).to receive(:active_notifiers).and_return([notifier])
      end

      after { Bullet.skip_user_in_notification = false }

      it 'is idempotent and only closes once' do
        context = described_class.new('ctx-3', env, fresh_state)

        expect(context.finish).to eq(:closed_early)
        expect(context.finish).to eq(:closed_early)

        expect(context.events.count { |event| event[:phase] == :close }).to eq(1)
      end

      it 'marks a consumed body completed and flushes its own notifications once' do
        state = fresh_state
        context = described_class.new('ctx-4', env, state)
        context.record_consume
        state[:bullet_notification_collector].add(
          Bullet::Notification::CounterCache.new('Streamed', :items)
        )

        expect(context.finish).to eq(:completed)

        expect(context.closing_status).to eq(:completed)
        expect(context.notifications_delivered).to eq(1)
        expect(notifier.deliveries.size).to eq(1)
        expect(context.events.last).to include(phase: :close, status: :completed)
      end

      it 'distinguishes a consumer error as abandoned' do
        context = described_class.new('ctx-5', env, fresh_state)
        context.record_consumer_error(StandardError.new('segment failed'))

        expect(context.finish).to eq(:abandoned)

        expect(context.consumer_error).to be_a(StandardError)
        expect(context.events.map { |event| event[:status] }).to eq(%i[raised abandoned])
      end
    end
  end
end
