RSpec::Support.require_rspec_core "formatters/base_formatter"
require 'json'

module RSpec
  module Core
    module Formatters
      # @private
      class JsonFormatter < BaseFormatter
        Formatters.register self, :message, :dump_summary, :dump_profile, :stop, :seed, :close,
                            :non_example_exception

        attr_reader :output_hash

        def initialize(output)
          super
          @output_hash = {
            :version => RSpec::Core::Version::STRING
          }
        end

        def message(notification)
          (@output_hash[:messages] ||= []) << notification.message
        end

        def dump_summary(summary)
          @output_hash[:summary] = {
            :duration => summary.duration,
            :example_count => summary.example_count,
            :failure_count => summary.failure_count,
            :pending_count => summary.pending_count,
            :errors_outside_of_examples_count => summary.errors_outside_of_examples_count
          }
          @output_hash[:summary_line] = summary.totals_line
        end

        def stop(group_notification)
          @output_hash[:examples] = group_notification.notifications.map do |notification|
            format_example(notification.example).tap do |hash|
              e = notification.example.exception

              if e
                hash[:exception] = {
                  :class => e.class.name,
                  :message => e.message,
                  :backtrace => notification.formatted_backtrace,
                }
              end
            end
          end
        end

        def seed(notification)
          return unless notification.seed_used?
          @output_hash[:seed] = notification.seed
        end

        # @private
        def non_example_exception(notification)
          (@output_hash[:errors_outside_of_examples] ||= []) <<
            format_non_example_exception(notification)
        end

        def close(_notification)
          output.write serialize(@output_hash)
        end

        def dump_profile(profile)
          @output_hash[:profile] = {}
          dump_profile_slowest_examples(profile)
          dump_profile_slowest_example_groups(profile)
        end

        # @api private
        def dump_profile_slowest_examples(profile)
          @output_hash[:profile] = {}
          @output_hash[:profile][:examples] = profile.slowest_examples.map do |example|
            format_example(example).tap do |hash|
              hash[:run_time] = example.execution_result.run_time
            end
          end
          @output_hash[:profile][:slowest] = profile.slow_duration
          @output_hash[:profile][:total] = profile.duration
        end

        # @api private
        def dump_profile_slowest_example_groups(profile)
          @output_hash[:profile] ||= {}
          @output_hash[:profile][:groups] = profile.slowest_groups.map do |loc, hash|
            hash.update(:location => loc)
          end
        end

      private

        # Errors that happen outside of examples (e.g. while loading a spec
        # file or in a `:suite` hook) are delivered as structured data so
        # that JSON consumers can tell where each error belongs without
        # parsing the human readable message output.
        def format_non_example_exception(notification)
          {
            :sequence => notification.sequence,
            :phase => notification.phase&.to_s,
            :source => safe_string(notification.context_description),
            :exception => exception_to_hash(notification.exception)
          }
        end

        def exception_to_hash(exception, seen=[])
          return if exception.nil? || seen.include?(exception.__id__)

          {
            :class => safe_string(exception_class_name(exception)),
            :message => safe_string(safe_exception_message(exception)),
            :backtrace => formatted_backtrace_for(exception),
            :cause => exception_to_hash(safe_cause_of(exception), seen + [exception.__id__])
          }
        end

        def exception_class_name(exception)
          exception.class.name || exception.class.to_s
        end

        def safe_exception_message(exception)
          exception.message
        rescue StandardError
          ""
        end

        def safe_cause_of(exception)
          exception.cause
        rescue StandardError
          nil
        end

        def formatted_backtrace_for(exception)
          backtrace = exception.backtrace
          return [] unless backtrace

          RSpec.configuration.backtrace_formatter.format_backtrace(backtrace)
        rescue StandardError
          []
        end

        # Guards against values that `to_json` cannot handle (e.g. strings
        # with invalid byte sequences) so that one unusual exception cannot
        # corrupt the whole report.
        def safe_string(value)
          value.to_s.encode(Encoding::UTF_8, :invalid => :replace, :undef => :replace).scrub
        rescue StandardError
          ""
        end

        def serialize(hash)
          hash.to_json
        rescue JSON::GeneratorError, EncodingError
          # If the non-example errors cannot be serialized, drop just that
          # section so the rest of the report remains readable.
          hash.except(:errors_outside_of_examples).to_json
        end

        def format_example(example)
          {
            :id => example.id,
            :description => example.description,
            :full_description => example.full_description,
            :status => example.execution_result.status.to_s,
            :file_path => example.metadata[:file_path],
            :line_number  => example.metadata[:line_number],
            :run_time => example.execution_result.run_time,
            :pending_message => example.execution_result.pending_message,
          }
        end
      end
    end
  end
end
