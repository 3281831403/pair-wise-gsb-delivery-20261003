# frozen_string_literal: true

require 'rom/sql/errors'

module ROM
  module SQL
    # A view bound to the connection and scope of an open transaction
    # (or a savepoint within it)
    #
    # A view is obtained from a transaction via Transaction#view and can be
    # bound to a relation via Relation#bind. Relations bound to a view are
    # guaranteed to read through the view's connection while its transaction
    # scope is still open. Once the scope ends (commit or rollback), the view
    # expires and any attempt to use a relation bound to it raises
    # TransactionViewExpiredError instead of silently falling back to another
    # transaction or a plain connection.
    #
    # @api public
    class TransactionView
      # @!attribute [r] connection
      #   @return [Sequel::Database] connection the view is bound to
      #
      # @api public
      attr_reader :connection

      # @api private
      def initialize(connection)
        @connection = connection
        @active = true
      end

      # Whether the transaction scope this view belongs to is still open
      #
      # @return [Boolean]
      #
      # @api public
      def active?
        @active
      end

      # Mark the view as expired
      #
      # This is called by the owning transaction when its scope ends, either
      # by committing or by rolling back
      #
      # @return [TransactionView] self
      #
      # @api private
      def expire!
        @active = false
        self
      end

      # Raise unless the view is still active
      #
      # @return [TransactionView] self
      #
      # @raise [TransactionViewExpiredError] when the scope has already ended
      #
      # @api private
      def assert_active!
        return self if active?

        raise TransactionViewExpiredError,
              'transaction view is no longer active (its transaction or savepoint ' \
              'scope has ended); rebind the relation to an active transaction view ' \
              'instead of falling back to another transaction or a plain connection'
      end
    end
  end
end
