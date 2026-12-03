require "sqlite3/errors"
require "sqlite3/resultset"

class String
  def to_blob
    SQLite3::Blob.new(self)
  end
end

module SQLite3
  # A statement represents a prepared-but-unexecuted SQL query. It will rarely
  # (if ever) be instantiated directly by a client, and is most often obtained
  # via the Database#prepare method.
  class Statement
    include Enumerable

    # This is any text that followed the first valid SQL statement in the text
    # with which the statement was initialized. If there was no trailing text,
    # this will be the empty string.
    attr_reader :remainder

    # call-seq: SQLite3::Statement.new(db, sql)
    #
    # Create a new statement attached to the given Database instance, and which
    # encapsulates the given SQL text. If the text contains more than one
    # statement (i.e., separated by semicolons), then the #remainder property
    # will be set to the trailing text.
    def initialize(db, sql)
      raise ArgumentError, "prepare called on a closed database" if db.closed?

      sql = sql.encode(Encoding::UTF_8) if sql && sql.encoding != Encoding::UTF_8

      @connection = db
      @columns = nil
      @types = nil
      @active_result = nil
      @remainder = prepare db, sql
    end

    # Binds the given variables to the corresponding placeholders in the SQL
    # text.
    #
    # See Database#execute for a description of the valid placeholder
    # syntaxes.
    #
    # Type mapping from Ruby to SQLite3:
    # - +nil+                            → NULL
    # - Integer                          → INTEGER (or REAL when outside the signed int64 range)
    # - Float                            → REAL
    # - SQLite3::Blob                    → BLOB
    # - String with Encoding::ASCII_8BIT
    #   (a.k.a. BINARY)                  → BLOB
    # - String with Encoding::UTF_16LE
    #   or Encoding::UTF_16BE            → TEXT (bound as UTF-16)
    # - String (all other encodings)     → TEXT (re-encoded to UTF-8 if needed)
    # - Any other type                   → raises RuntimeError
    #
    # Note: a String with Encoding::ASCII_8BIT (BINARY) is always bound as a
    # BLOB, even when its bytes are all valid ASCII. If you want such a string
    # compared or stored as TEXT, re-encode it before binding:
    #
    #   stmt.bind_params(my_binary_str.encode(Encoding::UTF_8))
    #
    # Example:
    #
    #   stmt = db.prepare( "select * from table where a=? and b=?" )
    #   stmt.bind_params( 15, "hello" )
    #
    # The values that this method binds stay bound when you execute or reset
    # the statement. To change a value, bind a new value to the same
    # parameter. To clear all values, call #clear_bindings!.
    #
    # See also #execute, #bind_param, Statement#bind_param, and
    # Statement#bind_params.
    def bind_params(*bind_vars)
      index = 1
      bind_vars.flatten.each do |var|
        if Hash === var
          var.each { |key, val| bind_param key, val }
        else
          bind_param index, var
          index += 1
        end
      end
    end

    # Execute the statement. This creates a new ResultSet object for the
    # statement's virtual machine. If a block was given, the new ResultSet will
    # be yielded to it; otherwise, the ResultSet will be returned.
    #
    # This method binds each argument to the statement with #bind_params. The
    # values stay bound after this method returns. If a later call to #execute
    # does not give a value for a parameter, the statement uses the value from
    # the earlier call. To set all parameters to NULL before you execute the
    # statement again, call #clear_bindings!:
    #
    #   stmt = db.prepare( "select :a, :b" )
    #   stmt.execute( a: 1, b: 2 ).to_a  # => [[1, 2]]
    #   stmt.execute( a: 3 ).to_a        # => [[3, 2]]
    #   stmt.clear_bindings!
    #   stmt.execute( a: 3 ).to_a        # => [[3, nil]]
    #
    # Example:
    #
    #   stmt = db.prepare( "select * from table" )
    #   stmt.execute do |result|
    #     ...
    #   end
    #
    # See also #bind_params, #execute!, #clear_bindings!.
    def execute(*bind_vars, &block)
      if active_result?
        return execute_parallel(*bind_vars, &block)
      end

      reset! if active? || done?

      bind_params(*bind_vars) unless bind_vars.empty?
      results = @connection.build_result_set self

      step if column_count == 0
      @active_result = results

      yield results if block
      results
    end

    # Execute the statement on an independent SQLite virtual machine.
    #
    # Unlike #execute, this never resets or rebinds the statement's own virtual
    # machine. Each call prepares a separate statement, so a result set can
    # remain open and keep its own bindings and cursor position while another
    # result set from the same SQL is read. The result sets can be advanced
    # independently and are not materialized up front.
    #
    # #execute uses this automatically when it would otherwise have to reset a
    # statement that still has an active result set. Ordinary calls that only
    # use one result set at a time continue to use the already-prepared
    # statement without an additional prepare.
    #
    # The returned ResultSet owns the independent statement. Closing it closes
    # only that result set, and the values bound by this call do not change the
    # bindings of the statement or other active result sets.
    def execute_parallel(*bind_vars)
      statement = Statement.new(@connection, sql)

      begin
        statement.bind_params(*bind_vars) unless bind_vars.empty?
        results = @connection.build_result_set statement

        statement.step if statement.column_count == 0
      rescue Exception # rubocop:disable Lint/RescueException
        statement.close unless statement.closed?
        raise
      end

      if block_given?
        begin
          yield results
        rescue Exception # rubocop:disable Lint/RescueException
          results.close unless results.closed?
          raise
        end
      end

      results
    end

    # Execute the statement. If no block was given, this returns an array of
    # rows returned by executing the statement. Otherwise, each row will be
    # yielded to the block.
    #
    # This method binds each argument to the statement with #bind_params. The
    # values stay bound after this method returns. For more information, see
    # #execute.
    #
    # Example:
    #
    #   stmt = db.prepare( "select * from table" )
    #   stmt.execute! do |row|
    #     ...
    #   end
    #
    # See also #bind_params, #execute.
    def execute!(*bind_vars, &block)
      result = execute(*bind_vars)
      return result.to_a unless block

      result.each(&block)
      self
    end

    # Returns true if the statement is currently active, meaning it has an
    # open result set.
    def active?
      !done?
    end

    # Return a frozen array of the column names for this statement, as frozen
    # UTF-8 strings. Note that this may execute the statement in order to
    # obtain the metadata; this makes it a (potentially) expensive operation.
    def columns
      get_metadata unless @columns
      @columns
    end

    def each
      loop do
        val = step
        break self if done?
        yield val
      end
    end

    # Return a frozen array of the declared types of the columns in this
    # statement, as frozen UTF-8 strings with ASCII letters downcased. A column
    # with no declared type, such as an expression, has a +nil+ type. Note that
    # this may execute the statement in order to obtain the metadata; this makes
    # it a (potentially) expensive operation.
    def types
      must_be_open!
      get_metadata unless @types
      @types
    end

    # Performs a sanity check to ensure that the statement is not
    # closed. If it is, an exception is raised.
    def must_be_open! # :nodoc:
      if closed?
        raise SQLite3::Exception, "cannot use a closed statement"
      end
    end

    # Returns a Hash containing information about the statement.
    # The contents of the hash are implementation specific and may change in
    # the future without notice. The hash includes information about internal
    # statistics about the statement such as:
    #   - +fullscan_steps+: the number of times that SQLite has stepped forward
    # in a table as part of a full table scan
    #   - +sorts+: the number of sort operations that have occurred
    #   - +autoindexes+: the number of rows inserted into transient indices
    # that were created automatically in order to help joins run faster
    #   - +vm_steps+: the number of virtual machine operations executed by the
    # prepared statement
    #   - +reprepares+: the number of times that the prepare statement has been
    # automatically regenerated due to schema changes or changes to bound
    # parameters that might affect the query plan
    #   - +runs+: the number of times that the prepared statement has been run
    #   - +filter_misses+: the number of times that the Bloom filter returned
    # a find, and thus the join step had to be processed as normal
    #   - +filter_hits+: the number of times that a join step was bypassed
    # because a Bloom filter returned not-found
    def stat key = nil
      if key
        stat_for(key)
      else
        stats_as_hash
      end
    end

    private

    def active_result?
      @active_result && !@active_result.closed? && !@active_result.eof?
    end

    # A convenience method for obtaining the metadata about the query. Note
    # that this will actually execute the SQL, which means it can be a
    # (potentially) expensive operation.
    def get_metadata
      @columns = Array.new(column_count) do |column|
        column_name column
      end.freeze
      @types = Array.new(column_count) do |column|
        column_decltype_downcased(column)
      end.freeze
    end
  end
end
