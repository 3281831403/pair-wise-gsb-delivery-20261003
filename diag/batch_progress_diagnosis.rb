# frozen_string_literal: true
# Diagnosis: activerecord-import batch_progress vs actual SQL vs persisted rows (SQLite)
# Run: ruby -I lib diag/batch_progress_diagnosis.rb

$LOAD_PATH.unshift File.expand_path("../lib", __dir__)
require "active_record"
require "activerecord-import"

ActiveRecord::Base.establish_connection(adapter: "sqlite3", database: ":memory:")
require "activerecord-import/active_record/adapters/sqlite3_adapter"

ActiveRecord::Schema.verbose = false
ActiveRecord::Schema.define do
  create_table :widgets, force: true do |t|
    t.string :sku, null: false
    t.string :name
  end
  add_index :widgets, :sku, unique: true
end

class Widget < ActiveRecord::Base; end

# ---------------------------------------------------------------------------
# Instrumentation: one unified timeline for SQL, transactions and progress.
# ---------------------------------------------------------------------------
TIMELINE = []
SEQ = [0]

def log_event(kind, detail)
  SEQ[0] += 1
  TIMELINE << { seq: SEQ[0], at: Time.now.strftime("%H:%M:%S.%L"), kind: kind, detail: detail }
end

ActiveSupport::Notifications.subscribe("sql.active_record") do |_name, _st, _fin, _id, payload|
  sql  = payload[:sql]
  name = payload[:name].to_s
  next if name == "SCHEMA"

  if name == "TRANSACTION"
    log_event(:tx, sql)
  elsif sql =~ /\A\s*INSERT/i
    # count value tuples in this single INSERT statement
    row_count = sql.scan(/\)\s*,\s*\(/).size + 1
    log_event(:insert, "#{name} -> 1 INSERT carrying #{row_count} row(s)")
  end
end

PROGRESS_CALLS = []
def progress_proc
  ->(import_size, batches, current_batch, duration) do
    PROGRESS_CALLS << { import_size: import_size, batches: batches,
                        current_batch: current_batch, duration_s: duration }
    log_event(:progress,
      "batch_progress(import_size=#{import_size}, batches=#{batches}, " \
      "current_batch=#{current_batch}, duration=#{duration}s)")
  end
end

def build_rows(fail_last:)
  rows = (1..501).map { |i| [format("SKU-%04d", i), "widget-#{i}"] }
  rows[-1] = ["SKU-0001", "widget-501-DUP"] if fail_last # collides with row 1
  rows
end

def run_scenario(title, batch_size:, fail_last:, outer_tx:)
  Widget.delete_all
  TIMELINE.clear
  PROGRESS_CALLS.clear
  SEQ[0] = 0

  result = nil
  error  = nil
  import_call = lambda do
    Widget.import([:sku, :name], build_rows(fail_last: fail_last),
                  validate: false, batch_size: batch_size,
                  batch_progress: progress_proc)
  end

  begin
    if outer_tx
      ActiveRecord::Base.transaction { result = import_call.call }
    else
      result = import_call.call
    end
  rescue StandardError => e
    error = e
  end

  puts "=" * 78
  puts "SCENARIO: #{title}"
  puts "  input: 501 rows, batch_size=#{batch_size}, fail_last=#{fail_last}, outer_tx=#{outer_tx}"
  puts "-" * 78
  puts "  Timeline (business batch -> adapter SQL -> database):"
  TIMELINE.each do |ev|
    puts format("    [%02d %s] %-9s %s", ev[:seq], ev[:at], ev[:kind].upcase, ev[:detail])
  end
  puts "  batch_progress callbacks: #{PROGRESS_CALLS.size}"
  PROGRESS_CALLS.each_with_index do |p, i|
    puts format("    call %d: import_size=%d batches=%d current_batch=%d duration=%ds",
                i + 1, p[:import_size], p[:batches], p[:current_batch], p[:duration_s])
  end
  if error
    puts "  raised: #{error.class}: #{error.message.lines.first&.strip}"
  else
    puts "  returned: num_inserts=#{result.num_inserts} (NB: SQLite adapter counts INSERT *statements*, not rows)"
  end
  puts "  widgets actually in DB afterwards: #{Widget.count}"
  puts
  { progress: PROGRESS_CALLS.dup, error: error, result: result, db_rows: Widget.count }
end

puts
puts "activerecord-import batch_progress diagnosis | adapter=sqlite3 " \
     "| SQLITE_LIMIT_COMPOUND_SELECT=#{ActiveRecord::Import::SQLite3Adapter::SQLITE_LIMIT_COMPOUND_SELECT}"
puts

s1 = run_scenario("A. batch_size=501, all rows valid",        batch_size: 501, fail_last: false, outer_tx: false)
s2 = run_scenario("B. batch_size=501, last row hits UNIQUE",  batch_size: 501, fail_last: true,  outer_tx: false)
s3 = run_scenario("C. batch_size=400, all rows valid",        batch_size: 400, fail_last: false, outer_tx: false)
s4 = run_scenario("D. batch_size=400, last row hits UNIQUE, outer tx rolls back",
                  batch_size: 400, fail_last: true, outer_tx: true)
s5 = run_scenario("E. batch_size=400, last row hits UNIQUE, NO outer tx (control)",
                  batch_size: 400, fail_last: true, outer_tx: false)
