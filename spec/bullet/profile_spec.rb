# frozen_string_literal: true

require 'spec_helper'

module Bullet
  describe 'Bullet.profile nesting' do
    subject { Bullet }

    let(:notifier) do
      Class.new do
        attr_reader :id

        def initialize(id)
          @id = id
        end

        def eql?(other)
          other.is_a?(self.class) && id == other.id
        end

        def hash
          [self.class, id].hash
        end

        def notifier=(_value); end

        def url=(_value); end

        def notify_out_of_channel; end
      end
    end

    let(:notified) { [] }

    before do
      Bullet.enable = true
      allow(Bullet).to receive(:perform_out_of_channel_notifications) do
        Bullet.notification_collector.collection.each do |notification|
          notification.notify_out_of_channel
        end
      end
      allow_any_instance_of(notifier).to receive(:notify_out_of_channel) do |notification|
        notified << notification.id
      end
    end

    after do
      Bullet.end_request if Bullet.start?
    end

    def add_notification(id)
      Bullet.notification_collector.add(notifier.new(id))
    end

    describe 'single-layer compatibility' do
      it 'returns the block result' do
        expect(Bullet.profile(:plain) { :block_result }).to eq(:block_result)
      end

      it 'clears request state after finishing' do
        Bullet.profile(:plain) { add_notification(:evidence) }
        expect(Bullet.notification_collector).to be_nil
        expect(Bullet).not_to be_start
      end

      it 'yields without profiling state when Bullet is disabled' do
        Bullet.enable = false
        expect(Bullet.profile(:plain) { :block_result }).to eq(:block_result)
        expect(Bullet.notification_collector).to be_nil
      end

      it 're-raises exceptions from the block and still clears request state' do
        expect { Bullet.profile(:plain) { raise 'root failed' } }.to raise_error('root failed')
        expect(Bullet.notification_collector).to be_nil
        expect(Bullet).not_to be_start
      end

      it 'does not notify when there is no evidence' do
        Bullet.profile(:plain) { :block_result }
        expect(notified).to be_empty
      end
    end

    describe 'nested merged scopes' do
      it 'collects parent and child evidence in occurrence order with nested scope paths' do
        report =
          Bullet.profile(:invoices, report: true) do
            add_notification(:invoice_n_plus_one)
            Bullet.profile(:items) { add_notification(:item_n_plus_one) }
            add_notification(:invoice_unused_eager_loading)
          end

        expect(report.entries.map { |entry| [entry.notification.id, entry.scope_path] }).to eq(
          [
            [:invoice_n_plus_one, [:invoices]],
            [:item_n_plus_one, [:invoices, :items]],
            [:invoice_unused_eager_loading, [:invoices]]
          ]
        )
      end

      it 'locates which layer produced each piece of evidence' do
        report =
          Bullet.profile(:invoices, report: true) do
            add_notification(:invoice_evidence)
            Bullet.profile(:items) do
              add_notification(:item_evidence)
              Bullet.profile(:taxes) { add_notification(:tax_evidence) }
            end
          end

        expect(report.entries_for(:items).map { |entry| entry.notification.id })
          .to contain_exactly(:item_evidence, :tax_evidence)
        expect(report.entries_for(:taxes).map { |entry| entry.notification.id })
          .to contain_exactly(:tax_evidence)
        expect(report.own_entries.map { |entry| entry.notification.id })
          .to contain_exactly(:invoice_evidence)
        expect(report.scope_paths).to eq([[:invoices], [:invoices, :items], [:invoices, :items, :taxes]])
      end

      it 'does not let the merged child fire a duplicate notification' do
        Bullet.profile(:invoices) do
          add_notification(:invoice_evidence)
          Bullet.profile(:items) { add_notification(:item_evidence) }
        end

        expect(notified).to contain_exactly(:invoice_evidence, :item_evidence)
      end

      it 'exposes the block result through the report when requested' do
        report = Bullet.profile(:invoices, report: true) { :job_result }
        expect(report.result).to eq(:job_result)
        expect(report.name).to eq(:invoices)
      end
    end

    describe 'standalone child scope' do
      it 'keeps a separate report instead of folding evidence into the parent' do
        child_report = nil
        parent_report =
          Bullet.profile(:invoices, report: true) do
            add_notification(:invoice_evidence)
            child_report =
              Bullet.profile(:items, merge: false, report: true) do
                add_notification(:item_evidence)
                :child_result
              end
          end

        expect(parent_report.notifications.map(&:id)).to contain_exactly(:invoice_evidence)
        expect(child_report.notifications.map(&:id)).to contain_exactly(:item_evidence)
        expect(child_report.entries.first.scope_path).to eq([:invoices, :items])
        expect(child_report.result).to eq(:child_result)
      end

      it 'fires its own notification once and leaves parent evidence untouched' do
        Bullet.profile(:invoices) do
          add_notification(:invoice_evidence)
          Bullet.profile(:items, merge: false) { add_notification(:item_evidence) }
          add_notification(:tax_evidence)
        end

        expect(notified).to contain_exactly(:invoice_evidence, :item_evidence, :tax_evidence)
      end
    end

    describe 'exception handling' do
      it 're-raises exceptions from a child while letting the parent continue' do
        report =
          Bullet.profile(:invoices, report: true) do
            add_notification(:before_evidence)
            expect do
              Bullet.profile(:items) do
                add_notification(:dropped_evidence)
                raise 'items failed'
              end
            end.to raise_error('items failed')
            add_notification(:after_evidence)
          end

        expect(report.notifications.map(&:id)).to contain_exactly(:before_evidence, :after_evidence)
      end

      it 'drops evidence gathered before the error by default' do
        report =
          Bullet.profile(:invoices, report: true) do
            add_notification(:before_evidence)
            begin
              Bullet.profile(:items) do
                add_notification(:item_evidence)
                raise 'items failed'
              end
            rescue StandardError
            end
          end

        expect(report.notifications.map(&:id)).to contain_exactly(:before_evidence)
      end

      it 'retains evidence gathered before the error with retain_on_error' do
        report =
          Bullet.profile(:invoices, report: true) do
            add_notification(:before_evidence)
            begin
              Bullet.profile(:items, retain_on_error: true) do
                add_notification(:item_evidence)
                raise 'items failed'
              end
            rescue StandardError
            end
            add_notification(:after_evidence)
          end

        expect(report.entries.map { |entry| [entry.notification.id, entry.scope_path] }).to eq(
          [
            [:before_evidence, [:invoices]],
            [:item_evidence, [:invoices, :items]],
            [:after_evidence, [:invoices]]
          ]
        )
      end

      it 'does not notify for a failed standalone layer unless evidence is retained' do
        Bullet.profile(:invoices) do
          begin
            Bullet.profile(:items, merge: false) do
              add_notification(:item_evidence)
              raise 'items failed'
            end
          rescue StandardError
          end
        end

        expect(notified).to be_empty
      end
    end

    describe 'report isolation' do
      it 'does not inherit evidence into the next independent profile' do
        Bullet.profile(:invoices, report: true) do
          add_notification(:invoice_evidence)
          Bullet.profile(:items) { add_notification(:item_evidence) }
        end

        next_report = Bullet.profile(:taxes, report: true) { add_notification(:tax_evidence) }

        expect(next_report.entries.map { |entry| [entry.notification.id, entry.scope_path] })
          .to eq([[:tax_evidence, [:taxes]]])
        expect(Bullet.notification_collector).to be_nil
      end

      it 'restores an enclosing request collector when nested inside an active request' do
        Bullet.start_request
        outer_collector = Bullet.notification_collector

        Bullet.profile(:job) { add_notification(:job_evidence) }

        expect(Bullet.notification_collector).to equal(outer_collector)
        expect(Bullet).to be_start
      end
    end
  end
end
