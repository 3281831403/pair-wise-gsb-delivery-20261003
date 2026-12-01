# frozen_string_literal: true

# Reads runs/<case>/{result.json,trace.json} and produces:
#   runs/matrix.json         - machine-readable per-case observations
#   runs/MATRIX_REPORT.md    - human-readable matrix with metadata,
#                              selected identities, hook markers and inventory

require "json"

runs_dir = ARGV[0] || File.expand_path("../runs", __dir__)

def load_json(path)
  JSON.parse(File.read(path).sub(/\A\uFEFF/, ""))
rescue Errno::ENOENT
  nil
rescue JSON::ParserError => error
  { "parse_error" => error.message }
end

def hook_fire_counts(events)
  events.select { |event| event["type"] == "hook_fire" }
        .group_by { |event| event["hook"] }
        .sort
        .to_h { |name, list| [name, list.size] }
end

def hook_fire_sequence(events)
  events.select { |event| event["type"] == "hook_fire" }
         .map do |event|
    target = event["target"] || {}
    identity = target.is_a?(Hash) ? target["full_description"] : target.to_s
    "#{event['seq']}: #{event['hook']} -> #{identity}"
  end
end

cases = Dir.children(runs_dir)
             .select { |name| File.file?(File.join(runs_dir, name, "result.json")) }
             .sort

matrix = []
md = []
md << "# 诊断矩阵自动汇总"
md << ""
md << "由 `tools/summarize.rb` 从各用例的 `trace.json` / `result.json` 生成。"
md << ""

cases.each do |case_name|
  case_dir = File.join(runs_dir, case_name)
  result = load_json(File.join(case_dir, "result.json")) || {}
  trace = load_json(File.join(case_dir, "trace.json"))
  audit = trace && trace["audit"]
  events = trace ? trace["events"] : []

  selected = []
  group_rows = []
  installed_hooks = []
  if audit
    audit["groups"].each do |group|
      chosen = group["examples"].select { |example| example["selected_by_filter"] }
      chosen.each { |example| selected << example["description"] }
      group_rows << {
        "group" => group["description"],
        "user_metadata" => group["user_metadata"],
        "group_tags" => group["group_tags"],
        "context_modules" => group["included_shared_contexts"].map { |mod| mod["name"] },
        "examples" => group["examples"].map do |example|
          {
            "name" => example["description"].sub(/\A.*? /, ""),
            "tags" => example["example_tags"],
            "selected" => example["selected_by_filter"]
          }
        end
      }
      group["hooks"].each { |hook| installed_hooks << hook }
    end
    audit["config_hooks"].each { |hook| installed_hooks << hook }
  end

  fires = hook_fire_counts(events)
  row = {
    "case" => case_name,
    "exit_code" => result["exit_code"],
    "tag_args" => result["tag_args"],
    "timing" => result["timing"],
    "preread" => result["preread"],
    "filter" => audit && audit["filter"],
    "selected_examples" => selected,
    "hook_fire_counts" => fires,
    "hook_fire_sequence" => hook_fire_sequence(events),
    "groups" => group_rows,
    "installed_hooks" => installed_hooks,
    "shared_registry" => audit && audit["shared_registry"],
    "event_count" => events.size,
    "has_trace" => !trace.nil?
  }
  matrix << row

  md << "## #{case_name}"
  md << ""
  md << "- exit code: `#{result["exit_code"]}`"
  tag_args = result["tag_args"].to_s
  md << "- CLI tag args: `#{tag_args.empty? ? "(none)" : tag_args}`"
  md << "- timing mode: `#{result["timing"]}`; preread: `#{result["preread"]}`"
  if audit
    md << "- inclusion rules: `#{audit["filter"]["cli_inclusion_rules"].inspect}`"
    md << "- exclusion rules: `#{audit["filter"]["cli_exclusion_rules"].inspect}`"
  end
  md << "- trace available: `#{!trace.nil?}` (#{events.size} events)"
  md << ""
  md << "### 选中的 example（filter prune 实际结果）"
  md << ""
  if selected.empty?
    md << "_无（或进程在写出 trace 前失败，见 console.log）_"
  else
    selected.each { |identity| md << "- `#{identity}`" }
  end
  md << ""
  md << "### 父子组 metadata 与逐例标签"
  md << ""
  group_rows.each do |row_data|
    md << "- 组 `#{row_data["group"]}`"
    md << "  - 显式 user metadata: `#{row_data["user_metadata"].inspect}`"
    md << "  - 组级标签(实际读取): `#{row_data["group_tags"].inspect}`"
    md << "  - 已纳入的共享 context: `#{row_data["context_modules"].inspect}`"
    row_data["examples"].each do |example|
      mark = example["selected"] ? "SELECTED" : "filtered-out"
      md << "  - 例 `#{example["name"]}` [#{mark}] tags=`#{example["tags"].inspect}`"
    end
  end
  md << ""
  md << "### Hook 触发标记（按事件顺序）"
  md << ""
  sequence = hook_fire_sequence(events)
  if sequence.empty?
    md << "_没有任何 hook_fire 事件_"
  else
    sequence.each { |line| md << "- #{line}" }
  end
  md << ""
  md << "触发计数: `#{fires.inspect}`"
  md << ""
  md << "### 已安装 hook 清单（审计时仓库内条目）"
  md << ""
  if installed_hooks.empty?
    md << "_审计未发现任何已安装 hook_"
  else
    installed_hooks.each do |hook|
      md << "- `#{hook["scope"]}` owner=`#{hook["owner"]}` filter=`#{hook["filter"].inspect}` at `#{hook["source_location"]}`"
    end
  end
  md << ""
  md << "### 共享 context 注册表"
  md << ""
  registry = audit ? audit["shared_registry"] : nil
  (registry || []).each do |entry|
    md << "- scope=#{entry["context_scope"]} name=`#{entry["name"]}` metadata=`#{entry["metadata"].inspect}` at `#{entry["definition_location"]}`"
  end
  md << ""
  md << "### 共享 context 块求值（纳入）记录"
  md << ""
  inclusions = audit ? audit["context_inclusions"] : nil
  if inclusions.nil? || inclusions.empty?
    md << "_本用例没有任何 shared context 块被求值（context 的 hook 未安装）_"
  else
    inclusions.each do |inclusion|
      md << "- context `#{inclusion["name"]}` block evaluated in host group `#{inclusion["host_group"]}`"
    end
  end
  md << ""
end

File.write(File.join(runs_dir, "matrix.json"), JSON.pretty_generate(matrix))
File.write(File.join(runs_dir, "MATRIX_REPORT.md"), md.join("\n"))

puts "Summarized #{matrix.size} cases -> #{File.join(runs_dir, 'MATRIX_REPORT.md')}"
