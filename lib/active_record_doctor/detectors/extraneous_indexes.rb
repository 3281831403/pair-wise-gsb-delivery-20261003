# frozen_string_literal: true

require "active_record_doctor/detectors/base"
require "active_record_doctor/read_constraint"

module ActiveRecordDoctor
  module Detectors
    class ExtraneousIndexes < Base # :nodoc:
      @description = "identify indexes that can be dropped without degrading performance"
      @config = {
        ignore_tables: {
          description: "tables whose indexes should never be reported as extraneous",
          global: true
        },
        ignore_indexes: {
          description: "indexes that should never be reported as extraneous",
          global: true
        },
        read_constraints: {
          description: "declared reads (table, equality columns and order) an index must be able to serve"
        },
        read_requirements: {
          description: "alias for read_constraints"
        },
        query_constraints: {
          description: "alias for read_constraints"
        },
        access_patterns: {
          description: "alias for read_constraints"
        }
      }

      private

      def message(table:, extraneous_index:, replacement_indexes:, replacement_reads: nil)
        if replacement_indexes.nil?
          "remove #{extraneous_index} from #{table} - coincides with the primary key on the table"
        else
          replacement_descriptions = replacement_indexes.map do |name|
            reads = (replacement_reads || {})[name] || []
            scan_description = describe_scans(reads)
            scan_description ? "#{name} (#{scan_description})" : name
          end

          # rubocop:disable Layout/LineLength
          "remove the index #{extraneous_index} from the table #{table} - queries should be able to use the following #{'index'.pluralize(replacement_indexes.count)} instead: #{replacement_descriptions.join(' or ')}"
          # rubocop:enable Layout/LineLength
        end
      end

      def detect
        subindexes_of_multi_column_indexes
        indexed_primary_keys
      end

      def subindexes_of_multi_column_indexes
        log(__method__) do
          each_data_source(except: config(:ignore_tables)) do |table|
            each_index(table, except: config(:ignore_indexes), multicolumn_only: true) do |index, indexes|
              replacements = indexes.filter_map do |other_index|
                next if index == other_index

                reads = replacement_reads(index, other_index, table: table)
                next if reads.nil?

                [other_index, reads]
              end

              if replacements.empty?
                log("Found no replacement indexes; skipping")
                next
              end

              replacements.sort_by! { |other_index, _reads| other_index.name }

              problem!(
                table: table,
                extraneous_index: index.name,
                replacement_indexes: replacements.map { |other_index, _reads| other_index.name },
                replacement_reads: replacements.to_h do |other_index, reads|
                  [other_index.name, reads]
                end
              )
            end
          end
        end
      end

      def indexed_primary_keys
        log(__method__) do
          each_table(except: config(:ignore_tables)) do |table|
            each_index(table, except: config(:ignore_indexes), multicolumn_only: true) do |index|
              primary_key = connection.primary_key(table)
              if index.columns == [primary_key] && index.where.nil?
                problem!(table: table, extraneous_index: index.name, replacement_indexes: nil)
              end
            end
          end
        end
      end

      def replaceable_with?(index1, index2, table: nil)
        !replacement_reads(index1, index2, table: table).nil?
      end

      # Returns nil when index2 cannot replace index1. Otherwise returns an
      # array of [constraint, scan] pairs that justify the replacement. An
      # empty array means index2 is structurally sufficient and no declared
      # read constraint applies to index1.
      def replacement_reads(index1, index2, table: nil)
        return nil unless structurally_replaceable?(index1, index2)

        table ||=
          if index1.respond_to?(:table)
            index1.table
          elsif index2.respond_to?(:table)
            index2.table
          end
        if table.nil?
          tables = read_constraints.map(&:table).uniq
          table = tables.first if tables.count == 1
        end
        constraints = read_constraints_for(table).select do |constraint|
          constraint.related_to?(index1)
        end

        return [] if constraints.empty?

        scans = constraints.map do |constraint|
          [
            constraint,
            constraint.scan_for(index1),
            constraint.scan_for(index2)
          ]
        end

        return nil unless scans.all? do |constraint, target_scan, replacement_scan|
          replacement_scan && (target_scan || constraint.prefix_of?(index1))
        end

        scans.map { |constraint, _target_scan, replacement_scan| [constraint, replacement_scan] }
      end

      def structurally_replaceable?(index1, index2)
        return false if index1.type != index2.type
        return false if index1.using != index2.using
        return false if index1.where != index2.where
        return false if opclasses(index1) != opclasses(index2)

        index1_columns = Array(index1.columns)
        index2_columns = Array(index2.columns)

        case [index1.unique, index2.unique]
        when [true, true]
          contains_all?(index1_columns, index2_columns)
        when [true, false]
          false
        else
          prefix?(index1_columns, index2_columns) &&
            contains_all?(index2_columns + includes(index2), includes(index1))
        end
      end

      def opclasses(index)
        index.respond_to?(:opclasses) ? index.opclasses : nil
      end

      def prefix?(lhs, rhs)
        lhs.count <= rhs.count && rhs[0...lhs.count] == lhs
      end

      def contains_all?(array1, array2)
        (array2 - array1).empty?
      end

      def includes(index)
        index.respond_to?(:include) ? Array(index.include) : []
      end

      def configured_read_constraints
        settings = @config.detectors.fetch(underscored_name)
        %i[read_constraints read_requirements query_constraints access_patterns].flat_map do |key|
          ReadConstraint.parse_collection(settings[key])
        end
      end

      def read_constraints
        @read_constraints ||= configured_read_constraints
      end

      def read_constraints_for(table)
        read_constraints.select { |constraint| constraint.table == table.to_s }
      end

      def describe_scans(scans)
        return nil if scans.empty?

        scans.map do |constraint, scan|
          "#{scan} scan preserving #{constraint.description}"
        end.join("; ")
      end
    end
  end
end
