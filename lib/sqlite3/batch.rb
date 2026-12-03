# frozen_string_literal: true

require "sqlite3/errors"

module SQLite3
  # The result of executing one statement in Database#execute_batch_with_params.
  class BatchStatementResult
    # The zero-based position of the statement in the batch.
    attr_reader :index

    # The SQLite-recognized SQL text for this statement.
    attr_reader :sql

    # The bind parameters supplied for this statement.
    attr_reader :bind_params

    # The first row returned by Statement#step, or +nil+ when the statement
    # returned no row.
    attr_reader :result
    alias_method :value, :result

    # All rows returned by the statement. Statements that do not return rows
    # have an empty array.
    attr_reader :rows

    # The value of Database#changes after the statement completed.
    attr_reader :changes

    def initialize(index:, sql:, bind_params:, result:, rows:, changes:)
      @index = index
      @sql = sql
      @bind_params = bind_params
      @result = result
      @rows = rows
      @changes = changes
    end

    # The one-based position of the statement in the batch.
    def statement_number
      index + 1
    end

    def to_h
      {
        index: index,
        statement_number: statement_number,
        sql: sql,
        bind_params: bind_params,
        result: result,
        rows: rows,
        changes: changes
      }
    end
  end

  # The successful result of Database#execute_batch_with_params.
  class BatchResult
    include Enumerable

    # The BatchStatementResult for each executed statement.
    attr_reader :results
    alias_method :statement_results, :results

    # One of +:committed+, +:released+, or +:rolled_back+.
    #
    # +:committed+ means the batch opened its own transaction and committed it.
    # +:released+ means the batch ran inside a caller-owned transaction and
    # released its savepoint without committing the caller's transaction.
    attr_reader :status

    def initialize(results:, status:)
      @results = results.freeze
      @status = status
    end

    def committed?
      status == :committed
    end

    def released?
      status == :released
    end

    def rolled_back?
      status == :rolled_back
    end

    def each(&block)
      results.each(&block)
    end

    def [](index)
      results[index]
    end

    def size
      results.size
    end
    alias_method :length, :size

    def success?
      true
    end

    def values
      results.map(&:result)
    end

    # The first row returned by the last statement, matching the return value
    # of Database#execute_batch for the last statement.
    def last_result
      results.last&.result
    end

    def to_h
      {
        status: status,
        committed: committed?,
        results: results.map(&:to_h)
      }
    end
  end

  # Raised when a statement or bind parameter fails in
  # Database#execute_batch_with_params.
  class BatchError < Exception
    # The zero-based position of the failing statement. This is +nil+ when
    # the failure is not associated with a statement.
    attr_reader :statement_index

    # The one-based SQLite bind parameter position that failed, or +nil+.
    attr_reader :parameter_index

    # The bind parameters supplied for the failing statement, when available.
    attr_reader :bind_params

    # The result of statements that completed before the failure. Their work
    # has been rolled back.
    attr_reader :results

    # The underlying exception raised by SQLite or Ruby, when there is one.
    attr_reader :original_error
    alias_method :error, :original_error

    def initialize(message, statement_index: nil, parameter_index: nil, sql: nil, bind_params: nil, results: [], original_error: nil)
      super(message)
      @statement_index = statement_index
      @parameter_index = parameter_index
      @statement_sql = sql
      @bind_params = bind_params
      @results = results.freeze
      @original_error = original_error
    end

    alias_method :index, :statement_index
    alias_method :statement_offset, :statement_index
    alias_method :failed_statement_index, :statement_index

    # The SQLite-recognized SQL for the failing statement, when available.
    def sql
      @statement_sql
    end

    alias_method :statement_sql, :sql

    # The one-based position of the failing statement.
    def statement_number
      statement_index && statement_index + 1
    end
    alias_method :statement_position, :statement_number

    alias_method :parameter_position, :parameter_index
    alias_method :bind_position, :parameter_index
    alias_method :failed_parameter_index, :parameter_index
    alias_method :partial_results, :results

    def statement
      sql
    end

    def parameter_offset
      parameter_index && parameter_index - 1
    end

    def status
      :rolled_back
    end

    def rolled_back?
      true
    end

    def released?
      false
    end

    def success?
      false
    end

    def committed?
      false
    end

    def size
      results.size
    end

    def last_result
      results.last&.result
    end

    def to_h
      {
        statement_index: statement_index,
        statement_number: statement_number,
        parameter_index: parameter_index,
        sql: sql,
        bind_params: bind_params,
        results: results.map(&:to_h),
        error: original_error&.message
      }
    end
  end
end
