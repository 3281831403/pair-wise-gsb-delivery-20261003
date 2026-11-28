require 'spec_helper'

describe Datadog::Statsd::ServiceCheckWindow do
  subject do
    described_class.new(window, sink: sink, clock: -> { clock.value })
  end

  let(:window) { 5 }
  let(:emitted) { [] }
  let(:sink) { ->(message) { emitted << message } }
  let(:clock) { Struct.new(:value).new(0.0) }

  after do
    window_instance = defined?(@window_instance) && @window_instance
    window_instance.stop if window_instance
  end

  def build_window
    @window_instance = described_class.new(window, sink: sink, clock: -> { clock.value })
  end

  context 'with an invalid window' do
    context 'when the window is zero' do
      let(:window) { 0 }

      it 'raises an ArgumentError' do
        expect { build_window }.to raise_error(ArgumentError, /service_check_window must be a positive number/)
      end
    end

    context 'when the window is negative' do
      let(:window) { -1 }

      it 'raises an ArgumentError' do
        expect { build_window }.to raise_error(ArgumentError, /service_check_window must be a positive number/)
      end
    end

    context 'when the window is not a number' do
      let(:window) { 'nope' }

      it 'raises an ArgumentError' do
        expect { build_window }.to raise_error(ArgumentError, /service_check_window must be a positive number/)
      end
    end
  end

  describe '#add' do
    subject { build_window }

    let(:identity_a) { ['check.a', nil, nil] }
    let(:identity_b) { ['check.b', 'host', ['x', 'y']] }

    it 'does not emit before the window elapses' do
      subject.add(identity_a, 0, 'a')

      expect(emitted).to be_empty
    end

    it 'keeps only the latest submission of a repeated status' do
      subject.add(identity_a, 0, 'a-first')
      subject.add(identity_a, 0, 'a-second')
      subject.add(identity_a, 0, 'a-third')

      subject.flush

      expect(emitted).to eq ['a-third']
    end

    it 'keeps every status transition in order' do
      subject.add(identity_a, 0, 'a-ok')
      subject.add(identity_a, 1, 'a-warning')
      subject.add(identity_a, 2, 'a-critical')

      subject.flush

      expect(emitted).to eq ['a-ok', 'a-warning', 'a-critical']
    end

    it 'merges repeated statuses per source without losing another source transitions' do
      subject.add(identity_a, 0, 'a-ok')
      subject.add(identity_b, 1, 'b-warning-old')
      subject.add(identity_a, 0, 'a-ok-latest')
      subject.add(identity_b, 1, 'b-warning-new')
      subject.add(identity_b, 0, 'b-recovered')

      subject.flush

      expect(emitted).to eq ['a-ok-latest', 'b-warning-new', 'b-recovered']
    end

    it "does not let one source's success swallow another source's fault" do
      subject.add(identity_a, 0, 'a-ok')
      subject.add(identity_b, 1, 'b-warning')

      subject.flush

      expect(emitted).to eq ['a-ok', 'b-warning']
    end

    it 'keeps interleaved sources in submission order' do
      subject.add(identity_a, 0, 'a-1')
      subject.add(identity_b, 1, 'b-1')
      subject.add(identity_a, 2, 'a-2')
      subject.add(identity_b, 0, 'b-2')

      subject.flush

      expect(emitted).to eq ['a-1', 'b-1', 'a-2', 'b-2']
    end

    it 'does not reorder a source when a repeated status updates it' do
      subject.add(identity_a, 0, 'a-old')
      subject.add(identity_b, 1, 'b')
      subject.add(identity_a, 0, 'a-new')

      subject.flush

      expect(emitted).to eq ['a-new', 'b']
    end
  end

  describe '#flush' do
    subject { build_window }

    it 'releases everything pending' do
      subject.add(['a', nil, nil], 0, 'a')
      subject.add(['b', nil, nil], 1, 'b')

      subject.flush

      expect(emitted).to eq ['a', 'b']
    end

    it 'does not emit anything when nothing is pending' do
      subject.flush

      expect(emitted).to be_empty
    end

    it 'does not emit a pending check twice' do
      subject.add(['a', nil, nil], 0, 'a')

      subject.flush
      subject.flush

      expect(emitted).to eq ['a']
    end
  end

  describe 'expiry' do
    subject { build_window }

    # Moves the fake clock past the window and records a new check for an
    # unrelated source, so that the window sweeps the checks that are due.
    def elapse_window
      clock.value = window + 1
      subject.add(['other', nil, nil], 0, 'other')
      emitted.delete('other')
    end

    it 'emits the pending checks once the window elapsed' do
      subject.add(['a', nil, nil], 0, 'a')

      elapse_window

      expect(emitted).to eq ['a']
    end

    it 'emits a repeated status only once when it stays unchanged across the window' do
      subject.add(['a', nil, nil], 0, 'a-first')
      subject.add(['a', nil, nil], 0, 'a-second')

      elapse_window

      expect(emitted).to eq ['a-second']
    end

    it 'keeps a transition that happens after the window elapsed' do
      subject.add(['a', nil, nil], 0, 'a-ok')

      clock.value = window + 1
      subject.add(['a', nil, nil], 2, 'a-critical')

      expect(emitted).to eq ['a-ok']

      subject.flush

      expect(emitted).to eq ['a-ok', 'a-critical']
    end

    it 'still emits a source that never stops repeating, at least once per window' do
      subject.add(['a', nil, nil], 0, 'a-first')
      clock.value = window - 1
      subject.add(['a', nil, nil], 0, 'a-second')

      expect(emitted).to be_empty

      clock.value = window + 1
      subject.add(['a', nil, nil], 0, 'a-third')

      expect(emitted).to eq ['a-second']
    end
  end
end
