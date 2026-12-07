# frozen_string_literal: true

require "active_record_doctor/detectors/base"
require_relative "mismatched_foreign_key_type/pair"

module ActiveRecordDoctor
  module Detectors
    class MismatchedForeignKeyType < Base # :nodoc:
      @description = "detect foreign key type mismatches"
      @config = {
        ignore_tables: {
          description: "tables whose foreign keys should not be checked",
          global: true
        },
        ignore_columns: {
          description: "foreign keys, written as table.column, that should not be checked"
        }
      }

      attr_reader :pair_readings

      def initialize(config:, logger:, io:)
        super
        @pair_readings = []
      end

      private

      def message(from_table:, from_column:, from_type:, to_table:, to_column:, to_type:)
        # rubocop:disable Layout/LineLength
        "#{from_table}.#{from_column} is a foreign key of type #{from_type} and references #{to_table}.#{to_column} of type #{to_type} - foreign keys should be of the same type as the referenced column"
        # rubocop:enable Layout/LineLength
      end

      def detect
        @pair_readings = []
        scanner = PairScanner.new(
          column_resolver: ->(_connection, table_name, column_name) do
            column(table_name, column_name)
          end
        )
        catalog_connection = safe_connection

        each_table(except: config(:ignore_tables)) do |table|
          each_foreign_key(table) do |foreign_key|
            readings = scanner.inspect(
              constraint: foreign_key,
              source_table: table,
              source_connection: catalog_connection,
              target_connection: catalog_connection
            )

            readings.each do |pair|
              @pair_readings << pair
              log_pair_reading(pair)

              next if ignored_pair?(pair)
              next unless pair.mismatching?

              problem!(**pair.diagnostic_attributes)
            end
          end
        end
      end

      def ignored_pair?(pair)
        return false if pair.source_name.nil?

        ignored?("#{pair.source_table}.#{pair.source_name}", config(:ignore_columns))
      end

      def safe_connection
        connection
      rescue StandardError
        nil
      end

      def log_pair_reading(pair)
        log("Foreign key pair #{pair.position + 1} on #{pair.source_table}") do
          log("constraint: #{pair.constraint_name.inspect}")
          log("pair: #{pair.source_name.inspect} <-> #{pair.target_name.inspect}")
          log("status: #{pair.status} (#{pair.reason})")
          log(pair.evidence_description) if pair.unverified? || pair.incomplete?
        end
      end
    end
  end
end
