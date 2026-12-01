root = File.expand_path("../..", __dir__)
$LOAD_PATH.unshift(File.join(root, "lib"))
$LOAD_PATH.unshift(File.join(root, "test"))

require "minitest/autorun"
require "minitest/pride"

MiniTest = Minitest unless defined?(MiniTest)
require "mocha/minitest"

require "shrine"

Shrine.logger = Logger.new(nil)

Mocha.configure { |config| config.stubbing_non_existent_method = :prevent }

require "./test/support/shrine_helper"
require "./test/support/file_helper"
require "./test/support/logging_helper"
