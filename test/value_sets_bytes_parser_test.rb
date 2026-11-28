# frozen_string_literal: true

require File.expand_path("#{File.dirname(__FILE__)}/test_helper")

require 'activerecord-import/value_sets_parser'

describe ActiveRecord::Import::ValueSetsBytesParser do
  context "#parse - computing insert value sets" do
    let(:parser) { ActiveRecord::Import::ValueSetsBytesParser }
    let(:base_sql) { "INSERT INTO atable (a,b,c)" }
    let(:values) { ["(1,2,3)", "(2,3,4)", "(3,4,5)"] }

    context "when the max allowed bytes is 30 and the base SQL is 26 bytes" do
      it "should raise ActiveRecord::Import::ValueSetTooLargeError" do
        error = assert_raises ActiveRecord::Import::ValueSetTooLargeError do
          parser.parse values, reserved_bytes: base_sql.size, max_bytes: 30
        end
        assert_match(/33 bytes exceeds the max allowed for an insert \[30\]/, error.message)
      end
    end

    context "when the max allowed bytes is 33 and the base SQL is 26 bytes" do
      it "should return 3 value sets when given 3 value sets of 7 bytes a piece" do
        value_sets = parser.parse values, reserved_bytes: base_sql.size, max_bytes: 33
        assert_equal 3, value_sets.size
      end
    end

    context "when the max allowed bytes is 40 and the base SQL is 26 bytes" do
      it "should return 3 value sets when given 3 value sets of 7 bytes a piece" do
        value_sets = parser.parse values, reserved_bytes: base_sql.size, max_bytes: 40
        assert_equal 3, value_sets.size
      end
    end

    context "when the max allowed bytes is 41 and the base SQL is 26 bytes" do
      it "should return 2 value sets when given 2 value sets of 7 bytes a piece" do
        value_sets = parser.parse values, reserved_bytes: base_sql.size, max_bytes: 41
        assert_equal 2, value_sets.size
      end
    end

    context "when the max allowed bytes is 48 and the base SQL is 26 bytes" do
      it "should return 2 value sets when given 2 value sets of 7 bytes a piece" do
        value_sets = parser.parse values, reserved_bytes: base_sql.size, max_bytes: 48
        assert_equal 2, value_sets.size
      end
    end

    context "when the max allowed bytes is 49 and the base SQL is 26 bytes" do
      it "should return 1 value sets when given 1 value sets of 7 bytes a piece" do
        value_sets = parser.parse values, reserved_bytes: base_sql.size, max_bytes: 49
        assert_equal 1, value_sets.size
      end
    end

    context "when the max allowed bytes is 999999 and the base SQL is 26 bytes" do
      it "should return 1 value sets when given 1 value sets of 7 bytes a piece" do
        value_sets = parser.parse values, reserved_bytes: base_sql.size, max_bytes: 999_999
        assert_equal 1, value_sets.size
      end
    end

    it "should properly build insert value set based on max packet allowed" do
      values = [
        "('1','2','3')",
        "('4','5','6')",
        "('7','8','9')"
      ]

      base_sql_size_in_bytes = 15
      max_bytes = 30

      value_sets = parser.parse values, reserved_bytes: base_sql_size_in_bytes, max_bytes: max_bytes
      assert_equal 3, value_sets.size, 'Three value sets were expected!'

      # Each element in the value_sets array must be an array
      value_sets.each_with_index do |e, i|
        assert_kind_of Array, e, "Element #{i} was expected to be an Array!"
      end

      # Each element in the values array should have a 1:1 correlation to the elements
      # in the returned value_sets arrays
      assert_equal values[0], value_sets[0].first
      assert_equal values[1], value_sets[1].first
      assert_equal values[2], value_sets[2].first
    end

    context "data contains multi-byte chars" do
      it "should properly build insert value set based on max packet allowed" do
        # each accented e should be 2 bytes, so each entry is 6 bytes instead of 5
        values = [
          "('é')",
          "('é')"
        ]

        base_sql_size_in_bytes = 15
        max_bytes = 26

        value_sets = parser.parse values, reserved_bytes: base_sql_size_in_bytes, max_bytes: max_bytes

        assert_equal 2, value_sets.size, 'Two value sets were expected!'
      end
    end
  end

  context "#parse - reporting oversized value sets" do
    let(:parser) { ActiveRecord::Import::ValueSetsBytesParser }

    # 2 + 10 + 3 (中 is 3 UTF-8 bytes) + 2 (é is 2 UTF-8 bytes), with 3 bytes of
    # fixed overhead per insert and a 12 byte maximum per insert.
    let(:values) { ["aa", "abcdefghij", "中", "é"] }
    let(:options) { { reserved_bytes: 3, max_bytes: 12 } }

    it "raises without the mode selected, failing the whole parse" do
      error = assert_raises ActiveRecord::Import::ValueSetTooLargeError do
        parser.parse values, options
      end
      assert_equal 13, error.size
      assert_match(/13 bytes exceeds the max allowed for an insert \[12\]/, error.message)
    end

    it "reports the original index of the oversized value and keeps the rest in order" do
      value_sets = parser.parse values, options.merge(on_oversized: :skip)

      assert_equal [1], value_sets.oversized_indices
      assert_equal [["aa", "中", "é"]], value_sets.to_a
      assert_equal ["aa", "中", "é"], value_sets.first
    end

    it "keeps every planned batch within the byte budget including separators and overhead" do
      value_sets = parser.parse values, options.merge(on_oversized: :skip)

      value_sets.each do |value_set|
        planned_bytes = 3 + value_set.sum(&:bytesize) + (value_set.size - 1)
        assert_operator planned_bytes, :<=, 12, "batch #{value_set.inspect} exceeds the budget"
      end
    end

    it "measures the budget in bytes, not characters" do
      # "中" is 3 bytes but 1 character: "aa" + "中" + "中" is 8 bytes plus 2
      # separators and 3 of overhead, 13 in all, so the last one needs its own
      # batch even though it would fit by character count.
      value_sets = parser.parse ["aa", "中", "中"], options.merge(on_oversized: :skip)

      assert_equal [], value_sets.oversized_indices
      assert_equal [["aa", "中"], ["中"]], value_sets.to_a
    end

    it "returns an Array of value sets so existing callers are unaffected" do
      value_sets = parser.parse values, options.merge(on_oversized: :skip)

      assert_kind_of Array, value_sets
      assert_equal [["aa", "中", "é"]], value_sets
      assert_equal 1, value_sets.size
      assert_equal [1], value_sets[:oversized]
      assert_equal [["aa", "中", "é"]], value_sets[:value_sets]
    end

    it "reports every position when all the values are oversized" do
      value_sets = parser.parse ["abcdefghijklmn"], options.merge(on_oversized: :skip)

      assert_equal [], value_sets.to_a
      assert_equal [0], value_sets.oversized_indices
    end

    it "accepts the alternate entry point" do
      value_sets = parser.parse_with_oversized values, options

      assert_equal [1], value_sets.oversized_indices
      assert_equal [["aa", "中", "é"]], value_sets.to_a
    end

    it "accepts :report, :ignore and booleans as the skip mode" do
      [{ on_oversized: :report }, { on_oversized: true }, { oversized: true }, { skip_oversized: true }].each do |extra|
        value_sets = parser.parse values, options.merge(extra)
        assert_equal [1], value_sets.oversized_indices, "for #{extra.inspect}"
      end
    end

    it "still raises when the mode is :raise" do
      assert_raises ActiveRecord::Import::ValueSetTooLargeError do
        parser.parse values, options.merge(on_oversized: :raise)
      end
    end

    it "raises on an unknown mode" do
      assert_raises ArgumentError do
        parser.parse values, options.merge(on_oversized: :bogus)
      end
    end
  end
end
