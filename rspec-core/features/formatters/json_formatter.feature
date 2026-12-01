Feature: The JSON formatter

  Scenario: Formatting example names for retry
    Given a file named "various_spec.rb" with:
    """ruby
    RSpec.describe "Various" do
      it "fails" do
        expect("fail").to eq("succeed")
      end

      it "succeeds" do
        expect("succeed").to eq("succeed")
      end

      it "pends"
    end
    """
    When I run `rspec various_spec.rb --format j`
    Then the output should contain all of these:
          |"summary_line":"3 examples, 1 failure, 1 pending"|
          |"examples":[                                     |
          |"description":"fails"                             |
          |"full_description":"Various fails"                |
          |"status":"failed"                                 |
          |"file_path":"./various_spec.rb"                   |
          |"line_number":2                                   |
          |"exception":{                                     |
          |"class":"RSpec::Expectations::ExpectationNotMetError"|

    And the exit status should be 1

  Scenario: Errors that occur outside of examples are reported as structured data
    Given a file named "broken_spec.rb" with:
    """ruby
    RSpec.describe "Never defined" do
      it("never runs") { }
    end

    boom
    """
    When I run `rspec broken_spec.rb --format json`
    Then the output should contain all of these:
          |"errors_outside_of_examples":[{                            |
          |"sequence":1                                               |
          |"phase":"load"                                             |
          |"source":"An error occurred while loading ./broken_spec.rb."|
          |"class":"NameError"                                        |
    And the output should contain all of these:
          |"summary_line":"0 examples, 0 failures, 1 error occurred outside of examples"|
          |"examples":[]                                                              |
    And the exit status should be 1
