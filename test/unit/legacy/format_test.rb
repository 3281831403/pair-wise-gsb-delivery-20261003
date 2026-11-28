# frozen_string_literal: true

require "test_helper"

module SolidCache
  module Legacy
    class FormatTest < ActiveSupport::TestCase
      setup do
        @coder = Object.new
        def @coder.load(payload)
          raise "cannot decode" if payload.include?("BROKEN")
          ActiveSupport::Cache::Entry.new(payload.sub("v0|", ""))
        end
        @format = Format.new(name: "v0", signature: "v0|", coder: @coder)
      end

      test "matches values carrying its signature" do
        assert_equal true, @format.match?("v0|payload".b)
        assert_not @format.match?("v1|payload".b)
        assert_not @format.match?(nil)
        assert_not @format.match?(123)
      end

      test "coerces the signature to a binary string" do
        format = Format.new(name: "v0", signature: "v0|", coder: @coder)
        assert_equal Encoding::BINARY, format.signature.encoding
        assert_equal :v0, format.name
      end

      test "rejects an empty signature" do
        error = assert_raises(ArgumentError) do
          Format.new(name: "v0", signature: "", coder: @coder)
        end
        assert_match(/signature cannot be empty/, error.message)
      end

      test "load decodes a valid entry" do
        entry = @format.load("v0|value".b)
        assert_instance_of ActiveSupport::Cache::Entry, entry
        assert_equal "value", entry.value
      end

      test "load wraps decoding failures in CorruptEntryError and keeps the key" do
        error = assert_raises(CorruptEntryError) do
          @format.load("v0|BROKEN".b, key: "abc")
        end
        assert_equal "abc", error.key
        assert_match(/Could not decode legacy/, error.message)
        assert_kind_of Legacy::Error, error
      end

      test "load works without a key" do
        entry = @format.load("v0|value".b)
        assert_equal "value", entry.value
      end
    end
  end
end