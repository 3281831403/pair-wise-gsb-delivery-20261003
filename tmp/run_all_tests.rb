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

Dir[File.expand_path("../test/**/*_test.rb", __dir__)].sort.each { |f| load f }
