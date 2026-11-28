# frozen_string_literal: true

RSpec.describe Shoryuken::Polling::BindingRegistry do
  subject(:registry) { described_class.new }

  describe '#assign' do
    it 'assigns a queue to a group' do
      binding = registry.assign('events', 'default')

      expect(binding.queue_name).to eq('events')
      expect(binding.group).to eq('default')
      expect(binding.current?).to be(true)
    end

    it 'keeps the generation when the queue is re-assigned to the same group' do
      first = registry.assign('events', 'default')
      second = registry.assign('events', 'default')

      expect(second.generation).to eq(first.generation)
    end

    it 'bumps the generation when the group changes' do
      first = registry.assign('events', 'default')
      second = registry.assign('events', 'priority')

      expect(second.generation).not_to eq(first.generation)
      expect(first.current?).to be(false)
      expect(second.current?).to be(true)
    end
  end

  describe '#rebind' do
    it 'moves a queue to another group and invalidates the previous attribution' do
      old = registry.assign('events', 'default')
      new_binding = registry.rebind('events', to: 'priority')

      expect(new_binding.group).to eq('priority')
      expect(old.current?).to be(false)
      expect(old.bound?).to be(true)
    end

    it 'bumps the generation even when the group name is unchanged' do
      old = registry.assign('events', 'default')
      new_binding = registry.rebind('events', to: 'default')

      expect(new_binding.generation).not_to eq(old.generation)
      expect(old.current?).to be(false)
    end

    it 'orphans the queue when rebound to nil' do
      old = registry.assign('events', 'default')
      registry.rebind('events', to: nil)

      expect(old.orphaned?).to be(true)
      expect(old.bound?).to be(false)
      expect(registry.binding_for('events')).to be_nil
    end
  end

  describe '#unbind' do
    it 'removes the queue and orphans its previous attribution' do
      old = registry.assign('events', 'default')
      removed = registry.unbind('events')

      expect(removed).to eq(old)
      expect(old.orphaned?).to be(true)
      expect(registry.bound?('events')).to be(false)
    end

    it 'returns nil for a queue that was never assigned' do
      expect(registry.unbind('missing')).to be_nil
    end
  end

  describe '#current? / #bound?' do
    it 'treats nil bindings as neither current nor recognized' do
      expect(registry.current?(nil)).to be(false)
    end

    it 'only reports the assignment matching the live group and generation' do
      binding = registry.assign('events', 'default')
      registry.assign('events', 'default')

      expect(registry.current?(binding)).to be(true)
    end
  end

  describe '#synchronize' do
    it 'assigns configured queues and forgets queues no longer listed' do
      stale = registry.assign('old', 'default')

      registry.synchronize(
        'default' => { queues: %w[default queue] },
        'priority' => { queues: %w[events] }
      )

      expect(registry.group_for('events')).to eq('priority')
      expect(registry.group_for('default')).to eq('default')
      expect(registry.bound?('old')).to be(false)
      expect(stale.orphaned?).to be(true)
    end

    it 'keeps the generation of a queue whose group did not change' do
      binding = registry.assign('events', 'default')

      registry.synchronize('default' => { queues: %w[events] })

      expect(registry.binding_for('events').generation).to eq(binding.generation)
    end
  end

  describe 'subscribers' do
    it 'notifies after a change with the new and previous bindings' do
      seen = []
      registry.subscribe { |binding, previous| seen << [binding&.group, previous&.group] }

      registry.assign('events', 'default')
      registry.rebind('events', to: 'priority')

      expect(seen).to eq([['default', nil], ['priority', 'default']])
    end

    it 'does not notify when an assignment is unchanged' do
      registry.assign('events', 'default')
      seen = []
      registry.subscribe { |binding, _previous| seen << binding }

      registry.assign('events', 'default')

      expect(seen).to be_empty
    end

    it 'unsubscribes a callback' do
      seen = []
      subscriber = registry.subscribe { seen << :called }

      registry.unsubscribe(subscriber)
      registry.assign('events', 'default')

      expect(seen).to be_empty
    end

    it 'does not let a raising subscriber break the assignment' do
      registry.subscribe { |_binding, _previous| raise 'boom' }
      allow(Shoryuken.logger).to receive(:error)

      expect { registry.assign('events', 'default') }.not_to raise_error
      expect(registry.bound?('events')).to be(true)
    end
  end

  describe 'thread safety' do
    it 'serializes concurrent reassignment and reads' do
      errors = []
      mutex = Mutex.new

      threads = Array.new(6) do |index|
        Thread.new do
          50.times do |step|
            registry.rebind("queue-#{step % 5}", to: "group-#{index % 2}")
            registry.binding_for("queue-#{step % 5}")
            registry.group_for("queue-#{step % 5}")
            registry.bound?("queue-#{step % 5}")
          end
        rescue => e
          mutex.synchronize { errors << e }
        end
      end

      threads.each(&:join)

      expect(errors).to be_empty
    end
  end
end
