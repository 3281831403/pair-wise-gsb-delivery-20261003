# frozen_string_literal: true

require 'json'
require_relative 'json_display_budget'

module RuboCop
  module Formatter
    # This formatter formats the report data in JSON format.
    class JSONFormatter < BaseFormatter
      include PathUtil

      SELECTION_RULE = 'For each cop, order all of its offenses across the whole ' \
                       'run by the reported file path and the 1-based location ' \
                       'fields (start_line, start_column, last_line, last_column, ' \
                       'length), then keep the first budget entries. The order ' \
                       'is therefore independent of parallel completion and of ' \
                       'the command-line file order; within each file the ' \
                       'runner\'s original location ordering is preserved. ' \
                       'per_cop.total minus per_cop.shown is the hidden count.'

      SELECTION_ORDER = %w[
        path location.start_line location.start_column
        location.last_line location.last_column location.length
      ].freeze

      attr_reader :output_hash

      def initialize(output, options = {})
        super
        @output_hash = { metadata: metadata_hash, files: [], summary: { offense_count: 0 } }
        @problems = {}
        @budget = JSONDisplayBudget.coerce(options[:json_display_budget] ||
                                          options[:json_max_offenses_per_cop])
        @budget_records = []
      end

      def started(target_files)
        output_hash[:summary][:target_file_count] = target_files.count
      end

      def file_problems(file, errors, warnings)
        @problems[file] = hash_for_problems(file, errors, warnings)
      end

      def file_finished(file, offenses)
        entry = hash_for_file(file, offenses)
        problems = @problems.delete(file)
        entry.merge!(problems) if problems

        output_hash[:files] << entry
        output_hash[:summary][:offense_count] += offenses.count
        @budget_records << { entry: entry, offenses: offenses } if budget?
      end

      def finished(inspected_files) # rubocop:disable Metrics/AbcSize
        output_hash[:summary][:inspected_file_count] = inspected_files.count
        apply_display_budget! if budget?
        output_hash[:summary].merge!(problem_counts(output_hash[:files]))
        output_hash[:summary][:scan_complete] = scan_complete?(inspected_files)
        output.write output_hash.to_json
      end

      def budget?
        !@budget.nil?
      end

      # Applies the per-cop budgets once the whole run has reported, so the
      # choice is global per cop rather than per file completion. The file
      # entries keep their original path and location ordering; only the
      # offense arrays are narrowed to the selected prefix.
      def apply_display_budget! # rubocop:disable Metrics/AbcSize
        candidates = build_budget_candidates
        result = @budget.select(candidates)
        rebuild_budget_entries!(result[:selected])

        per_cop = result[:per_cop].sort.to_h
        shown_count = per_cop.sum { |_cop, stats| stats[:shown] }
        unshown_count = per_cop.sum { |_cop, stats| stats[:unshown] }

        output_hash[:summary][:displayed_offense_count] = shown_count
        output_hash[:summary][:unshown_offense_count] = unshown_count
        output_hash[:display] = budget_display_hash(per_cop, shown_count, unshown_count)
      end

      def rebuild_budget_entries!(selected)
        @budget_records.each_with_index do |record, record_index|
          entry = record[:entry]
          offenses = record[:offenses]
          entry[:offenses] = offenses.each_with_index.filter_map do |offense, offense_index|
            hash_for_offense(offense) if selected.include?([record_index, offense_index])
          end
        end
      end

      def budget_display_hash(per_cop, shown_count, unshown_count)
        {
          enabled: true,
          mode: 'per_cop_budget',
          selection_order: SELECTION_ORDER,
          selection_rule: SELECTION_RULE,
          budgets: @budget.to_h,
          shown_offense_count: shown_count,
          unshown_offense_count: unshown_count,
          per_cop: per_cop
        }
      end

      def build_budget_candidates
        candidates = []
        @budget_records.each_with_index do |record, record_index|
          path = record[:entry][:path]
          record[:offenses].each_with_index do |offense, offense_index|
            candidates << JSONDisplayBudget::Candidate.new(
              id: [record_index, offense_index],
              cop: offense.cop_name,
              order_key: JSONDisplayBudget.order_key(path, offense)
            )
          end
        end
        candidates
      end

      # The scan is complete only when every target file was reported and none
      # of them failed to parse or hit a cop error. A parse error is reported
      # as a `Lint/Syntax` offense (the file's AST is unavailable), while a
      # budget only narrows embedded entries: the two situations stay
      # distinguishable to machine consumers.
      def scan_complete?(inspected_files)
        return false if output_hash[:summary][:target_file_count] != inspected_files.count
        return false if scan_has_parse_error?
        return false if output_hash[:files].any? { |file| file[:errors]&.any? }

        true
      end

      def scan_has_parse_error?
        offense_lists = if budget?
                          @budget_records.map { |record| record[:offenses] }
                        else
                          output_hash[:files].map { |file| file[:offenses] }
                        end

        offense_lists.any? do |offenses|
          offenses.any? { |offense| parse_error_offense?(offense) }
        end
      end

      def parse_error_offense?(offense)
        if offense.is_a?(Hash)
          offense[:cop_name] == 'Lint/Syntax'
        else
          offense.cop_name == 'Lint/Syntax'
        end
      end

      def metadata_hash
        {
          rubocop_version: RuboCop::Version::STRING,
          ruby_engine:     RUBY_ENGINE,
          ruby_version:    RUBY_VERSION,
          ruby_patchlevel: RUBY_PATCHLEVEL.to_s,
          ruby_platform:   RUBY_PLATFORM
        }
      end

      def hash_for_file(file, offenses)
        {
          path:     smart_path(file),
          offenses: offenses.map { |o| hash_for_offense(o) }
        }
      end

      # A cop that crashes fails once per node it visits, so messages that
      # differ only in their line and column are listed once, at the first place
      # they happened. They name the file the way its entry does. The keys are
      # absent when there's nothing to report, which keeps them additive for
      # existing consumers.
      def hash_for_problems(file, errors, warnings)
        return {} if errors.empty? && warnings.empty?

        path = smart_path(file)
        location = /#{Regexp.escape(File.expand_path(file))}((?::\d+)*)/

        { errors: errors, warnings: warnings }.filter_map do |key, messages|
          next if messages.empty?

          messages = messages.uniq { |message| message.gsub(location, '') }
          [key, messages.map { |message| message.gsub(location) { path + Regexp.last_match(1) } }]
        end.to_h
      end

      def problem_counts(files)
        {
          error_count: files.sum { |f| f[:errors]&.size.to_i },
          warning_count: files.sum { |f| f[:warnings]&.size.to_i }
        }.reject { |_, count| count.zero? }
      end

      def hash_for_offense(offense)
        hash = {
          severity:    offense.severity.name,
          message:     offense.message,
          cop_name:    offense.cop_name,
          corrected:   offense.corrected?,
          correctable: offense.correctable?,
          location:    hash_for_location(offense)
        }

        # Suppressed offenses appear only under `--display-suppressed`, so
        # these keys are additive for existing consumers.
        if offense.disabled?
          hash[:suppressed] = true
          hash[:justification] = offense.justification
        end

        # The edits autocorrection would make, so a consumer can apply or review
        # them without running autocorrection itself. Additive, and absent when
        # the offense has no correction.
        hash[:correction] = correction_for(offense) unless offense.corrections.empty?

        hash
      end

      def correction_for(offense)
        { safe: offense.correction_safe, edits: edits_for(offense) }
      end

      def edits_for(offense)
        buffer = offense.location.source_buffer

        offense.corrections.map do |correction|
          # Built as a range so the columns follow the same 1-based convention
          # as `hash_for_location`, end-exclusive column included.
          range = ::Parser::Source::Range.new(buffer, correction.begin_pos, correction.end_pos)

          hash_for_edit_range(range).merge!(
            begin_pos: correction.begin_pos,
            end_pos: correction.end_pos,
            replacement: correction.replacement
          )
        end
      end

      def hash_for_edit_range(range)
        {
          start_line: range.line,
          start_column: range.column + 1,
          last_line: range.last_line,
          last_column: range.last_column.zero? ? 1 : range.last_column
        }
      end

      def hash_for_location(offense)
        {
          start_line:   offense.line,
          start_column: offense.real_column,
          last_line:    offense.last_line,
          last_column:  offense.real_last_column,
          length:       offense.location.length,
          # `line` and `column` exist for compatibility.
          # Use `start_line` and `start_column` instead.
          line:         offense.line,
          column:       offense.real_column
        }
      end
    end
  end
end
