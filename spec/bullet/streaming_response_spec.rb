# frozen_string_literal: true

require 'spec_helper'

module Bullet
  describe 'streaming response analysis', :streaming do
    let(:notifier) { Support::CountingNotifier }

    before do
      Bullet.enable = true
      Bullet.stream_responses = true
      Bullet.skip_user_in_notification = true
      notifier.reset!
      allow(UniformNotifier).to receive(:active_notifiers).and_return([notifier])
    end

    after do
      Bullet.stream_responses = false
      Bullet.skip_user_in_notification = false
    end

    def build_middleware(body)
      app = ->(_env) { [200, { 'Content-Type' => 'application/json' }, body] }
      Bullet::Rack.new(app)
    end

    def call_with_path(middleware, path)
      middleware.call(
        'REQUEST_METHOD' => 'GET',
        'PATH_INFO' => path,
        'QUERY_STRING' => '',
        'REQUEST_URI' => "http://example.com#{path}"
      )
    end

    def context_of(proxy)
      proxy.instance_variable_get(:@context)
    end

    def notification_for(name)
      Bullet::Notification::CounterCache.new(name, :items)
    end

    context 'with two interleaved iterable bodies' do
      let(:body_a) do
        Support::IterableBodyDouble.new(%w[a1 a2]) do |chunk, _index|
          Bullet.notification_collector.add(notification_for("BodyA-#{chunk}"))
        end
      end
      let(:body_b) do
        Support::IterableBodyDouble.new(%w[b1]) do |chunk, _index|
          Bullet.notification_collector.add(notification_for("BodyB-#{chunk}"))
        end
      end

      it 'keeps one independent context per response and reports each once' do
        _status_a, _headers_a, proxy_a = call_with_path(build_middleware(body_a), '/a')
        _status_b, _headers_b, proxy_b = call_with_path(build_middleware(body_b), '/b')

        context_a = context_of(proxy_a)
        context_b = context_of(proxy_b)

        expect(proxy_a).to be_a(Bullet::ResponseBodyProxy)
        expect(proxy_b).to be_a(Bullet::ResponseBodyProxy)
        expect(context_a.id).not_to eq(context_b.id)

        proxy_a.each { |_chunk| }
        proxy_b.each { |_chunk| }

        expect(context_a.events.map { |event| event[:phase] }).to eq(%i[consume consume])
        expect(context_b.events.map { |event| event[:phase] }).to eq(%i[consume])
        expect(context_a.events).to all(include(context: context_a.id))
        expect(context_b.events).to all(include(context: context_b.id))

        proxy_a.close
        proxy_b.close

        expect(context_a.closing_status).to eq(:completed)
        expect(context_b.closing_status).to eq(:completed)

        expect(context_a.events.map { |event| event[:phase] }).to eq(%i[consume consume close])
        expect(context_b.events.map { |event| event[:phase] }).to eq(%i[consume close])

        collected_a = context_a.instance_variable_get(:@state)[:bullet_notification_collector].collection
        collected_b = context_b.instance_variable_get(:@state)[:bullet_notification_collector].collection

        expect(collected_a.map(&:base_class)).to match_array(%w[BodyA-a1 BodyA-a2])
        expect(collected_b.map(&:base_class)).to match_array(%w[BodyB-b1])
        expect(collected_a).not_to include(an_object_having_attributes(base_class: 'BodyB-b1'))
        expect(collected_b).not_to include(an_object_having_attributes(base_class: 'BodyA-a1'))

        expect(context_a.notifications_delivered).to eq(2)
        expect(context_b.notifications_delivered).to eq(1)
        expect(notifier.deliveries.size).to eq(3)
      end

      it 'flushes each report exactly once even if close is called repeatedly' do
        _s, _h, proxy_a = call_with_path(build_middleware(body_a), '/a')
        proxy_a.each { |_chunk| }
        proxy_a.close
        context_a = context_of(proxy_a)
        first_count = notifier.deliveries.size

        proxy_a.close

        expect(notifier.deliveries.size).to eq(first_count)
        expect(context_a.events.count { |event| event[:phase] == :close }).to eq(1)
      end
    end

    context 'when the client closes before consuming any chunk' do
      it 'records a distinguishable closed_early finish without notifications' do
        body = Support::IterableBodyDouble.new(%w[x y])
        _s, _h, proxy = call_with_path(build_middleware(body), '/early')
        context = context_of(proxy)

        proxy.close

        expect(context.closing_status).to eq(:closed_early)
        expect(context.consumed?).to be false
        expect(context.events).to contain_exactly(
          include(phase: :close, status: :closed_early)
        )
        expect(context.notifications_delivered).to eq(0)
        expect(notifier.deliveries).to be_empty
      end
    end

    context 'when the body raises while generating the first chunk' do
      it 're-raises the error and records an abandoned finish on close' do
        body = Support::RaisingIterableBodyDouble.new('first segment failed')
        _s, _h, proxy = call_with_path(build_middleware(body), '/raising')
        context = context_of(proxy)

        expect { proxy.each { |_chunk| } }.to raise_error('first segment failed')

        expect(context.events).to include(
          include(phase: :consume, status: :raised, error: StandardError)
        )

        proxy.close

        expect(context.closing_status).to eq(:abandoned)
        expect(context.consumer_error).to be_a(StandardError)
        expect(context.events.last).to include(phase: :close, status: :abandoned)
      end
    end

    context 'when stream_responses is disabled' do
      before { Bullet.stream_responses = false }

      it 'returns the original iterable body untouched and keeps synchronous notifications' do
        body = Support::IterableBodyDouble.new(%w[x])
        expect(Bullet).to receive(:perform_out_of_channel_notifications).once

        app = lambda do |_env|
          Bullet.notification_collector.add(notification_for('SyncBody'))
          [200, { 'Content-Type' => 'application/json' }, body]
        end
        _s, _h, response = call_with_path(Bullet::Rack.new(app), '/sync')

        expect(response).to equal(body)
        expect(response).not_to be_a(Bullet::ResponseBodyProxy)
      end
    end

    context 'with an array body' do
      it 'does not wrap the body since it is fully buffered' do
        app = ->(_env) { [200, { 'Content-Type' => 'application/json' }, %w[ready]] }
        _s, _h, response = Bullet::Rack.new(app).call(
          'REQUEST_METHOD' => 'GET',
          'PATH_INFO' => '/buffered',
          'QUERY_STRING' => '',
          'REQUEST_URI' => 'http://example.com/buffered'
        )

        expect(response).to eq(%w[ready])
        expect(response).not_to be_a(Bullet::ResponseBodyProxy)
      end
    end
  end
end
