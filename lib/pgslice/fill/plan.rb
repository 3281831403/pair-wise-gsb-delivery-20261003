module PgSlice
  module Fill
    class Plan
      attr_reader :source, :dest, :columns, :primary_key, :conditions,
        :batch_size, :sleep_time, :executor, :progress

      def initialize(source:, dest:, columns:, primary_key:, conditions:,
        batch_size:, sleep_time:, executor:, resume_key: nil)
        @source = source
        @dest = dest
        @columns = Array(columns)
        @primary_key = Array(primary_key)
        @conditions = conditions
        @batch_size = batch_size
        @sleep_time = sleep_time
        @executor = executor
        @resume_key = resume_key && Key.cast(resume_key)
      end

      def composite?
        primary_key.length > 1
      end

      protected

      attr_reader :resume_key

      def condition_fragments
        conditions.parts(executor.method(:quote_ident), executor.method(:sql_date))
      end

      def key_columns
        "(#{primary_key.map { |c| executor.quote_ident(c) }.join(", ")})"
      end
    end
  end
end
