# frozen_string_literal: true

# Paste-ready CI tag derivation for a project that tags work groups with
# `work: :io` and wants a `slow` filter for CI sharding.
#
# Enable it either in `.rspec`:
#     --require spec/support/ci_slow_tags.rb
# or on the CLI / in CI:
#     rspec -r spec/support/ci_slow_tags.rb --tag slow
#
# Precedence: an explicit `slow: false` on a `describe`/`context`/`it`
# wins over the derived value. RSpec applies derived metadata blocks after
# user metadata is merged, so the block must opt out explicitly instead of
# unconditionally assigning `metadata[:slow] = true`.

RSpec.configure do |config|
  config.define_derived_metadata do |metadata|
    next unless metadata[:work] == :io

    if metadata.key?(:slow) && !metadata[:slow]
      # Explicit cancellation, e.g. RSpec.describe "fast IO branch", slow: false
      next
    end

    metadata[:slow] = true
  end

  # Optional: CI hooks that only schedule for slow examples. Hook filters are
  # matched against the example metadata snapshot at run time, so the
  # derivation above must run before examples are defined (it does: derived
  # metadata is applied while groups/examples are created, and `-r` files
  # load before spec files).
  #
  # config.before(:each, slow: true) do |example|
  #   # e.g. record timing / route to the slow CI shard marker
  # end
end
