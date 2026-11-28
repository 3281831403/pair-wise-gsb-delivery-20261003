# 本地 SQLite 诊断：显式列 / 有值的对象字段 / 数据库默认值 / import 自动补写 分别何时生效
# 运行: ruby tmp/timestamp_backfill_diagnostic.rb
$LOAD_PATH.unshift File.expand_path("../lib", __dir__)

require "active_record"
require "activerecord-import"
require "logger"
require "active_support/testing/time_helpers"

include ActiveSupport::Testing::TimeHelpers

ActiveRecord::Base.logger = Logger.new(IO::NULL)
ActiveRecord::Base.establish_connection(adapter: "sqlite3", database: ":memory:")
ActiveRecord.default_timezone = :utc

W = 112
def title(t)
  puts
  puts "=" * W
  puts t
  puts "=" * W
end

def sub(t)
  puts
  puts "-- #{t} " + "-" * [W - t.length - 4, 0].max
end

def fmt(v)
  return "nil" if v.nil?
  v.respond_to?(:utc) ? v.utc.iso8601(6) : v.to_s
end

class BackfillSample < ActiveRecord::Base; end

HIST_CREATED_1 = Time.utc(2015, 6, 7, 8, 9, 10)
HIST_UPDATED_2 = Time.utc(2016, 7, 8, 9, 10, 11)
IMPORT_CLOCK   = Time.utc(2030, 1, 2, 3, 4, 5)

CAPTURED = []
ActiveSupport::Notifications.subscribe("sql.active_record") do |_n, _s, _f, _i, p|
  next if p[:cached] || p[:name] == "SCHEMA"
  CAPTURED << p[:sql] if p[:sql].to_s.match?(/\A\s*INSERT/i)
end

def reset_schema!
  ActiveRecord::Schema.define do
    create_table :backfill_samples, force: true do |t|
      t.string   :label
      t.datetime :created_at
      t.datetime :updated_at
      t.string   :origin,   default: "db-literal-default"        # DDL 字面量默认值
      t.datetime :db_stamp, default: -> { "CURRENT_TIMESTAMP" }  # DDL 原生表达式默认值
      t.string   :db_nonce, default: -> { "(lower(hex(randomblob(4))))" } # 每行不同的原生默认值
    end
  end
  BackfillSample.reset_column_information
end

# row1: 有历史 created_at，updated_at 从未赋值（nil）
# row2: created_at 显式赋 nil，updated_at 有历史值
def new_rows
  [BackfillSample.new(label: "row1", created_at: HIST_CREATED_1),
   BackfillSample.new(label: "row2", created_at: nil, updated_at: HIST_UPDATED_2)]
end

SNAP_KEYS   = %i[id label created_at updated_at origin db_stamp db_nonce new_record]
SNAP_WIDTHS = { id: 5, label: 6, created_at: 30, updated_at: 30, origin: 22,
                db_stamp: 30, db_nonce: 12, new_record: 11 }

def print_rows(rows, keys, widths)
  puts keys.map { |k| k.to_s.ljust(widths[k]) }.join
  rows.each { |r| puts keys.map { |k| r[k].to_s.ljust(widths[k]) }.join }
end

def snap(models)
  models.map do |m|
    { id: m.id, label: m.label, created_at: fmt(m.created_at), updated_at: fmt(m.updated_at),
      origin: m.origin.inspect, db_stamp: fmt(m.db_stamp), db_nonce: m.db_nonce.inspect,
      new_record: m.new_record? }
  end
end

def print_snap(models) = print_rows(snap(models), SNAP_KEYS, SNAP_WIDTHS)

DB_KEYS   = %w[id label created_at updated_at origin db_stamp db_nonce]
DB_WIDTHS = { "id" => 5, "label" => 6, "created_at" => 30, "updated_at" => 30,
              "origin" => 22, "db_stamp" => 30, "db_nonce" => 12 }

def db_rows
  ActiveRecord::Base.connection.select_all(
    "SELECT id, label, created_at, updated_at, origin, db_stamp, db_nonce " \
    "FROM backfill_samples ORDER BY id"
  ).to_a.map { |r| r.transform_values { |v| v.nil? ? "NULL" : v } }
end

def print_db(rows) = print_rows(rows, DB_KEYS, DB_WIDTHS)

def run_import(models, columns: nil, record_timestamps: true, **options)
  CAPTURED.clear
  result = nil
  prior  = BackfillSample.record_timestamps
  BackfillSample.record_timestamps = record_timestamps
  travel_to(IMPORT_CLOCK) do
    result = columns ? BackfillSample.import(columns, models, **options)
                     : BackfillSample.import(models, **options)
  end
  [result, CAPTURED.dup]
ensure
  BackfillSample.record_timestamps = prior
end

def report(models, result, sqls, label)
  puts "options      : #{label}"
  puts "ruby 时钟    : #{IMPORT_CLOCK.iso8601(6)}（travel_to；SQLite CURRENT_TIMESTAMP 走宿主机真实时间）"
  puts "实际 INSERT  :#{sqls.empty? ? ' (无)' : ''}"
  sqls.each { |s| puts "  #{s}" }
  puts "result       : num_inserts=#{result.num_inserts} ids=#{result.ids.inspect} " \
       "affected_rows=#{result.affected_rows.inspect}"
  sub "导入后 模型对象（内存，未 reload）"
  print_snap(models)
  sub "导入后 库行（SELECT 原样字符串）"
  print_db(db_rows)
end

title "S0. 环境与列自省"
conn = ActiveRecord::Base.connection
reset_schema!
BackfillSample.reset_column_information
puts "ActiveRecord #{ActiveRecord::VERSION::STRING} / ruby #{RUBY_VERSION} / sqlite #{conn.database_version}"
puts format("%-12s %-9s %-22s %-20s %-20s %s", "column", "type", "default",
            "default_function", "model-side value", "auto_populated?")
BackfillSample.columns.each do |c|
  puts format("%-12s %-9s %-22s %-20s %-20s %s", c.name, c.type, c.default.inspect,
              c.default_function.inspect, BackfillSample.new.public_send(c.name).inspect,
              c.auto_populated?)
end
puts
puts "adapter.supports_import?                            = #{conn.supports_import?}"
puts "adapter.supports_default_keyword_in_values?         = #{conn.supports_default_keyword_in_values?}"
puts "adapter.supports_insert_returning?                  = #{conn.supports_insert_returning?}"
puts "model.supports_setting_primary_key_of_imported_objects? = " \
     "#{BackfillSample.supports_setting_primary_key_of_imported_objects?}"
puts "model.record_timestamps                             = #{BackfillSample.record_timestamps}"
puts "timestamp_attributes_for_create_in_model            = " \
     "#{BackfillSample.send(:timestamp_attributes_for_create_in_model).inspect}"
puts "timestamp_attributes_for_update_in_model            = " \
     "#{BackfillSample.send(:timestamp_attributes_for_update_in_model).inspect}"
puts
puts "读法："
puts "  - 字面量默认值(origin)被 AR 实例化成模型字段默认值 => 模型侧非 nil，会当作“有值的对象字段”写进 INSERT。"
puts "  - 函数默认值(db_stamp/db_nonce)不被 AR 实例化 => 模型侧 nil，可能被数据库补上，也可能被写成 NULL。"
puts "  - SQLite 不支持 VALUES 里的 DEFAULT 关键字；即使有 RETURNING，id 也不回填到模型。"

title "A. 模型批量导入 + timestamps: true（默认，schema 全列）"
reset_schema!
models = new_rows
sub "导入前 模型对象"
print_snap(models)
result, sqls = run_import(models)
report(models, result, sqls, "import(models)  timestamps: true")

title "B. 干净表对照：模型批量导入 + timestamps: false"
reset_schema!
models = new_rows
sub "导入前 模型对象"
print_snap(models)
result, sqls = run_import(models, timestamps: false)
report(models, result, sqls, "import(models)  timestamps: false")

title "C. 显式列 + timestamps: true，交换显式列顺序（各自在干净表上）"
reset_schema!
models = new_rows
result, sqls = run_import(models, columns: [:label, :created_at, :updated_at])
report(models, result, sqls, "C1 import([:label, :created_at, :updated_at], models)  timestamps: true")
c1_db = db_rows

reset_schema!
models = new_rows
result, sqls = run_import(models, columns: [:label, :updated_at, :created_at])
report(models, result, sqls, "C2 import([:label, :updated_at, :created_at], models)  timestamps: true")
c2_db = db_rows

sub "C1 / C2 库行对比（去掉自增 id 后比较）"
strip = ->(rows) { rows.map { |r| r.except("id", "db_nonce") } }
puts "identical(after dropping id, db_nonce) = #{strip.call(c1_db) == strip.call(c2_db)}"
puts "C1:"; print_db(c1_db)
puts "C2:"; print_db(c2_db)
puts "=> 列顺序只改变 SQL 文本中列的排列；补写发生在“数组元素”层面，按列名索引，因此结果一致。"

title "D. 干净表对照：显式列 + timestamps: false"
reset_schema!
models = new_rows
result, sqls = run_import(models, columns: [:label, :created_at, :updated_at], timestamps: false)
report(models, result, sqls, "import([:label, :created_at, :updated_at], models)  timestamps: false")

title "H. 显式列里连 created_at/updated_at 都不写：import 会把它们追加回去吗？"
reset_schema!
models = new_rows
result, sqls = run_import(models, columns: [:label])
report(models, result, sqls, "H1 import([:label], models)  timestamps: true")

reset_schema!
models = new_rows
result, sqls = run_import(models, columns: [:label], timestamps: false)
report(models, result, sqls, "H2 import([:label], models)  timestamps: false")

reset_schema!
models = new_rows
result, sqls = run_import(models, columns: [:label], timestamps: true, record_timestamps: false)
report(models, result, sqls, "H3 import([:label], models)  timestamps: true + model.record_timestamps = false")
puts "=> H1：列清单里没有时间戳列时，import 会把它们追加回去并补写 —— row1 的历史 created_at 就此被覆盖丢失；"
puts "   H2/H3：不追加，两列走数据库默认值（这里没有默认值 => NULL）。H1 的模型对象仍显示旧值，与库不一致。"

title "E. 四种“来源”的鉴别矩阵（timestamps: false，排除 import 补写）"
reset_schema!
models = new_rows
models.each_with_index { |m, i| m.origin = "from-model-#{i + 1}" }
result, sqls = run_import(models, columns: [:label, :created_at, :updated_at, :origin], timestamps: false)
report(models, result, sqls, "E1 列声明包含 origin + 模型给了非空值")

reset_schema!
models = new_rows
models.each { |m| m.origin = nil }
result, sqls = run_import(models, columns: [:label, :created_at, :updated_at, :origin], timestamps: false)
report(models, result, sqls, "E2 列声明包含 origin + 模型值为 nil")

reset_schema!
models = new_rows
models.each_with_index { |m, i| m.origin = "from-model-#{i + 1}" }
result, sqls = run_import(models, columns: [:label, :created_at, :updated_at], timestamps: false)
report(models, result, sqls, "E3 从列声明移除 origin/db_stamp/db_nonce + 模型仍持非空 origin")

reset_schema!
models = new_rows
result, sqls = run_import(models)
report(models, result, sqls, "E4 模型导入（schema 全列）timestamps: true")

sub "E 小结（库侧实际落地的值）"
puts "E1 : origin 写的是模型值 from-model-1/2 —— 显式列 + 有值对象字段，数据库默认值被完全绕过。"
puts "E2 : origin 写 NULL —— 显式列 + 对象字段显式 nil，数据库默认值同样不生效（DEFAULT 没有被引用）。"
puts "E3 : origin 落 db-literal-default，模型值被忽略 —— 只有“列不在 INSERT 列清单里”时数据库默认值才生效。"
puts "E4 : origin 落 db-literal-default（来自模型侧 AR 实例化值），db_stamp 是 2026 宿主机时间、"
puts "     db_nonce 每行不同 —— 这两列由 SQLite 生成，且与 travel_to 的 2030 无关。"

title "F. 模型导入：一行显式给 DB 默认列赋值、另一行留 nil（SQLite 硬限制）"
reset_schema!
models = new_rows
models[0].db_stamp = HIST_CREATED_1
begin
  result, sqls = run_import(models)
  puts "import 成功（不符合预期）：#{sqls.inspect}"
rescue => e
  puts "实际结果: #{e.class}"
  puts e.message.gsub(/\s+/, " ").strip
  puts "库行数  : #{conn.select_value('SELECT COUNT(*) FROM backfill_samples')}"
  puts
  puts "=> 一行有值、一行 nil 会让 db_stamp 留在列清单里，并对 nil 行发 DEFAULT；"
  puts "   SQLite 不支持 VALUES 中的 DEFAULT，整批在生成 SQL 阶段就抛错（没有发生任何 INSERT）。"
  puts "   对策：把这些行拆成两批，或整列从列清单移除让全批都走数据库默认值。"
end

title "G. 为什么原对象上仍是空值：reload 前后对照（A 场景）"
reset_schema!
models = new_rows
result, _sqls = run_import(models)
sub "导入后 未 reload 的模型对象"
print_snap(models)
puts "result.ids = #{result.ids.inspect}  (SQLite 适配器不上报 id)"
sub "按库里的行重新加载（对象上没有 id，只能新查询）"
print_snap(BackfillSample.order(:id).to_a)
sub "如果强行 models.each(&:reload)"
begin
  models.each(&:reload)
rescue => e
  puts "实际结果: #{e.class}: #{e.message.gsub(/\s+/, ' ').strip}"
  puts "=> 对象 id 仍是 nil，reload 找不到记录 —— “原对象上还是空值”正是导入后未回填的直接后果。"
end

title "汇总"
puts <<~TEXT
  时间值的四种来源，按“何时起作用”排序：

  1) 显式列（import 的 column_names）
     - 决定 INSERT 的列清单，进而决定“哪些列有资格走数据库默认值”。
     - 顺序无关：C1/C2 除了自增 id 和随机 db_nonce 之外完全一致，只是 SQL 文本里列的位置不同。
     - 显式列路径不会生成 database_default_columns，列里的 nil 一律写成字面 NULL（D/E2）。
     - 列不在清单里 => 数据库默认值生效（E3）；但 timestamps: true 会把时间戳列重新加回去（H1）。

  2) 有值的对象字段
     - 原样进入 INSERT：row1.created_at=2015-06-07T08:09:10Z、row2.updated_at=2016-07-08T09:10:11Z 在 A~H 全部保留。
     - AR 会把 DDL 里的字面量默认值实例化到新对象上（origin 模型侧即为 'db-literal-default'），
       于是它看起来像“有值的对象字段”而被写进 INSERT（A/E4），实际与数据库默认值机制无关。
     - 函数默认值不会被实例化，模型侧是 nil（db_stamp / db_nonce）。

  3) 数据库默认值
     - 仅当该列不在 INSERT 列清单里才生效：E3 的 origin='db-literal-default'、db_stamp=宿主机当前时间、db_nonce 每行不同。
     - 模型导入路径会自动剔除 auto_populated? 且无人赋值的列（db_stamp/db_nonce），所以 E4 里它们也由数据库生成。
     - 字面量默认值(origin)在 AR 8.1 + SQLite 下不算 auto_populated?，不会被剔除。
     - SQLite 不支持 VALUES 里的 DEFAULT：部分行有值、部分行 nil 的批次无法让数据库补默认（F，直接 ArgumentError）。

  4) import 自动补写时间戳
     - 触发条件：model.record_timestamps && options[:timestamps]（A/C/E4/H1）。
     - 在生成 VALUES 之前，把时间戳列中为 nil 的元素替换成同一个 Time.now：
       A/C/E4/H1 里两行的 created_at、updated_at 都是 2030-01-02T03:04:05Z（两行共用同一时刻）。
     - 不区分“从未赋值”和“显式赋 NULL”：row2 的 created_at 就是被它覆盖掉的。
     - timestamps: false 或 record_timestamps = false 时整体跳过（B/D/H2/H3），nil 就写成 NULL。

  判定“某个空值到底怎么来的”：
    * 库里是 NULL        : 该列在 INSERT 列清单里，且值是 nil，同时 import 没有补写它
                           （B/D/H2/H3 的 created_at/updated_at；E2 的 origin）。
                         反例是 H1：被移出清单的时间戳列会被 import 追加回来并补写，不会保留 NULL。
    * 库里是 2030-01-02   : import 自动补写（travel_to 的时钟；A/C/E4/H1 的所有时间戳列）。
    * 库里是宿主机当前时间: 数据库原生默认值（与 travel_to 的 2030 无关；F/E3/E4 的 db_stamp，db_nonce 每行不同）。
    * 库里是 db-literal-default : DDL 字面量默认值 —— 但要再看 INSERT 文本：若它出现在 VALUES 里，
                           那是 AR 实例化出来的模型值（A/E1/E4）；只有列被移出清单才是数据库填的（E3）。
    * 模型对象上是 nil    : 通常不是库里的值。supports_setting_primary_key_of_imported_objects?=false，
                            import 不回填 id / 库端生成的时间（A~H 的“未 reload”表），必须重新查询/加载。
TEXT
