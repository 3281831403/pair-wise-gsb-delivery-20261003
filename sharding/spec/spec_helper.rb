RSpec.configure do |config|
  # diff/lcs is not installed in this environment; disable the external differ
  # so failure rendering does not depend on an optional gem.
  config.expect_with :rspec do |expectations|
    expectations.max_formatted_output_length = nil
  end
end
