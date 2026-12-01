# frozen_string_literal: true

# Standalone, in-process validation of per-project CacheRootDirectory handling.
# It drives the public RuboCop::CLI entry point several times inside ONE Ruby
# process, mirroring an editor/CI service that inspects several checkouts.
$LOAD_PATH.unshift(File.expand_path('../lib', __dir__))
require 'rubocop'
require 'fileutils'
require 'tmpdir'

STDOUT.sync = true
$VERBOSE = nil

$failures = []
def check(label, cond)
  status = cond ? 'ok  ' : 'FAIL'
  puts "[#{status}] #{label}"
  $failures << label unless cond
end

def write(path, content)
  FileUtils.mkdir_p(File.dirname(path))
  File.write(path, content)
end

# Capture the cache root the ResultCache actually computes for a file.
def cache_root_for(file, config_store, override = nil)
  RuboCop::ResultCache.cache_root_for_file(file, config_store, override)
end

SOURCE = <<~RUBY
  puts "hello"
RUBY

# Keep every path short: the cache file is 3 SHA1 dirs + a ~50-char name deep,
# which on Windows can hit the 260-char MAX_PATH limit under a long sandbox.
root = File.expand_path('mc', __dir__)
FileUtils.rm_rf(root)
FileUtils.mkdir_p(root)
begin
  # Keep upward config search and default cache inside the sandbox.
  RuboCop::FileFinder.root_level = root
  ENV.delete('RUBOCOP_CACHE_ROOT')
  ENV.delete('XDG_CACHE_HOME')
  ENV['HOME'] = File.join(root, 'h')
  FileUtils.mkdir_p(ENV['HOME'])

  project_a = File.join(root, 'a')
  project_b = File.join(root, 'b')
  shared    = File.join(root, 's.yml')
  cache_a   = File.join(root, 'ca')
  cache_b   = File.join(root, 'cb')
  override  = File.join(root, 'ov')

  write(shared, <<~YAML)
    AllCops:
      NewCops: disable
      DisabledByDefault: true
    Style/StringLiterals:
      Enabled: true
      EnforcedStyle: double_quotes
  YAML

  # Both projects share the same relative file path (lib/example.rb) and inherit
  # the same base config; only their CacheRootDirectory and one cop result differ.
  write(File.join(project_a, '.rubocop.yml'), <<~YAML)
    inherit_from: #{shared.inspect}
    AllCops:
      CacheRootDirectory: #{cache_a}
  YAML
  write(File.join(project_b, '.rubocop.yml'), <<~YAML)
    inherit_from: #{shared.inspect}
    AllCops:
      CacheRootDirectory: #{cache_b}
    Style/StringLiterals:
      EnforcedStyle: single_quotes
  YAML

  write(File.join(project_a, 'e.rb'), SOURCE)
  write(File.join(project_b, 'e.rb'), SOURCE)

  file_a = File.join(project_a, 'e.rb')
  file_b = File.join(project_b, 'e.rb')

  store = RuboCop::ConfigStore.new

  puts '== Effective per-file cache roots (no override) =='
  root_a = cache_root_for(file_a, store)
  root_b = cache_root_for(file_b, store)
  puts "A => #{root_a}"
  puts "B => #{root_b}"
  check('A uses its own cache root', root_a == File.join(cache_a, 'rubocop_cache'))
  check('B uses its own cache root', root_b == File.join(cache_b, 'rubocop_cache'))
  check('roots differ across projects', root_a != root_b)

  puts '== Explicit global override wins for every project =='
  oa = cache_root_for(file_a, store, override)
  ob = cache_root_for(file_b, store, override)
  check('override redirects A', oa == File.join(override, 'rubocop_cache'))
  check('override redirects B', ob == File.join(override, 'rubocop_cache'))

  puts '== Removing the override restores per-project roots =='
  check('A root restored', cache_root_for(file_a, store).start_with?(cache_a))
  check('B root restored', cache_root_for(file_b, store).start_with?(cache_b))

  puts '== RUBOCOP_CACHE_ROOT overrides every project and the CLI override =='
  begin
    ENV['RUBOCOP_CACHE_ROOT'] = File.join(root, 'env_root')
    # Simulate a fresh process: the env var is present before any root is
    # computed, so the per-config memo must not have captured the old value.
    RuboCop::ResultCache.reset_config_cache
    store = RuboCop::ConfigStore.new
    env_a = cache_root_for(file_a, store)
    env_b = cache_root_for(file_b, store, override)
    check('env root wins for A', env_a == File.join(root, 'env_root', 'rubocop_cache'))
    check('env root beats CLI override for B',
          env_b == File.join(root, 'env_root', 'rubocop_cache'))
  ensure
    ENV.delete('RUBOCOP_CACHE_ROOT')
  end
  check('deleting env restores the per-project root',
        cache_root_for(file_b, store).start_with?(cache_b))

  # Run RuboCop through the public CLI, all in this one process. Each call uses a
  # fresh CLI/ConfigStore, exactly like separate service requests handled by a
  # long-running process.
  def run_cli(dir, args)
    Dir.chdir(dir) do
      RuboCop::PathUtil.reset_pwd
      RuboCop::ResultCache.reset_config_cache
      stdout = StringIO.new
      stderr = StringIO.new
      orig_out, orig_err = $stdout, $stderr
      $stdout, $stderr = stdout, stderr
      code = RuboCop::CLI.new.run(args)
      [code, stdout.string + stderr.string]
    ensure
      $stdout, $stderr = orig_out, orig_err
    end
  end

  def offense_count(dir, file, extra = [])
    code, output = run_cli(dir, ['--format', 'emacs', '--cache', 'true', *extra, file])
    # emacs: path:line:col: Severity: Cop: message
    [code, output.scan(/:\d+:\d+: ([CWE]): /).size]
  end

  def cache_entries(cache_root)
    Dir.glob(File.join(cache_root, 'rubocop_cache', '*', '*', '*')).select { |p| File.file?(p) }
  end

  # A cache hit prints "Loading cache from ..." in debug mode.
  def cache_hit?(dir, file, extra = [])
    _code, output = run_cli(dir, ['--debug', '--format', 'emacs', '--cache', 'true', *extra, file])
    output.include?('Loading cache from')
  end

  puts "\n== Phase 1: B -> A -> B, no override (populate caches) =="
  b1_code, b1 = offense_count(project_b, file_b)
  a1_code, a1 = offense_count(project_a, file_a)
  _b2_code, b2 = offense_count(project_b, file_b)
  puts "B offenses=#{b1} A offenses=#{a1} B again=#{b2}"
  check('B reports an offense (double quotes style differs)', b1 >= 1)
  check('A reports no offense (single quotes match)', a1.zero?)
  check('B result stable on second run', b2 == b1)
  check('cache A written under cache_a', cache_entries(cache_a).size == 1)
  check('cache B written under cache_b', cache_entries(cache_b).size == 1)

  puts "\n== Phase 2: B -> A -> B with global --cache-root override =="
  _c, b3 = offense_count(project_b, file_b, ['--cache-root', override])
  _c, a2 = offense_count(project_a, file_a, ['--cache-root', override])
  _c, b4 = offense_count(project_b, file_b, ['--cache-root', override])
  check('override cache gets entries', cache_entries(override).size == 2)
  check('project cache A untouched by override', cache_entries(cache_a).size == 1)
  check('project cache B untouched by override', cache_entries(cache_b).size == 1)
  check('B offense count unchanged under override', b3 == b1 && b4 == b1)
  check('A offense count unchanged under override', a2 == a1)

  puts "\n== Phase 3: override removed; B must still hit its original cache =="
  _c, b5 = offense_count(project_b, file_b)
  check('B cache still usable after override removed', cache_entries(cache_b).size == 1)
  check('B offense count unchanged', b5 == b1)

  puts "\n== Phase 4: change A config; B cache must remain valid =="
  write(File.join(project_a, '.rubocop.yml'), <<~YAML)
    inherit_from: #{shared.inspect}
    AllCops:
      CacheRootDirectory: #{cache_a}
    Style/StringLiterals:
      EnforcedStyle: single_quotes
  YAML
  _c, a3 = offense_count(project_a, file_a)
  _c, b6 = offense_count(project_b, file_b)
  puts "A after config change offenses=#{a3} B offenses=#{b6}"
  check('A now reports offenses after config change', a3 >= 1)
  check('B unaffected and still reports original count', b6 == b1)
  check('B cache entry count unchanged (still one valid entry)', cache_entries(cache_b).size == 1)

  puts "\n== Phase 5: cache hit/miss and cross-project isolation =="
  # B is now warm and must be served from its own cache (a hit, no re-inspection).
  check('B is served from cache on a repeated run', cache_hit?(project_b, file_b))
  # The two projects share a base config and the same relative file name, but a
  # hit must never be served from the other project's cache directory.
  b_entries = cache_entries(cache_b)
  a_entries = cache_entries(cache_a)
  under = ->(entry, root) { File.expand_path(entry).start_with?(File.join(root, 'rubocop_cache')) }
  check('A and B cache entries live in distinct directories',
        b_entries.all? { |e| under.call(e, cache_b) } &&
          a_entries.all? { |e| under.call(e, cache_a) } &&
          b_entries.none? { |e| under.call(e, cache_a) })
  check('no cache entry path is shared between the two projects',
        (b_entries & a_entries).empty?)
  # After A's config changed, its old cached result must be stale (a miss, then
  # a fresh inspection producing the new offense count).
  check('A re-inspects after a config change rather than using a stale hit',
        a3 >= 1 && cache_entries(cache_a).size >= 1)

  puts "\n== Relative CacheRootDirectory is anchored to the config location =="
  rel_dir = File.join(project_a, 'n')
  FileUtils.mkdir_p(rel_dir)
  write(File.join(rel_dir, '.rubocop.yml'), <<~YAML)
    inherit_from: #{shared.inspect}
    AllCops:
      CacheRootDirectory: relative_cache
  YAML
  rel_file = File.join(rel_dir, 'e.rb')
  write(rel_file, SOURCE)
  rel_root = cache_root_for(rel_file, RuboCop::ConfigStore.new)
  expected_rel = File.join(rel_dir, 'relative_cache', 'rubocop_cache')
  puts "relative => #{rel_root}"
  check('relative root anchored next to its config file', rel_root == expected_rel)
end

puts "\n#{'=' * 60}"
if $failures.empty?
  puts 'ALL CHECKS PASSED'
  exit 0
else
  puts "#{$failures.size} CHECK(S) FAILED:"
  $failures.each { |f| puts "  - #{f}" }
  exit 1
end
