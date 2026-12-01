$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))
$LOAD_PATH.unshift(File.expand_path("../test", __dir__))
$LOAD_PATH.unshift(File.expand_path("test-support", __dir__))
module Kernel
  alias_method :__original_require, :require
  def require(name)
    return true if name == "bundler/setup"
    __original_require(name)
  end
end
module Warning
  def self.process(*, **)
  end
end unless Warning.respond_to?(:process)

allow = %w[
  test/shrine_test.rb test/uploaded_file_test.rb test/storage/file_system_test.rb
  test/plugin/mirroring_test.rb test/plugin/mirroring_restorable_test.rb
  test/plugin/fallback_storage_test.rb test/plugin/atomic_helpers_test.rb
  test/plugin/add_metadata_test.rb test/plugin/default_storage_test.rb
  test/plugin/delete_raw_test.rb test/plugin/dynamic_storage_test.rb
  test/plugin/multi_cache_test.rb test/plugin/keep_files_test.rb
]
files = allow.flat_map { |pattern| Dir[File.expand_path("../#{pattern}", __dir__)] }.sort.uniq
files.each { |f| load f }
