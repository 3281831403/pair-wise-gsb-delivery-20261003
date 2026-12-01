module StrongMigrations
  module SafeMethods
    def safe_by_default_method?(method)
      StrongMigrations.safe_by_default && !version_safe? && [:add_index, :add_belongs_to, :add_reference, :remove_index, :add_foreign_key, :add_check_constraint, :change_column_null].include?(method)
    end

    def safe_add_index(*args, **options)
      disable_transaction
      @migration.add_index(*args, **options.merge(algorithm: :concurrently))
    end

    def safe_remove_index(*args, **options)
      disable_transaction
      @migration.remove_index(*args, **options.merge(algorithm: :concurrently))
    end

    def safe_add_reference(table, reference, *args, **options)
      @migration.reversible do |dir|
        dir.up do
          disable_transaction
          foreign_key = options.delete(:foreign_key)
          @migration.add_reference(table, reference, *args, **options)
          if foreign_key
            # same as Active Record
            name =
              if foreign_key.is_a?(Hash) && foreign_key[:to_table]
                foreign_key[:to_table]
              else
                (ActiveRecord::Base.pluralize_table_names ? reference.to_s.pluralize : reference).to_sym
              end

            foreign_key_opts = foreign_key.is_a?(Hash) ? foreign_key.except(:to_table) : {}
            if reference
              @migration.add_foreign_key(table, name, column: "#{reference}_id", **foreign_key_opts)
            else
              @migration.add_foreign_key(table, name, **foreign_key_opts)
            end
          end
        end
        dir.down do
          @migration.remove_reference(table, reference)
        end
      end
    end

    def safe_add_foreign_key(from_table, to_table, *args, **options)
      @migration.reversible do |dir|
        dir.up do
          requested = foreign_key_definition(from_table, to_table, options)
          existing = connection.foreign_keys(from_table).find { |fk| fk.name.to_s == requested[:name] }

          if existing
            actual = foreign_key_definition_for(existing)
            differences = foreign_key_differences(requested, actual)

            if differences.any?
              raise_foreign_key_conflict(from_table, requested, differences)
            end

            unless existing.options.fetch(:validate, true)
              disable_transaction
              @migration.validate_foreign_key(from_table, existing.to_table, name: existing.name)
            end
          else
            @migration.add_foreign_key(from_table, to_table, *args, **options.merge(validate: false))
            disable_transaction
            @migration.validate_foreign_key(from_table, to_table, **options.slice(:column, :name))
          end
        end
        dir.down do
          @migration.remove_foreign_key(from_table, to_table, **options.slice(:column, :name))
        end
      end
    end

    def safe_add_check_constraint(table, expression, *args, add_options, validate_options)
      @migration.reversible do |dir|
        dir.up do
          # only skip invalid constraints
          unless connection.check_constraints(table).any? { |c| c.options[:name] == validate_options[:name] && !c.options[:validate] }
            @migration.add_check_constraint(table, expression, *args, **add_options)
          end
          disable_transaction
          @migration.validate_check_constraint(table, **validate_options)
        end
        dir.down do
          @migration.remove_check_constraint(table, expression, **add_options.except(:validate))
        end
      end
    end

    def safe_change_column_null(add_args, validate_args, change_args, remove_args, table, column, default, constraints)
      @migration.reversible do |dir|
        dir.up do
          unless default.nil?
            # TODO search for parent model if needed
            if connection.pool != ActiveRecord::Base.connection_pool
              raise_error :change_column_null,
                code: backfill_code(table, column, default)
            end

            model =
              Class.new(ActiveRecord::Base) do
                self.table_name = table

                def self.to_s
                  "Backfill"
                end
              end

            update_sql =
              model.connection_pool.with_connection do |c|
                quoted_column = c.quote_column_name(column)
                quoted_default = c.quote_default_expression(default, c.send(:column_for, table, column))
                "#{quoted_column} = #{quoted_default}"
              end

            @migration.say("Backfilling default")
            disable_transaction
            model.unscoped.in_batches(of: 10000) do |relation|
              relation.where(column => nil).update_all(update_sql)
              sleep(0.01)
            end
          end

          add_options = add_args.extract_options!
          validate_options = validate_args.extract_options!
          remove_options = remove_args.extract_options!

          # only skip invalid constraints
          unless constraints.any? { |c| c.options[:name] == validate_options[:name] && !c.options[:validate] }
            @migration.add_check_constraint(*add_args, **add_options)
          end
          disable_transaction

          connection.begin_db_transaction
          @migration.validate_check_constraint(*validate_args, **validate_options)
          @migration.change_column_null(*change_args)
          @migration.remove_check_constraint(*remove_args, **remove_options)
          connection.commit_db_transaction
        end
        dir.down do
          down_args = change_args.dup
          down_args[2] = true
          @migration.change_column_null(*down_args)
        end
      end
    end

    # hard to commit at right time when reverting
    # so just commit at start
    def disable_transaction
      if in_transaction? && !transaction_disabled
        connection.commit_db_transaction
        self.transaction_disabled = true
      end
    end

    def in_transaction?
      connection.open_transactions > 0
    end

    private

    def foreign_key_definition(from_table, to_table, options)
      options = connection.send(:foreign_key_options, from_table, to_table, options)

      {
        name: options[:name].to_s,
        to_table: foreign_key_table_name(to_table),
        column: Array(options[:column]).map(&:to_s),
        primary_key: Array(options[:primary_key] || "id").map(&:to_s),
        on_delete: normalize_foreign_key_action(options[:on_delete]),
        on_update: normalize_foreign_key_action(options[:on_update]),
        deferrable: normalize_foreign_key_deferrable(options[:deferrable])
      }
    end

    def foreign_key_definition_for(foreign_key)
      {
        name: foreign_key.name.to_s,
        to_table: foreign_key.to_table.to_s,
        column: Array(foreign_key.column).map(&:to_s),
        primary_key: Array(foreign_key.primary_key).map(&:to_s),
        on_delete: normalize_foreign_key_action(foreign_key.on_delete),
        on_update: normalize_foreign_key_action(foreign_key.on_update),
        deferrable: normalize_foreign_key_deferrable(foreign_key.deferrable)
      }
    end

    def foreign_key_table_name(table)
      name = connection.select_value("SELECT #{connection.quote_table_name(table.to_s)}::regclass::text").to_s
      ActiveRecord::ConnectionAdapters::PostgreSQL::Utils.extract_schema_qualified_name(name).to_s
    rescue ActiveRecord::StatementInvalid
      table.to_s
    end

    def normalize_foreign_key_action(action)
      case action&.to_sym
      when nil, :no_action
        nil
      when :nullify, :set_null
        :nullify
      when :set_default
        :set_default
      else
        action.to_sym
      end
    end

    def normalize_foreign_key_deferrable(deferrable)
      case deferrable
      when true
        :immediate
      when false, nil
        nil
      else
        deferrable.to_sym
      end
    end

    def foreign_key_differences(requested, actual)
      [:to_table, :column, :primary_key, :on_delete, :on_update, :deferrable].filter_map do |key|
        [key, requested[key], actual[key]] unless requested[key] == actual[key]
      end
    end

    def raise_foreign_key_conflict(from_table, requested, differences)
      details = differences.map do |key, expected, found|
        "  #{key}: expected #{expected.inspect}, found #{found.inspect}"
      end

      @migration.stop!(
        "Foreign key #{requested[:name].inspect} on table #{from_table.to_s.inspect} already exists with a different definition.\n\n" \
        "#{details.join("\n")}\n\n" \
        "The existing constraint was left in place. Resolve the difference in a separate migration instead of dropping and re-adding it.",
        header: "Foreign key conflict"
      )
    end
  end
end
