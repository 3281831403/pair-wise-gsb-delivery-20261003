module PgSlice
  class CLI
    desc "fill TABLE", "Fill the partitions in batches"
    option :batch_size, type: :numeric, default: 10000, desc: "Batch size"
    option :swapped, type: :boolean, default: false, desc: "Use swapped table"
    option :source_table, desc: "Source table"
    option :dest_table, desc: "Destination table"
    option :start, type: :numeric, desc: "Primary key to start"
    option :resume, type: :string, desc: "Composite resume key, e.g. tenant_id,record_id"
    option :progress, type: :boolean, default: false, desc: "Print fill progress as JSON"
    option :where, desc: "Conditions to filter"
    option :sleep, type: :numeric, default: 0, desc: "Seconds to sleep between batches"
    def fill(table)
      batch_size = options[:batch_size]
      if !batch_size.is_a?(Integer) || batch_size < 1
        abort "Batch size must be a positive integer"
      end

      if options[:sleep] < 0
        abort "Sleep cannot be negative"
      end

      table = create_table(table)
      source_table = create_table(options[:source_table]) if options[:source_table]
      dest_table = create_table(options[:dest_table]) if options[:dest_table]

      if options[:swapped]
        source_table ||= table.retired_table
        dest_table ||= table
      else
        source_table ||= table
        dest_table ||= table.intermediate_table
      end

      assert_table(source_table)
      assert_table(dest_table)

      period, field, cast, _, declarative, _ = dest_table.fetch_settings(table.trigger_name)

      if period
        name_format = self.name_format(period)

        partitions = dest_table.partitions
        if partitions.any?
          starting_time = partition_date(partitions.first, name_format)
          ending_time = advance_date(partition_date(partitions.last, name_format), period, 1)
        end
      end

      schema_table = period && declarative ? partitions.last : table
      abort "No partitions to fill" unless schema_table

      primary_key = schema_table.primary_key
      abort "No primary key" unless primary_key.any?

      conditions = PgSlice::Fill::Conditions.new(
        time_field: starting_time ? field : nil,
        time_cast: cast,
        starting_time: starting_time,
        ending_time: ending_time,
        where: options[:where]
      )

      executor = PgSlice::Fill::Executor.new(self)
      columns = source_table.columns
      common = {
        source: source_table,
        dest: dest_table,
        columns: columns,
        primary_key: primary_key,
        conditions: conditions,
        batch_size: batch_size,
        sleep_time: options[:sleep],
        executor: executor
      }

      progress =
        if primary_key.length == 1
          numeric_fill_plan(common)
        else
          composite_fill_plan(common)
        end

      log_sql progress.marker if progress.marker && !options[:dry_run]
      log_sql progress.to_json if options[:progress]
    end

    private

    def numeric_fill_plan(common)
      begin
        PgSlice::Fill::NumericPlan.new(
          **common,
          start_id: options[:start],
          swapped: options[:swapped]
        ).run
      rescue PG::UndefinedFunction
        abort "Only numeric primary keys are supported"
      end
    end

    def composite_fill_plan(common)
      abort "--start only supports numeric primary keys" if options[:start]

      resume_key =
        if options[:resume]
          parts = options[:resume].split(",").map(&:strip)
          abort "Resume key must have #{common[:primary_key].length} parts" unless parts.length == common[:primary_key].length
          PgSlice::Fill::Key.new(parts)
        end

      PgSlice::Fill::CompositePlan.new(**common, resume_key: resume_key).run
    end
  end
end
