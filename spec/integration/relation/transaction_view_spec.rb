# frozen_string_literal: true

RSpec.describe 'Relation / Transaction view binding' do
  include_context 'database setup'

  with_adapters do
    subject(:items) { relations[:items] }

    setup_tables do
      conn.create_table(:items) do
        primary_key :id
        column :value, Integer
      end
    end

    setup_relations do
      conf.relation(:items) { schema(infer: true) }
    end

    seed do
      conn[:items].insert(id: 1, value: 10)
    end

    it 'keeps unbound relations on the plain connection' do
      expect(items).not_to be_bound
      expect(items.transaction_view).to be_nil
      expect(items.one[:value]).to eql(10)
    end

    it 'rejects binding to anything but a transaction view' do
      expect { items.bind(conn) }.to raise_error(ArgumentError, /TransactionView/)
    end

    it 'defers execution to the bound connection and its transaction view' do
      outer_query = nil
      inner_query = nil

      items.transaction do |outer_tx|
        items.where(id: 1).update(value: 20)

        # deferred: the relation is bound now but executed later
        outer_query = items.bind(outer_tx.view)

        expect(outer_query).to be_bound
        expect(outer_query.transaction_view.connection).to be(conn)

        items.transaction(savepoint: true) do |inner_tx|
          items.where(id: 1).update(value: 30)
          inner_query = items.bind(inner_tx.view)

          raise ROM::Transaction::Rollback
        end

        # the savepoint was rolled back, the outer view still sees 20
        expect(outer_query.one[:value]).to eql(20)

        # the inner view expired together with its savepoint
        expect(inner_query.transaction_view).not_to be_active
        expect { inner_query.one }.to raise_error(ROM::SQL::TransactionViewExpiredError, /rebind/)
        expect { inner_query.where(id: 1).one }.to raise_error(ROM::SQL::TransactionViewExpiredError)

        raise ROM::Transaction::Rollback
      end

      # the outer transaction was rolled back too
      expect(items.one[:value]).to eql(10)

      items.transaction do |new_tx|
        # the saved outer query must not silently fall back to the new
        # transaction or a plain connection
        expect { outer_query.one }.to raise_error(ROM::SQL::TransactionViewExpiredError, /rebind/)

        # explicit rebinding to the active view works again and derived
        # restrictions keep the binding
        rebound = outer_query.bind(new_tx.view)

        expect(rebound.one[:value]).to eql(10)
        expect(rebound.where(value: 10).one[:id]).to eql(1)
        expect(rebound.where(value: 10)).to be_bound
      end
    end

    it 'requires rebinding instead of binding to an expired view' do
      expired = nil

      items.transaction do |tx|
        expired = tx.view
      end

      expect(expired).not_to be_active
      expect { items.bind(expired) }.to raise_error(ROM::SQL::TransactionViewExpiredError)
    end

    it 'can be unbound to use the plain connection again' do
      bound = nil

      items.transaction do |tx|
        bound = items.bind(tx.view)
      end

      unbound = bound.unbind

      expect(unbound).not_to be_bound
      expect(unbound.one[:value]).to eql(10)
    end
  end
end
