require "spec_helper"

describe Dotenv::Diff do
  describe "#revert" do
    let(:all_keys) do
      %w[
        GSB_BUILD_TIER GSB_TRACE_LEVEL GSB_UNRELATED GSB_EMPTY_OLD GSB_EMPTY_ADDED
        GSB_MISSING GSB_REMOVED GSB_RECREATED
      ]
    end

    before do
      all_keys.each { |key| ENV.delete(key) }
      ENV["GSB_BUILD_TIER"] = "old"
    end

    after do
      all_keys.each { |key| ENV.delete(key) }
      Dotenv.instrumenter = nil
    end

    def worker_diff
      Dotenv::Diff.new do
        Dotenv.update(
          {"GSB_BUILD_TIER" => "new", "GSB_TRACE_LEVEL" => "on"},
          overwrite: true
        )
      end
    end

    it "removes verified additions and records overlapping conflicts" do
      diff = worker_diff
      ENV["GSB_BUILD_TIER"] = "later"
      ENV["GSB_UNRELATED"] = "keep"

      result = diff.revert

      expect(ENV.key?("GSB_TRACE_LEVEL")).to be(false)
      expect(ENV["GSB_BUILD_TIER"]).to eq("later")
      expect(ENV["GSB_UNRELATED"]).to eq("keep")
      expect(result.conflict_keys).to eq(["GSB_BUILD_TIER"])
      expect(result.removed).to eq(["GSB_TRACE_LEVEL"])
      expect(result.restored).to eq("GSB_TRACE_LEVEL" => nil)
      expect(result.partial?).to be(true)

      conflict = result.conflicts.first
      expect(conflict.key).to eq("GSB_BUILD_TIER")
      expect(conflict.old_value).to eq("old")
      expect(conflict.applied_value).to eq("new")
      expect(conflict.current_value).to eq("later")
      expect(conflict.reason).to eq(:modified)
    end

    it "builds a checked plan without changing ENV" do
      diff = worker_diff
      ENV["GSB_BUILD_TIER"] = "later"

      plan = diff.plan

      expect(plan).to be_dry_run
      expect(plan.conflict_keys).to eq(["GSB_BUILD_TIER"])
      expect(plan.revertible_keys).to eq(["GSB_TRACE_LEVEL"])
      expect(ENV["GSB_TRACE_LEVEL"]).to eq("on")
    end

    it "supports a reject-all policy that inspects reversible keys without applying them" do
      diff = worker_diff
      ENV["GSB_BUILD_TIER"] = "later"

      result = diff.revert(on_conflict: :reject)

      expect(result.rejected?).to be(true)
      expect(result.applied?).to be(false)
      expect(result.revertible_keys).to eq(["GSB_TRACE_LEVEL"])
      expect(ENV["GSB_TRACE_LEVEL"]).to eq("on")
      expect(ENV["GSB_BUILD_TIER"]).to eq("later")
    end

    it "raises a conflict error from revert! without changing reversible keys" do
      diff = worker_diff
      ENV["GSB_BUILD_TIER"] = "later"

      expect { diff.revert! }.to raise_error(Dotenv::Diff::ConflictError) do |error|
        expect(error.result.conflict_keys).to eq(["GSB_BUILD_TIER"])
      end
      expect(ENV["GSB_TRACE_LEVEL"]).to eq("on")
      expect(ENV["GSB_BUILD_TIER"]).to eq("later")
    end

    it "treats an empty string as present and a missing key as absent" do
      ENV["GSB_EMPTY_OLD"] = ""
      diff = Dotenv::Diff.new do
        Dotenv.update(
          {"GSB_EMPTY_OLD" => "new", "GSB_EMPTY_ADDED" => ""},
          overwrite: true
        )
      end

      result = diff.revert

      expect(ENV.key?("GSB_EMPTY_OLD")).to be(true)
      expect(ENV["GSB_EMPTY_OLD"]).to eq("")
      expect(ENV.key?("GSB_EMPTY_ADDED")).to be(false)
      expect(result.conflicts).to be_empty
      expect(result.restored["GSB_EMPTY_OLD"]).to eq("")
      expect(result.removed).to eq(["GSB_EMPTY_ADDED"])
    end

    it "reports an external deletion of a key changed by the diff" do
      diff = Dotenv::Diff.new do
        Dotenv.update({"GSB_MISSING" => "new"}, overwrite: true)
      end
      ENV.delete("GSB_MISSING")

      result = diff.revert

      expect(ENV.key?("GSB_MISSING")).to be(false)
      expect(result.conflicts.first.reason).to eq(:missing)
    end

    it "restores a verified deletion and reports a recreated key as a conflict" do
      ENV["GSB_REMOVED"] = "old value"
      removed_diff = Dotenv::Diff.new { ENV.delete("GSB_REMOVED") }

      removed_result = removed_diff.revert

      expect(ENV["GSB_REMOVED"]).to eq("old value")
      expect(removed_result.restored["GSB_REMOVED"]).to eq("old value")

      ENV["GSB_RECREATED"] = "old value"
      recreated_diff = Dotenv::Diff.new { ENV.delete("GSB_RECREATED") }
      ENV["GSB_RECREATED"] = "external value"

      recreated_result = recreated_diff.revert

      expect(ENV["GSB_RECREATED"]).to eq("external value")
      expect(recreated_result.conflicts.first.reason).to eq(:recreated)
    end

    describe "Dotenv.revert" do
      it "publishes the diff and result in the revert instrumentation payload" do
        instrumenter_class = Class.new do
          attr_reader :events

          def initialize
            @events = []
          end

          def instrument(name, payload = {}, &block)
            @events << [name, payload]
            block&.call(payload)
          end
        end
        instrumenter = instrumenter_class.new
        Dotenv.instrumenter = instrumenter

        diff = worker_diff
        ENV["GSB_BUILD_TIER"] = "later"
        result = Dotenv.revert(diff)

        expect(result.conflict_keys).to eq(["GSB_BUILD_TIER"])
        name, payload = instrumenter.events.last
        expect(name).to eq("revert.dotenv")
        expect(payload[:diff]).to eq(diff)
        expect(payload[:result]).to eq(result)
      end
    end
  end
end
