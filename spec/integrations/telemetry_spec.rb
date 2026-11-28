# frozen_string_literal: true

require 'spec_helper'

describe 'Telemetry integration testing' do
  let(:socket) { FakeUDPSocket.new(copy_message: true) }

  subject do
    Datadog::Statsd.new('localhost', 1234,
      telemetry_flush_interval: -1,
      origin_detection: false,
    )
  end

  before do
    allow(Socket).to receive(:new).and_return(socket)
    allow(UDPSocket).to receive(:new).and_return(socket)
  end

  let(:namespace) { nil }
  let(:sample_rate) { nil }
  let(:tags) { nil }

  let(:socket) { FakeUDPSocket.new(copy_message: true) }

  context 'when disabling telemetry' do
    subject do
      Datadog::Statsd.new('localhost', 1234,
        telemetry_enable: false,
        origin_detection: false,
      )
    end

    it 'does not send any telemetry' do
      subject.count("test", 21)
      subject.flush(sync: true)

      expect(socket.recv[0]).to eq 'test:21|c'
    end

    it 'is disabled' do
      expect(subject.telemetry).to be nil
    end
  end

  it 'is enabled by default' do
    expect(subject.telemetry).not_to be nil
  end

  context 'when flushing only every 2 seconds' do
    before do
      Timecop.freeze(DateTime.new(2020, 2, 22, 12, 12, 12))
      allow(Process).to receive(:clock_gettime).and_return(0)
      subject
    end

    after do
      Timecop.return
    end

    subject do
      Datadog::Statsd.new('localhost', 1234,
        telemetry_flush_interval: 2,
        origin_detection: false,
      )
    end

    it 'does not send telemetry before the delay' do
      Timecop.freeze(DateTime.new(2020, 2, 22, 12, 12, 13))
      allow(Process).to receive(:clock_gettime).and_return(1)

      subject.count('test', 21)

      subject.flush(sync: true)

      expect(socket.recv[0]).to eq 'test:21|c'
    end

    it 'sends telemetry after the delay' do
      Timecop.freeze(DateTime.new(2020, 2, 22, 12, 12, 15))
      allow(Process).to receive(:clock_gettime).and_return(3)

      subject.count('test', 21)

      subject.flush(sync: true)

      expect(socket.recv[0]).to eq_with_telemetry 'test:21|c'
    end
  end

  it 'handles all data type' do
    subject.increment('test', 1)
    subject.flush(sync: true)
    expect(socket.recv[0]).to eq_with_telemetry('test:1|c', metrics: 1, packets_sent: 0, bytes_sent: 0)

    subject.decrement('test', 1)
    subject.flush(sync: true)
    expect(socket.recv[0]).to eq_with_telemetry('test:-1|c', metrics: 1, packets_sent: 1, bytes_sent: 1102)

    subject.count('test', 21)
    subject.flush(sync: true)
    expect(socket.recv[0]).to eq_with_telemetry('test:21|c', metrics: 1, packets_sent: 1, bytes_sent: 1106)

    subject.gauge('test', 21)
    subject.flush(sync: true)
    expect(socket.recv[0]).to eq_with_telemetry('test:21|g', metrics: 1, packets_sent: 1, bytes_sent: 1106)

    subject.histogram('test', 21)
    subject.flush(sync: true)
    expect(socket.recv[0]).to eq_with_telemetry('test:21|h', metrics: 1, packets_sent: 1, bytes_sent: 1106)

    subject.timing('test', 21)
    subject.flush(sync: true)
    expect(socket.recv[0]).to eq_with_telemetry('test:21|ms', metrics: 1, packets_sent: 1, bytes_sent: 1106)

    subject.set('test', 21)
    subject.flush(sync: true)
    expect(socket.recv[0]).to eq_with_telemetry('test:21|s', metrics: 1, packets_sent: 1, bytes_sent: 1107)

    subject.service_check('sc', 0)
    subject.flush(sync: true)
    expect(socket.recv[0]).to eq_with_telemetry('_sc|sc|0', metrics: 0, service_checks: 1, packets_sent: 1, bytes_sent: 1106)

    subject.event('ev', 'text')
    subject.flush(sync: true)
    expect(socket.recv[0]).to eq_with_telemetry('_e{2,4}:ev|text', metrics: 0, events: 1, packets_sent: 1, bytes_sent: 1105)
  end

  context 'when telemetry itself cannot be sent' do
    let(:socket) do
      FakeUDPSocket.new(copy_message: true).tap do |s|
        s.error_on_telemetry('telemetry rejected by the stand-in')
      end
    end

    it 'restores the real business volume in the next successful report, without recursive growth' do
      # The stand-in rejects the first two telemetry reports while still
      # accepting business metrics.
      subject.gauge('test', 21)
      subject.flush(flush_telemetry: true, sync: true)

      expect(subject.telemetry.last_send_status).to eq :dropped
      expect(subject.telemetry.telemetry_packets_dropped).to eq 1
      # Telemetry's own failure is observed apart: it is not a business drop
      # and does not feed the next report.
      expect(subject.telemetry.packets_dropped).to eq 0
      expect(subject.telemetry.bytes_dropped).to eq 0
      # The business metric was still accepted by the stand-in.
      expect(socket.recv[0]).to eq 'test:21|g'

      subject.gauge('test', 21)
      subject.flush(flush_telemetry: true, sync: true)

      expect(subject.telemetry.last_send_status).to eq :dropped
      expect(subject.telemetry.telemetry_packets_dropped).to eq 2
      expect(subject.telemetry.packets_dropped).to eq 0
      expect(subject.telemetry.bytes_dropped).to eq 0
      expect(socket.recv[0]).to eq 'test:21|g'

      # Stand-in recovers.
      socket.error_on_telemetry(nil)

      subject.gauge('test', 21)
      subject.flush(sync: true)

      # The next successful report restores the business volume observed during
      # the outage (3 metrics). Its bytes/packets counters show no recursive
      # growth: the failures never leaked into the business counters.
      expect(socket.recv[0]).to eq_with_telemetry('test:21|g',
                                                  metrics: 3,
                                                  service_checks: 0,
                                                  events: 0,
                                                  bytes_sent: 0,
                                                  packets_sent: 0,
                                                  packets_dropped: 0,
                                                  packets_dropped_writer: 0,
                                                  bytes_dropped: 0,
                                                  bytes_dropped_writer: 0)

      expect(subject.telemetry.metrics).to eq 0
      expect(subject.telemetry.packets_dropped).to eq 0
      expect(subject.telemetry.bytes_dropped).to eq 0
      expect(subject.telemetry.telemetry_packets_dropped).to eq 2
      expect(subject.telemetry.last_send_status).to eq :sent
    end

    it 'does not generate another identical telemetry report with nothing new' do
      subject.gauge('test', 21)
      subject.flush(flush_telemetry: true, sync: true)

      expect(subject.telemetry.telemetry_packets_dropped).to eq 1

      # Nothing new happened: a flush must not fabricate a new report out of
      # the failure itself.
      subject.flush(flush_telemetry: true, sync: true)
      expect(subject.telemetry.telemetry_packets_dropped).to eq 1

      subject.flush(flush_telemetry: true, sync: true)
      expect(subject.telemetry.telemetry_packets_dropped).to eq 1
    end
  end

  context 'when everything is dropped' do
    let(:socket) do
      FakeUDPSocket.new(copy_message: true).tap do |s|
        s.error_on_send('some error')
      end
    end

    it 'counts only business data as dropped, never the telemetry failure itself' do
      subject.gauge('test', 21)
      subject.flush(flush_telemetry: true, sync: true)

      # Business metrics are still tracked (they were submitted) and their
      # write failure is a business drop.
      expect(subject.telemetry.metrics).to eq 1
      expect(subject.telemetry.bytes_dropped).to eq 9
      expect(subject.telemetry.packets_dropped).to eq 1
      # The telemetry report's own rejection is observed apart and is not
      # folded into the business drop counters.
      expect(subject.telemetry.telemetry_packets_dropped).to eq 1
      expect(subject.telemetry.last_send_status).to eq :dropped

      subject.gauge('test', 21)
      subject.flush(flush_telemetry: true, sync: true)

      expect(subject.telemetry.metrics).to eq 2
      expect(subject.telemetry.bytes_dropped).to eq 18
      expect(subject.telemetry.packets_dropped).to eq 2
      expect(subject.telemetry.telemetry_packets_dropped).to eq 2
    end
  end
end
