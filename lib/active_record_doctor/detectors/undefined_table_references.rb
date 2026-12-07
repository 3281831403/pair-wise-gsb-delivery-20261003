# frozen_string_literal: true

require "active_record_doctor/detectors/base"

module ActiveRecordDoctor
  module Detectors
    class UndefinedTableReferences < Base # :nodoc:
      @description = "detect models referencing undefined tables or views"
      @config = {
        ignore_models: {
          description: "models whose underlying tables should not be checked for existence",
          global: true
        }
      }

      private

      def message(model:, table:)
        "#{model} references a non-existent table or view named #{table}"
      end

      def detect
        inspector = table_existence_inspector

        each_model(except: config(:ignore_models), abstract: false) do |model|
          report = inspector.inspect_models([model])

          report.each do |observation|
            if observation.missing?
              problem!(model: model.name, table: model.table_name)
            elsif observation.insufficient?
              log(
                "#{model} table #{model.table_name} on #{observation.source} could not be " \
                "inspected (#{observation.error.class}: #{observation.error.message}); " \
                "skipping instead of reporting it as missing"
              )
            end
          end
        end
      end

      # A single inspector (and its role-scoped cache) is shared for the whole
      # run so that same-named tables on different connections are checked
      # independently while repeated lookups reuse the observation already made
      # on that exact binding.
      def table_existence_inspector
        @table_existence_inspector ||=
          ActiveRecordDoctor::TableExistence::Inspector.new(
            resolver: ActiveRecordDoctor::TableExistence::ActiveRecordBindingResolver.new
          )
      end
    end
  end
end
