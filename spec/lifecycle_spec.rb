require 'helper'

describe Delayed::Lifecycle do
  let(:lifecycle) { Delayed::Lifecycle.new }
  let(:callback) { lambda { |*_args| } }
  let(:arguments) { [1] }
  let(:behavior) { double(Object, :before! => nil, :after! => nil, :inside! => nil) }
  let(:wrapped_block) { proc { behavior.inside! } }

  describe 'before callbacks' do
    before(:each) do
      lifecycle.before(:execute, &callback)
    end

    it 'executes before wrapped block' do
      expect(callback).to receive(:call).with(*arguments).ordered
      expect(behavior).to receive(:inside!).ordered
      lifecycle.run_callbacks :execute, *arguments, &wrapped_block
    end
  end

  describe 'after callbacks' do
    before(:each) do
      lifecycle.after(:execute, &callback)
    end

    it 'executes after wrapped block' do
      expect(behavior).to receive(:inside!).ordered
      expect(callback).to receive(:call).with(*arguments).ordered
      lifecycle.run_callbacks :execute, *arguments, &wrapped_block
    end
  end

  describe 'around callbacks' do
    before(:each) do
      lifecycle.around(:execute) do |*args, &block|
        behavior.before!
        block.call(*args)
        behavior.after!
      end
    end

    it 'wraps a block' do
      expect(behavior).to receive(:before!).ordered
      expect(behavior).to receive(:inside!).ordered
      expect(behavior).to receive(:after!).ordered
      lifecycle.run_callbacks :execute, *arguments, &wrapped_block
    end

    it 'executes multiple callbacks in order' do
      expect(behavior).to receive(:one).ordered
      expect(behavior).to receive(:two).ordered
      expect(behavior).to receive(:three).ordered

      lifecycle.around(:execute) do |*args, &block|
        behavior.one
        block.call(*args)
      end
      lifecycle.around(:execute) do |*args, &block|
        behavior.two
        block.call(*args)
      end
      lifecycle.around(:execute) do |*args, &block|
        behavior.three
        block.call(*args)
      end
      lifecycle.run_callbacks(:execute, *arguments, &wrapped_block)
    end
  end

  describe 'teardown callbacks' do
    let(:attempts) { [] }
    let(:worker) { double('worker') }
    let(:job) { double('job') }

    context 'when the wrapped block fails' do
      before(:each) do
        lifecycle.after(:perform) { |*_args| attempts << :after }
        lifecycle.teardown(:perform) { |*_args| attempts << :teardown_1 }
        lifecycle.teardown(:perform) do |*_args|
          attempts << :teardown_2
          raise IOError, 'teardown'
        end
      end

      it 'attempts every teardown, reports teardown errors, and re-raises the original error' do
        logger = double('logger')
        allow(Delayed::Worker).to receive(:logger).and_return(logger)
        expect(logger).to receive(:error).with(/IOError: teardown/)

        expect do
          lifecycle.run_callbacks(:perform, worker, job) { raise 'job' }
        end.to raise_error(RuntimeError, 'job')

        # both teardowns were attempted, the normal after callback was not run
        expect(attempts).to eq(%i[teardown_1 teardown_2])
      end
    end

    context 'when the wrapped block succeeds' do
      it 'runs the normal after callback and the teardown once each' do
        lifecycle.after(:perform) { |*_args| attempts << :after }
        lifecycle.teardown(:perform) { |*_args| attempts << :teardown }

        lifecycle.run_callbacks(:perform, worker, job) { attempts << :perform }

        expect(attempts).to eq(%i[perform after teardown])
      end
    end
  end

  it 'raises if callback is executed with wrong number of parameters' do
    lifecycle.before(:execute, &callback)
    expect { lifecycle.run_callbacks(:execute, 1, 2, 3) {} }.to raise_error(ArgumentError, /1 parameter/)
  end
end
