# frozen_string_literal: true

require 'rom/sql/transaction_view'

module ROM
  module SQL
    # @api private
    class Transaction < ::ROM::Transaction
      attr_reader :connection
      private :connection

      def initialize(connection)
        super()
        @connection = connection
      end

      # Return a transaction view bound to this transaction's connection
      # and scope
      #
      # The view can be bound to a relation via Relation#bind, which defers
      # the relation's execution to the bound connection while this
      # transaction (or savepoint) scope is open. The view expires as soon
      # as the scope ends, no matter if it commits or rolls back.
      #
      # @return [TransactionView]
      #
      # @api public
      def view
        @view ||= TransactionView.new(connection)
      end

      def run(opts = EMPTY_HASH)
        connection.transaction(opts) { yield(self) }
      rescue ::ROM::Transaction::Rollback
        # noop
      ensure
        @view&.expire!
      end
    end
  end
end
