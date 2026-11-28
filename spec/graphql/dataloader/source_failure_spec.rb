# frozen_string_literal: true
require "spec_helper"

describe GraphQL::Dataloader::Source do
  # A source whose backend can reject individual keys while still returning
  # values for the rest of the batch.
  class PartialFailureSource < GraphQL::Dataloader::Source
    class RecordNotFound < GraphQL::ExecutionError
      def initialize(key)
        super("No record for key: #{key}")
      end
    end

    def initialize(records, fetch_log: nil)
      @records = records
      @fetch_log = fetch_log
    end

    def fetch(keys)
      @fetch_log&.concat(keys)
      keys.map do |key|
        if @records.key?(key)
          @records[key]
        else
          # Explicit per-key failure: only this key fails.
          failure(RecordNotFound.new(key))
        end
      end
    end
  end

  # A source whose `#fetch` blows up for the whole batch (legacy behavior).
  class WholeBatchFailureSource < GraphQL::Dataloader::Source
    class Boom < StandardError; end

    def fetch(keys)
      raise Boom, "whole batch failed: #{keys.inspect}"
    end
  end

  describe "Source::Failure" do
    it "requires an Exception" do
      err = assert_raises(ArgumentError) do
        GraphQL::Dataloader::Source::Failure.new("not an error")
      end
      assert_includes err.message, "expects an Exception"
    end

    it "exposes the wrapped error" do
      error = RuntimeError.new("oops")
      failure = GraphQL::Dataloader::Source::Failure.new(error)
      assert_same error, failure.error
    end
  end

  describe "#load with per-key failures" do
    it "returns values for successful keys and raises only for the failed key" do
      dataloader = GraphQL::Dataloader.new
      fetch_log = []
      source = dataloader.with(PartialFailureSource, { 1 => "one", 3 => "three" }, fetch_log: fetch_log)

      result = nil
      dataloader.append_job do
        # All three keys are requested together in one batch.
        result = [1, 2, 3].map do |key|
          begin
            source.load(key)
          rescue GraphQL::ExecutionError => err
            err
          end
        end
      end
      dataloader.run

      assert_equal ["one", PartialFailureSource::RecordNotFound.new(2).message, "three"],
        result.map { |v| v.is_a?(Exception) ? v.message : v }
      assert_kind_of PartialFailureSource::RecordNotFound, result[1]
      # Only one fetch happened for the whole batch.
      assert_equal [1, 2, 3], fetch_log
    end

    it "caches per-key failures like successful results" do
      dataloader = GraphQL::Dataloader.new
      fetch_log = []
      source = dataloader.with(PartialFailureSource, { 1 => "one" }, fetch_log: fetch_log)

      outcomes = []
      dataloader.append_job do
        2.times do
          outcomes << begin
            source.load(2)
          rescue GraphQL::ExecutionError => err
            err.message
          end
        end
        # A good key referenced twice is fetched only once too.
        outcomes << source.load(1)
        outcomes << source.load(1)
      end
      dataloader.run

      assert_equal ["No record for key: 2", "No record for key: 2", "one", "one"], outcomes
      assert_equal [2, 1], fetch_log
    end

    it "works with load_all, raising at the failed key's position when read" do
      dataloader = GraphQL::Dataloader.new
      source = dataloader.with(PartialFailureSource, { 1 => "one", 3 => "three" })

      loaded = nil
      dataloader.append_job do
        values = source.load_all([1, 2, 3])
        loaded = values.map { |v| v }
      end
      # load_all calls result_for for each key, so the failure raises inside the job.
      err = assert_raises(GraphQL::ExecutionError) { dataloader.run }
      assert_equal "No record for key: 2", err.message
      assert_nil loaded
    end

    it "works with request/request_all" do
      dataloader = GraphQL::Dataloader.new
      source = dataloader.with(PartialFailureSource, { 1 => "one", 3 => "three" })

      result = nil
      dataloader.append_job do
        reqs = [1, 2, 3].map { |k| source.request(k) }
        result = reqs.map do |req|
          begin
            req.load
          rescue GraphQL::ExecutionError => err
            err.message
          end
        end
      end
      dataloader.run

      assert_equal ["one", "No record for key: 2", "three"], result
    end

    it "raises from request_all at the failed key's position" do
      plain_error_source = Class.new(GraphQL::Dataloader::Source) do
        define_method(:fetch) do |keys|
          keys.map { |k| k == 2 ? failure(RuntimeError.new("denied: #{k}")) : "ok-#{k}" }
        end
      end

      dataloader_class = Class.new(GraphQL::Dataloader)
      err = assert_raises(RuntimeError) do
        dataloader_class.with_dataloading do |dl|
          dl.with(plain_error_source).request_all([1, 2, 3]).load
        end
      end
      assert_equal "denied: 2", err.message
    end

    it "keeps the legacy whole-batch exception rule when fetch raises" do
      dataloader = GraphQL::Dataloader.new
      source = dataloader.with(WholeBatchFailureSource)

      errors = []
      dataloader.append_job do
        # Request both keys first so they land in one batch.
        requests = [1, 2].map { |key| source.request(key) }
        requests.each_with_index do |req, idx|
          begin
            req.load
          rescue WholeBatchFailureSource::Boom => err
            errors << [idx + 1, err.message]
          end
        end
      end
      dataloader.run

      assert_equal [[1, "whole batch failed: [1, 2]"], [2, "whole batch failed: [1, 2]"]], errors
    end
  end

  describe "error propagation through GraphQL execution" do
    class PerKeyFailureSchema < GraphQL::Schema
      class RecordSource < GraphQL::Dataloader::Source
        RECORDS = {
          "a" => "value-a",
          "b" => "value-b",
        }

        def fetch(keys)
          keys.map do |key|
            if RECORDS.key?(key)
              RECORDS[key]
            else
              failure(GraphQL::ExecutionError.new("missing record: #{key}"))
            end
          end
        end
      end

      class Query < GraphQL::Schema::Object
        field :record, String, null: true do
          argument :key, String
        end

        def record(key:)
          dataloader.with(RecordSource).load(key)
        end

        field :record_via, String, null: true do
          argument :key, String
        end

        def record_via(key:)
          req = dataloader.with(RecordSource).request(key)
          req.load
        end
      end

      query(Query)
      use GraphQL::Dataloader
    end

    it "puts the error on the failed field's path and keeps sibling data" do
      result = PerKeyFailureSchema.execute(<<~GRAPHQL)
        {
          good: record(key: "a")
          bad: record(key: "x")
          alsoGood: record(key: "b")
          viaRequest: recordVia(key: "x")
        }
      GRAPHQL

      expected = {
        "good" => "value-a",
        "bad" => nil,
        "alsoGood" => "value-b",
        "viaRequest" => nil,
      }
      assert_equal expected, result.to_h["data"]
      assert_equal [
        {
          "message" => "missing record: x",
          "locations" => [{ "line" => 3, "column" => 3 }],
          "path" => ["bad"],
        },
        {
          "message" => "missing record: x",
          "locations" => [{ "line" => 5, "column" => 3 }],
          "path" => ["viaRequest"],
        },
      ], result.to_h["errors"]
    end

    it "isolates the bad key to one query in a multiplex while the other succeeds" do
      results = PerKeyFailureSchema.multiplex([
        { query: '{ good: record(key: "a") bad: record(key: "x") }' },
        { query: '{ first: record(key: "a") second: record(key: "b") }' },
      ])

      assert_equal({ "good" => "value-a", "bad" => nil }, results[0]["data"])
      assert_equal(
        [{ "message" => "missing record: x", "path" => ["bad"], "locations" => [{ "line" => 1, "column" => 26 }] }],
        results[0]["errors"]
      )

      refute results[1].key?("errors")
      assert_equal({ "first" => "value-a", "second" => "value-b" }, results[1]["data"])
    end

    it "does not fetch an already-loaded good key a second time across the multiplex" do
      fetch_calls = []
      record_source_class = Class.new(GraphQL::Dataloader::Source) do
        define_singleton_method(:fetch_log) { fetch_calls }

        def fetch(keys)
          self.class.fetch_log << keys
          keys.map { |k| k == "bad" ? failure(GraphQL::ExecutionError.new("missing record: #{k}")) : "value-#{k}" }
        end
      end

      query_type = Class.new(GraphQL::Schema::Object) do
        graphql_name "Query"
        field :record, String, null: true do
          argument :key, String
        end

        define_method(:record) do |key:|
          dataloader.with(record_source_class).load(key)
        end
      end

      schema = Class.new(GraphQL::Schema) do
        use GraphQL::Dataloader
        query(query_type)
      end

      results = schema.multiplex([
        { query: '{ a: record(key: "a") bad: record(key: "bad") }' },
        { query: '{ aAgain: record(key: "a") b: record(key: "b") }' },
      ])

      assert_equal({ "a" => "value-a", "bad" => nil }, results[0]["data"])
      assert_equal ["missing record: bad"], results[0]["errors"].map { |e| e["message"] }
      assert_equal({ "aAgain" => "value-a", "b" => "value-b" }, results[1]["data"])
      refute results[1].key?("errors")

      # Both queries share one Source instance: all keys batch together and
      # the repeated good key ("a") is not fetched again.
      assert_equal [["a", "bad", "b"]], fetch_calls
    end
  end
end
