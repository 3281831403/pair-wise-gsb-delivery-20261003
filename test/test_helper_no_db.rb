$LOAD_PATH.unshift File.expand_path("../lib", __dir__)

require "pgslice"
require "minitest/autorun"

PgSlice::CLI.exit_on_failure = false
