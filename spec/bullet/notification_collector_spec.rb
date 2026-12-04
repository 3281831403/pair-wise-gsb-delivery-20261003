# frozen_string_literal: true

require 'spec_helper'

module Bullet
  describe NotificationCollector do
    subject { NotificationCollector.new.tap { |collector| collector.add('value') } }

    context '#add' do
      it 'should add a value' do
        subject.add('value1')
        expect(subject.collection).to be_include('value1')
      end

      it 'should record the profiling scope path for each entry' do
        subject.add('scoped', [:root, :child])
        entry = subject.entries.find { |profile_entry| profile_entry.notification == 'scoped' }
        expect(entry.scope_path).to eq([:root, :child])
      end

      it 'should default the scope path to the collector scope' do
        collector = NotificationCollector.new([:root])
        collector.add('value')
        expect(collector.entries.first.scope_path).to eq([:root])
      end
    end

    context '#absorb' do
      it 'should fold nested entries while keeping their scope paths' do
        nested = NotificationCollector.new([:root, :nested])
        nested.add('nested_value')

        subject.absorb(nested)

        expect(subject.collection).to be_include('nested_value')
        entry = subject.entries.find { |profile_entry| profile_entry.notification == 'nested_value' }
        expect(entry.scope_path).to eq([:root, :nested])
      end

      it 'should de-duplicate notifications but keep every entry' do
        nested = NotificationCollector.new([:root, :nested])
        nested.add('value')

        subject.absorb(nested)

        expect(subject.collection.count('value')).to eq(1)
        expect(subject.entries.count { |entry| entry.notification == 'value' }).to eq(2)
      end
    end

    context '#reset' do
      it 'should reset collector' do
        subject.reset
        expect(subject.collection).to be_empty
        expect(subject.entries).to be_empty
      end
    end

    context '#notifications_present?' do
      it 'should be true if collection is not empty' do
        expect(subject).to be_notifications_present
      end

      it 'should be false if collection is empty' do
        subject.reset
        expect(subject).not_to be_notifications_present
      end
    end
  end
end
