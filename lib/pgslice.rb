# dependencies
require "pg"
require "thor"

# stdlib
require "cgi"
require "time"
require "uri"

# modules
require_relative "pgslice/helpers"
require_relative "pgslice/table"
require_relative "pgslice/version"

# fill engine
require_relative "pgslice/fill/key"
require_relative "pgslice/fill/conditions"
require_relative "pgslice/fill/statement"
require_relative "pgslice/fill/progress"
require_relative "pgslice/fill/executor"
require_relative "pgslice/fill/plan"
require_relative "pgslice/fill/numeric_plan"
require_relative "pgslice/fill/composite_plan"

# commands
require_relative "pgslice/cli"
require_relative "pgslice/cli/add_partitions"
require_relative "pgslice/cli/analyze"
require_relative "pgslice/cli/fill"
require_relative "pgslice/cli/prep"
require_relative "pgslice/cli/swap"
require_relative "pgslice/cli/unprep"
require_relative "pgslice/cli/unswap"
