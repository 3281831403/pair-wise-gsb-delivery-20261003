# frozen_string_literal: true

require "active_record_doctor/detectors/base"
require "active_record_doctor/sequence_capacity"

module ActiveRecordDoctor
  module Detectors
    class ShortPrimaryKeyType < Base # :nodoc:
      @description = "detect primary keys with short integer types"
      @config = {
        ignore_tables: {
          description: "tables whose primary keys should not be checked",
          global: true
        }
      }

      attr_writer :sequence_catalog

      def initialize(config:, logger:, io:)
        super
        @sequence_receipts = []
      end

      # Returns the evidence-backed sequence headroom receipt for one primary
      # key. The type diagnostic remains available separately in the receipt
      # and through the detector's normal output stream.
      def sequence_state(table, column = nil, catalog: nil)
        column ||= primary_key(table)

        SequenceCapacity.read(
          table: table,
          column: column,
          catalog: catalog || sequence_catalog,
          connection: connection,
          diagnostic: type_diagnostic(table, column)
        )
      end

      alias sequence_headroom sequence_state

      def sequence_receipts
        @sequence_receipts ||= []
      end

      private

      def message(table:, column:)
        "change the type of #{table}.#{column} to bigint"
      end

      def detect
        return if ActiveRecordDoctor::Utils.sqlite?

        each_table(except: config(:ignore_tables)) do |table|
          column = primary_key(table)
          next if column.nil?
          next if !integer?(column) || bigint?(column)

          problem!(table: table, column: column.name)
          sequence_receipts << collect_sequence_receipt(table, column)
        end
      end

      def collect_sequence_receipt(table, column)
        sequence_state(table, column)
      rescue StandardError => error
        SequenceCapacity.error_receipt(
          table: table,
          column: column,
          diagnostic: type_diagnostic(table, column),
          error: error
        )
      end

      def sequence_catalog
        @sequence_catalog ||= SequenceCapacity::Catalog.new(connection)
      end

      def type_diagnostic(table, column)
        {
          table: table,
          column: column.name,
          message: message(table: table, column: column.name),
          column_type: column.type,
          sql_type: column.sql_type
        }
      end

      def bigint?(column)
        if column.respond_to?(:bigint?)
          column.bigint?
        else
          /\Abigint\b/.match?(column.sql_type)
        end
      end

      def integer?(column)
        column.type == :integer
      end
    end
  end
end
