$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))
$LOAD_PATH.unshift(File.expand_path("../test", __dir__))
$LOAD_PATH.unshift(File.expand_path("test-support", __dir__))

# Stub bundler/setup (the offline environment can't resolve the Gemfile).
module Kernel
  alias_method :__original_require, :require
  def require(name)
    return true if name == "bundler/setup"
    __original_require(name)
  end
end

# Stub the "warning" gem, which isn't installed in this offline environment.
module Warning
  def self.process(*, **)
  end
end unless Warning.respond_to?(:process)

load File.expand_path("../test/plugin/mirroring_restorable_test.rb", __dir__)
