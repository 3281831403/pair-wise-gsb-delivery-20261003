# frozen_string_literal: true

require File.expand_path('../test_helper', __FILE__)

describe ".synchronize" do
  let(:topics) { Generate(3, :topics) }
  let(:titles) { %w(one two three) }

  setup do
    # update records outside of ActiveRecord knowing about it
    Topic.connection_pool.with_connection do |conn|
      conn.execute( "UPDATE #{Topic.table_name} SET title='#{titles[0]}_haha' WHERE id=#{topics[0].id}", "Updating record 1 without ActiveRecord" )
      conn.execute( "UPDATE #{Topic.table_name} SET title='#{titles[1]}_haha' WHERE id=#{topics[1].id}", "Updating record 2 without ActiveRecord" )
      conn.execute( "UPDATE #{Topic.table_name} SET title='#{titles[2]}_haha' WHERE id=#{topics[2].id}", "Updating record 3 without ActiveRecord" )
    end
  end

  it "reloads data for the specified records" do
    Topic.synchronize topics

    actual_titles = topics.map(&:title)
    assert_equal "#{titles[0]}_haha", actual_titles[0], "the first record was not correctly updated"
    assert_equal "#{titles[1]}_haha", actual_titles[1], "the second record was not correctly updated"
    assert_equal "#{titles[2]}_haha", actual_titles[2], "the third record was not correctly updated"
  end

  it "reloads data using multiple key fields" do
    Topic.synchronize topics, [:id, :author_name]

    actual_titles = topics.map(&:title)
    assert_equal "#{titles[0]}_haha", actual_titles[0], "the first record was not correctly updated"
    assert_equal "#{titles[1]}_haha", actual_titles[1], "the second record was not correctly updated"
    assert_equal "#{titles[2]}_haha", actual_titles[2], "the third record was not correctly updated"
  end

  it "the synchronized records aren't dirty" do
    # Update the in memory records so they're dirty
    topics.each { |topic| topic.title = 'dirty title' }

    Topic.synchronize topics

    assert_equal false, topics[0].changed?, "the first record was dirty"
    assert_equal false, topics[1].changed?, "the second record was dirty"
    assert_equal false, topics[2].changed?, "the third record was dirty"
  end

  it "ignores default scope" do
    # update records outside of ActiveRecord knowing about it
    Topic.connection_pool.with_connection { |conn| conn.execute( "UPDATE #{Topic.table_name} SET approved='0' WHERE id=#{topics[0].id}", "Updating record 1 without ActiveRecord" ) }

    Topic.synchronize topics
    assert_equal false, topics[0].approved
  end

  it "reloads data for a model that doesn't use composed_of" do
    books = Generate(2, :books)
    Book.connection_pool.with_connection { |conn| conn.execute( "UPDATE #{Book.table_name} SET title='changed' WHERE id=#{books[0].id}", "Updating book without ActiveRecord" ) }

    Book.synchronize books
    assert_equal "changed", books[0].title
  end

  describe "with composite keys" do
    let(:keys) { [:first_key, :second_key] }
    let(:requested_combinations) { [[1, "a"], [2, "b"], [2, nil]] }

    # A bind limit low enough that the requested combinations can't fit in a
    # single query. Each non-NULL key value is one bind parameter, while a
    # NULL is queried with IS NULL and takes none, so the combinations cost
    # 2, 2 and 1 binds.
    let(:bind_limit) { 3 }

    setup do
      # The combinations the test requests, all visible to the default scope.
      requested_combinations.each do |first_key, second_key|
        SynchronizationTarget.unscoped.create!(
          first_key: first_key,
          second_key: second_key,
          label: "in-scope:#{first_key},#{second_key.inspect}",
          in_scope: true
        )
      end

      # Cross-product rows that the per-column IN conditions of the old
      # implementation would have wrongly matched against the requested
      # combinations.
      [[1, "b"], [2, "a"]].each do |first_key, second_key|
        SynchronizationTarget.unscoped.create!(
          first_key: first_key,
          second_key: second_key,
          label: "cross:#{first_key},#{second_key}",
          in_scope: true
        )
      end

      # A row with the same key as a requested one but outside the caller's
      # scope, which must never be the row that refreshes the instance.
      SynchronizationTarget.unscoped.create!(
        first_key: 1,
        second_key: "a",
        label: "out-of-scope:1,a",
        in_scope: false
      )
    end

    # Captures the SELECT statements synchronize runs against the model and
    # returns their payloads (SQL plus bind parameters).
    def capture_synchronize_queries
      queries = []
      subscriber = ActiveSupport::Notifications.subscribe("sql.active_record") do |*, payload|
        queries << payload if payload[:name] == "SynchronizationTarget Load"
      end
      begin
        yield
      ensure
        ActiveSupport::Notifications.unsubscribe(subscriber)
      end
      queries
    end

    # Builds in-memory instances for the requested combinations, with a second
    # instance for the first key placed in the second half of the batch. They
    # are read through the unscoped relation so building them ignores the
    # model's default scope, and their labels are made stale to prove refresh.
    def build_stale_instances
      instances = requested_combinations.map do |first_key, second_key|
        instance = SynchronizationTarget.unscoped.find_by!(first_key: first_key, second_key: second_key)
        instance.label = "stale"
        instance
      end

      duplicate = SynchronizationTarget.unscoped.find_by!(first_key: 1, second_key: "a")
      duplicate.label = "stale"
      instances << duplicate

      instances
    end

    it "matches only the requested full key combinations, including explicit NULLs" do
      instances = build_stale_instances
      SynchronizationTarget.connection.stubs(:synchronize_bind_limit).returns(bind_limit)

      SynchronizationTarget.where(in_scope: true).synchronize(instances, keys)

      labels = instances.map(&:label)
      assert_equal(
        ["in-scope:1,\"a\"", "in-scope:2,\"b\"", "in-scope:2,nil", "in-scope:1,\"a\""],
        labels
      )
      refute_includes labels, "stale"
      refute_includes labels, "out-of-scope:1,a"
      refute_includes labels, "cross:1,b"
      refute_includes labels, "cross:2,a"
    end

    it "refreshes every instance even when two share a key" do
      instances = build_stale_instances
      SynchronizationTarget.connection.stubs(:synchronize_bind_limit).returns(bind_limit)

      synchronized = SynchronizationTarget.where(in_scope: true).synchronize(instances, keys)

      assert_equal instances.length, synchronized.length
      assert instances.none?(&:changed?), "the synchronized instances should not be dirty"
      assert instances.all?(&:persisted?)
      assert_nil instances[2].second_key
      assert_equal 2, instances[2].first_key
    end

    it "matches on the persisted key values even when an in-memory key was changed" do
      # An instance whose key has been changed in memory (here to an explicit
      # NULL) must still be looked up and matched using the value the database
      # stores, rather than the stale in-memory value.
      null_instance = SynchronizationTarget.unscoped.find_by!(first_key: 2, second_key: nil)
      null_instance.second_key = "changed-in-memory"
      other = SynchronizationTarget.unscoped.find_by!(first_key: 2, second_key: "b")
      other.first_key = 42

      SynchronizationTarget.connection.stubs(:synchronize_bind_limit).returns(bind_limit)

      synchronized = SynchronizationTarget.synchronize([null_instance, other], keys)

      assert_equal 2, synchronized.length
      assert_nil null_instance.second_key
      assert_equal 2, null_instance.first_key
      assert_equal "b", other.second_key
      assert_equal 2, other.first_key
      refute null_instance.changed?
      refute other.changed?
    end

    it "keeps the caller's scope so rows outside it are never matched" do
      in_scope = build_stale_instances

      # A key that exists only outside the caller's scope must not be matched.
      SynchronizationTarget.unscoped.create!(
        first_key: 9, second_key: "z", label: "only-out-of-scope", in_scope: false
      )
      out_of_scope = SynchronizationTarget.unscoped.find_by!(first_key: 9, second_key: "z")
      out_of_scope.label = "stale"

      SynchronizationTarget.connection.stubs(:synchronize_bind_limit).returns(bind_limit)

      SynchronizationTarget.where(in_scope: true).synchronize(in_scope, keys)
      assert_equal "in-scope:1,\"a\"", in_scope.first.label

      # synchronize_instances returns only the instances whose record the
      # scoped lookup found, so the out-of-scope-only instance is omitted and
      # left untouched rather than refreshed.
      matched = SynchronizationTarget.where(in_scope: true).scoping do
        SynchronizationTarget.send(:synchronize_instances, [out_of_scope], keys) { |instance, attrs| }
      end
      assert_empty matched
      assert_equal "stale", out_of_scope.label
    end

    it "ignores the default scope when called on the class, like reload" do
      # This key exists only outside the default scope, so calling synchronize
      # on the class (rather than a scoped relation) still finds the record.
      SynchronizationTarget.unscoped.create!(
        first_key: 7, second_key: "g", label: "only-out-of-scope", in_scope: false
      )
      out_of_scope = SynchronizationTarget.unscoped.find_by!(first_key: 7, second_key: "g")
      out_of_scope.label = "stale"
      SynchronizationTarget.connection.stubs(:synchronize_bind_limit).returns(bind_limit)

      SynchronizationTarget.synchronize([out_of_scope], keys)

      assert_equal "only-out-of-scope", out_of_scope.label
      assert_equal false, out_of_scope.in_scope
    end

    it "batches the lookups by the bind parameter limit instead of querying per instance" do
      instances = build_stale_instances
      SynchronizationTarget.connection.stubs(:synchronize_bind_limit).returns(bind_limit)

      queries = capture_synchronize_queries do
        SynchronizationTarget.where(in_scope: true).synchronize(instances, keys)
      end

      # The key conditions cost 2, 2 and 1 binds against a limit of 3. The
      # first combination fills the budget, so [1,a] is looked up on its own
      # and [2,b] plus the NULL combination (2 + 1 binds) form the second
      # lookup. The caller's scope adds one bind to each query, and the NULL
      # value still takes none because it is matched with IS NULL.
      assert_equal 2, queries.length
      assert_equal [3, 4], queries.map { |payload| payload[:binds].length }
      assert queries.all? { |payload| payload[:sql].include?("\"in_scope\"") },
        "every lookup must keep the caller's scope"
      assert queries.any? { |payload| payload[:sql].match?(/OR/) },
        "a lookup must match full key combinations rather than per-column IN lists"
      assert_match(/IS NULL/, queries.last[:sql])
      # Four instances are refreshed through two queries, never one per instance.
      assert_equal 4, instances.count { |instance| instance.label != "stale" }
    end

    it "does not count the caller's scope binds against the key combination budget" do
      instances = build_stale_instances
      SynchronizationTarget.connection.stubs(:synchronize_bind_limit).returns(bind_limit)

      queries = capture_synchronize_queries do
        SynchronizationTarget.synchronize(instances, keys)
      end

      # Without a caller scope there are no extra bind parameters, so the same
      # batches use 2 and 3 binds rather than the 3 and 4 the scoped run uses.
      assert_equal 2, queries.length
      assert_equal [2, 3], queries.map { |payload| payload[:binds].length }
    end

    it "uses a single query when the combinations fit the bind parameter limit" do
      instances = build_stale_instances
      SynchronizationTarget.connection.stubs(:synchronize_bind_limit).returns(100)

      queries = capture_synchronize_queries do
        SynchronizationTarget.where(in_scope: true).synchronize(instances, keys)
      end

      assert_equal 1, queries.length
      # Only the three distinct combinations are queried; the duplicate
      # instance reuses the first combination rather than adding another one,
      # and the caller's scope contributes the final bind.
      assert_equal 6, queries.first[:binds].length
    end
  end
end
