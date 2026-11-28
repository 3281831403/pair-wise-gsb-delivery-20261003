# frozen_string_literal: true
require "spec_helper"

describe GraphQL::Dataloader::Source do
  class FailsToLoadSource < GraphQL::Dataloader::Source
    def fetch(keys)
      dataloader.with(FailsToLoadSource).load_all(keys)
    end
  end

  if testing_rails?
    describe "with field configuration shorthands" do
      include VulfpeckSchemaHelpers
      it "calls the configured source" do
        exec_next_only("Only exec-next uses these configs")
        result = exec_query("{ bandsCount albumsCount }")
        assert_equal 4, result["data"]["bandsCount"]
        assert_equal 6, result["data"]["albumsCount"]
      end
    end
  end

  it "raises an error when it tries too many times to sync" do
    dl = GraphQL::Dataloader.new
    dl.append_job { dl.with(FailsToLoadSource).load(1) }
    err = assert_raises RuntimeError do
      dl.run
    end
    expected_message = "FailsToLoadSource#sync tried 1000 times to load pending keys ([1]), but they still weren't loaded. There is likely a circular dependency."
    assert_equal expected_message, err.message

    dl = GraphQL::Dataloader.new(fiber_limit: 10000)
    dl.append_job { dl.with(FailsToLoadSource).load(1) }
    err = assert_raises RuntimeError do
      dl.run
    end
    expected_message = "FailsToLoadSource#sync tried 1000 times to load pending keys ([1]), but they still weren't loaded. There is likely a circular dependency or `fiber_limit: 10000` is set too low."
    assert_equal expected_message, err.message
  end

  it "is pending when waiting for false and nil" do
    dl = GraphQL::Dataloader.new
    dl.with(FailsToLoadSource).request(nil)

    source_cache = dl.instance_variable_get(:@source_cache)
    source_cache_for_source = source_cache[FailsToLoadSource]

    # The value of this changed in Ruby 3.3.3, see https://bugs.ruby-lang.org/issues/20180
    # In previous versions, it was `[{}]`, but now it's `[]`
    empty_execution_next_key = [*[]]
    source_inst = source_cache_for_source[empty_execution_next_key]
    assert_instance_of FailsToLoadSource, source_inst, "The cache includes a pending source (#{source_cache_for_source.inspect})"
    assert source_inst.pending?
  end

  class CustomKeySource < GraphQL::Dataloader::Source
    def result_key_for(record)
      record[:id]
    end

    def fetch(records)
      records.map { |r| r[:value] * 10 }
    end
  end

  it "uses a custom key when configured" do
    values = nil

    GraphQL::Dataloader.with_dataloading do |dl|
      first_req = dl.with(CustomKeySource).request({ id: 1, value: 10 })
      second_rec = dl.with(CustomKeySource).request({ id: 2, value: 20 })
      third_rec = dl.with(CustomKeySource).request({id: 1, value: 30 })

      values = [
        first_req.load,
        second_rec.load,
        third_rec.load
      ]
    end

    # There wasn't a `300` because the third requested value was de-duped to the first one.
    assert_equal [100, 200, 100], values
  end

  class NoDataloaderSchema < GraphQL::Schema
    class ThingSource < GraphQL::Dataloader::Source
      def fetch(ids)
        ids.map { |id| { name: "Thing-#{id}" } }
      end
    end

    class Thing < GraphQL::Schema::Object
      field :name, String
    end

    class Query < GraphQL::Schema::Object
      field :thing, Thing, resolve_batch: true do
        argument :id, ID
      end

      def self.thing(objects, context, id:)
        context.dataload_all(ThingSource, Array.new(objects.size, id))
      end

      def thing(id:)
        context.dataload(ThingSource, id)
      end
    end
    query(Query)
  end

  it "raises an error when used without a dataloader" do
    err = assert_raises GraphQL::Error do
      NoDataloaderSchema.execute("{ thing(id: 1) { name } }")
    end

    expected_message = exec_next_error_message "Query.thing", "GraphQL::Dataloader is not running -- add `use GraphQL::Dataloader` to your schema to use Dataloader sources."
    assert_equal expected_message, err.message
  end

  describe "#invalidate" do
    class MutableSource < GraphQL::Dataloader::Source
      class << self
        attr_accessor :values, :fetches
      end

      self.values = {}
      self.fetches = []

      def fetch(keys)
        self.class.fetches << keys.dup
        keys.map { |k| self.class.values[k] }
      end
    end

    before do
      MutableSource.values = { "a" => "a-1", "b" => "b-1" }
      MutableSource.fetches = []
    end

    it "removes only the given keys" do
      dl = GraphQL::Dataloader.new
      source = MutableSource.new
      source.setup(dl)
      source.merge("a" => "a-1", "b" => "b-1", "c" => "c-1")
      assert_equal ["b"], source.invalidate(["b", "missing"])
      assert_equal({ "a" => "a-1", "c" => "c-1" }, source.results)
    end

    it "clears every key when nil is given" do
      dl = GraphQL::Dataloader.new
      source = MutableSource.new
      source.setup(dl)
      source.merge("a" => "a-1", "b" => "b-1")
      assert_equal ["a", "b"], source.invalidate(nil).sort
      assert_equal({}, source.results)
    end

    it "loads fresh values for invalidated keys, keeping other values cached" do
      results = GraphQL::Dataloader.with_dataloading do |dl|
        source = dl.with(MutableSource)
        first_a = source.load("a")
        first_b = source.load("b")
        MutableSource.values["a"] = "a-2"
        source.invalidate(["a"])
        [first_a, first_b, source.load("a"), source.load("b")]
      end

      assert_equal ["a-1", "b-1", "a-2", "b-1"], results
      # `b` was fetched once; `a` was fetched again after invalidation, but
      # `b` was never re-fetched.
      assert_equal [["a"], ["b"], ["a"]], MutableSource.fetches
    end

    it "doesn't let an in-flight fetch overwrite a key invalidated while it ran" do
      stale_written = false
      source_class = Class.new(GraphQL::Dataloader::Source) do
        class << self
          attr_accessor :fetch_count
        end
        self.fetch_count = 0

        def fetch(keys)
          self.class.fetch_count += 1
          first_fetch = self.class.fetch_count == 1
          keys.map do |k|
            if first_fetch
              # Simulate an external write landing mid-fetch, plus a declared invalidation:
              invalidate([k])
            end
            "value-#{k}-#{self.class.fetch_count}"
          end
        end
      end

      value = GraphQL::Dataloader.with_dataloading do |dl|
        source = dl.with(source_class)
        # The first fetch returns a "stale" value, but since the key was invalidated
        # while it was running, the value is thrown away and re-fetched:
        source.load(:x)
      end

      # The second fetch is the one whose value is used:
      assert_equal "value-x-2", value
      assert_equal 2, source_class.fetch_count
    end
  end
end
