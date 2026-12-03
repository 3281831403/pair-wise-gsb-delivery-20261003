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
    def execute(*bind_vars)
      reset! if active? || done?

      bind_params(*bind_vars) unless bind_vars.empty?
      results = @connection.build_result_set self

      step if column_count == 0

      yield results if block_given?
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
      execute(*bind_vars)
      block ? each(&block) : to_a
    end

    # Sets a template of bind parameter values for use with
    # #execute_with_template. Accepts the same argument forms as
    # #bind_params (positional values and/or hashes keyed by parameter name
    # or 1-based index).
    #
    # Unlike #bind_params, the template is not bound to the statement
    # immediately. Instead, the values are stored and applied on each call to
    # #execute_with_template, so temporary overrides given to one call never
    # leak into the next. The template itself is unaffected by #reset!,
    # #clear_bindings!, or any execution, and stays in effect until it is
    # replaced by another call to #bind_template or removed with
    # #clear_bind_template!.
    #
    # All keys are validated when the template is set: an unknown parameter
    # name or an out-of-range position raises SQLite3::Exception. If the same
    # underlying parameter is given both by name and by position, the values
    # must be equal (==); equal values are accepted, conflicting values raise
    # ArgumentError.
    #
    # Example:
    #
    #   stmt = db.prepare( "select :a, :b" )
    #   stmt.bind_template( a: 3 )
    #   stmt.execute_with_template!( a: 4, b: nil ) # => [[4, nil]]
    #   stmt.execute_with_template!( b: 7 )         # => [[3, 7]]
    #
    # See also #execute_with_template, #clear_bind_template!.
    def bind_template(*bind_vars)
      @bind_template = resolve_bind_vars(bind_vars).freeze
      self
    end

    # Removes the bind parameter template previously set with #bind_template.
    def clear_bind_template!
      @bind_template = nil
      self
    end

    # Execute the statement with the template set by #bind_template plus any
    # per-call overrides. This is a separate entry point from #execute: it
    # never reuses values left bound by earlier executions, so a parameter
    # that is not given in this call falls back to the template value (or
    # NULL when the template has no value for it), never to a value from a
    # previous call. Overrides given here apply only to this call; the
    # template itself is left intact for the next call. Pass +nil+ for a
    # parameter to bind NULL for this call only.
    #
    # Overrides are validated before the statement is touched: an unknown
    # parameter name or an out-of-range position raises SQLite3::Exception
    # and the statement is left unexecuted. If the same underlying parameter
    # is given both by name and by position, the values must be equal (==);
    # equal values are accepted, conflicting values raise ArgumentError.
    #
    # Example:
    #
    #   stmt = db.prepare( "select :a, :b" )
    #   stmt.bind_template( a: 3 )
    #   stmt.execute_with_template( a: 4, b: nil ).to_a # => [[4, nil]]
    #   stmt.execute_with_template( b: 7 ).to_a         # => [[3, 7]]
    #
    # See also #bind_template, #execute.
    def execute_with_template(*bind_vars)
      overrides = resolve_bind_vars(bind_vars)

      reset! if active? || done?
      clear_bindings!
      @bind_template&.each { |index, value| bind_param(index, value) }
      overrides.each { |index, value| bind_param(index, value) }

      results = @connection.build_result_set self

      step if column_count == 0

      yield results if block_given?
      results
    end

    # Execute the statement like #execute_with_template. If no block was
    # given, this returns an array of rows returned by executing the
    # statement. Otherwise, each row will be yielded to the block.
    #
    # See also #execute_with_template, #execute!.
    def execute_with_template!(*bind_vars, &block)
      execute_with_template(*bind_vars)
      block ? each(&block) : to_a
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

    # Normalizes the argument forms accepted by #bind_params into a Hash of
    # 1-based parameter index => value, validating that every key refers to
    # an actual parameter of this statement. Used by #bind_template and
    # #execute_with_template.
    def resolve_bind_vars(bind_vars) # :nodoc:
      resolved = {}
      position = 1
      bind_vars.flatten.each do |var|
        if Hash === var
          var.each do |key, value|
            index = Integer === key ? key : bind_parameter_index(key)
            if index.nil? || index < 1 || index > bind_parameter_count
              raise SQLite3::Exception, "no such bind parameter: #{key.inspect}"
            end
            check_template_value(resolved, index, value)
          end
        else
          if position > bind_parameter_count
            raise SQLite3::Exception, "no such bind parameter: #{position}"
          end
          check_template_value(resolved, position, var)
          position += 1
        end
      end
      resolved
    end

    def check_template_value(resolved, index, value) # :nodoc:
      if resolved.key?(index)
        unless resolved[index] == value
          raise ArgumentError, "conflicting values for bind parameter #{index}"
        end
      else
        resolved[index] = value
      end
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
