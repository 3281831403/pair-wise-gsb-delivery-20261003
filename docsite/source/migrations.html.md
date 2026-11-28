---
chapter: SQL Adapter
title: Migrations
---

The SQL adapter uses Sequel migration API exposed by SQL gateways. You can either
use the built-in rake tasks, or handle migrations manually.

## Migration Rake Tasks

To load migration tasks simply require them and provide `db:setup` task which
sets up ROM.

``` ruby
# your rakefile

require 'rom/sql/rake_task'

namespace :db do
  task :setup do
    # your ROM setup code
    # Usually something like this:
    # ROM::SQL::RakeSupport.env = ROM.container(...)
  end
end
```

The following tasks are available:

* `rake db:create_migration[create_users]` - create migration file under
  `db/migrate`
* `rake db:migrate` - runs migrations located in `db/migrate`
* `rake db:clean` - removes all tables
* `rake db:reset` - removes all tables and re-runs migrations

With the help of the `migration_options` you can apply certain customizations:

``` ruby
# your rakefile

require 'rom/sql/rake_task'

namespace :db do
  task :setup do
    # ROM::SQL::RakeSupport.env = ROM.container(...)
    ROM::SQL::RakeSupport.migration_options = {
      table: :custom_table, # defaults to :schema_migrations,
      column :custom_column, # defaults to :filename
    }
  end
end
```

### File-based migrations

Migrations created with a command such as `rake db:create_migration[create_users]` will be placed at under the `db/migrate` folder at the root of your project.

These migrations should follow this syntax:

```ruby
ROM::SQL.migration do
  change do
    create_table :users do
      primary_key :id
      column :name, String, null: false
    end
  end
end
```

Filenames for migrations begin with the datestamp following this convention `date +%Y%m%d%H%M%S`. That is: 4 digits for the year, followed by 2 digits for the month, day, hour, minute and second the migration was created. This provides an order to the migrations so you can migrate and build your database up piece-by-piece in the same order every time.

### Using Gateway Migration Interface

You can also use migrations by using a gateway's interface:

``` ruby
rom = ROM.container(:sql, 'postgres://localhost/rom')

gateway = rom.gateways[:default]

migration = gateway.migration do
  change do
    create_table :users do
      primary_key :id
      column :name, String, null: false
    end
  end
end

migration.apply(gateway.connection, :up)
```

### Dialect-scoped steps

A migration can keep ordinary steps shared across every database while
declaring additional steps that only apply to specific dialects. Plain
`up`/`down`/`change` blocks behave exactly like Sequel migrations and run on
every connection; a `dialect` block restricts its paired up/down actions to
the listed database types.

```ruby
ROM::SQL.migration do
  # shared by every dialect
  change do
    create_table :users do
      primary_key :id
      column :name, String
    end
  end

  # only runs on PostgreSQL and SQLite
  dialect(:postgres, :sqlite) do
    up { run "CREATE TABLE shared_extra (id INTEGER PRIMARY KEY)" }
    down { run "DROP TABLE shared_extra" }
  end

  # only runs on PostgreSQL
  dialect(:postgres) do
    up { run "CREATE EXTENSION pg_trgm" }
    down { run "DROP EXTENSION pg_trgm" }
  end
end
```

Dialect-exclusive steps always come in a matched `up`/`down` pair (or use a
reversible `change` block), so rollback stays symmetric.

#### Selection gates

A dialect step can additionally be guarded by a selection gate so it stays
opt-in:

```ruby
ROM::SQL.migration do
  change do
    create_table :users do
      primary_key :id
    end
  end

  dialect(:sqlite, gate: :experimental) do
    up { run "CREATE TABLE experiments (id INTEGER PRIMARY KEY)" }
    down { run "DROP TABLE experiments" }
  end
end
```

Gates are configured on the migrator, either when it is constructed or per
run:

```ruby
migrator = ROM::SQL::Migration::Migrator.new(connection, path: "db/migrate",
                                             gates: { experimental: true })
migrator.run
```

#### Planning and recorded scope

Before running, the migrator can report the exact entries a run would apply
without touching the schema:

```ruby
migrator.plan # => [{ filename:, direction:, step: { scope:, ... } }, ...]
```

Every step that is actually applied is recorded in a separate
`rom_schema_migration_steps` table. Rollbacks read that history instead of
re-evaluating the current gates, so changing the selection configuration after
a successful up never makes a later rollback touch a branch that was not
applied. Applied steps are always reversed in the opposite order.

Scoped migrations run inside a transaction per migration file; if a step
fails, the whole file (including its step records) is rolled back, leaving no
success record behind. Re-running the migrator then resumes from the first
pending file.

## Learn more

* [api::rom-sql::SQL](Migration)
* [Sequel migration documentation](https://github.com/jeremyevans/sequel/blob/master/doc/schema_modification.rdoc)
