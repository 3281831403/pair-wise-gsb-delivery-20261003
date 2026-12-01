# Minimal stand-in for the "warning" gem used by test/test_helper.rb.
module Warning
  def self.process(*, **)
    # ignore the warning-action block in the offline test environment
  end
end
