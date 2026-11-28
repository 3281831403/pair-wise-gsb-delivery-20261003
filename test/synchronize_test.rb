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

  describe "with columns" do
    let(:record) { RevisionRecord.create!(revision: 1, region: "east", identifier: "one") }

    setup do
      # bump the revision outside of ActiveRecord knowing about it
      RevisionRecord.connection_pool.with_connection do |conn|
        conn.execute(
          "UPDATE #{RevisionRecord.table_name} SET revision=2 WHERE id=#{record.id}",
          "Updating record without ActiveRecord"
        )
      end
    end

    it "only refreshes the given columns from the database" do
      record.region = "west"

      RevisionRecord.synchronize [record], [RevisionRecord.primary_key], columns: [:revision]

      assert_equal 2, record.revision
      assert_equal "west", record.region
      assert_equal false, record.revision_changed?
    end

    it "keeps changes to other columns dirty" do
      record.region = "west"

      RevisionRecord.synchronize [record], columns: [:revision]

      assert_equal ["region"], record.changed
      assert_equal ["east", "west"], record.region_change_to_be_saved
      assert_equal "east", record.attribute_in_database(:region)
    end

    it "leaves other columns unchanged in the database until the instance is saved" do
      record.region = "west"

      RevisionRecord.synchronize [record], columns: [:revision]

      assert_equal "east", RevisionRecord.find(record.id).region
      record.save!
      assert_equal "west", RevisionRecord.find(record.id).region
      assert_equal false, record.changed?
    end

    it "accepts string column names and refreshes more than one column" do
      RevisionRecord.connection_pool.with_connection do |conn|
        conn.execute(
          "UPDATE #{RevisionRecord.table_name} SET region='north' WHERE id=#{record.id}",
          "Updating region without ActiveRecord"
        )
      end
      record.identifier = "two"

      RevisionRecord.synchronize [record], columns: %w[revision region]

      assert_equal 2, record.revision
      assert_equal "north", record.region
      assert_equal ["identifier"], record.changed
      assert_equal false, record.revision_changed?
      assert_equal false, record.region_changed?
    end

    it "baselines a synced column that was also changed in memory" do
      record.revision = 99

      RevisionRecord.synchronize [record], columns: [:revision]

      assert_equal 2, record.revision
      assert_equal false, record.changed?
    end

    it "leaves an instance without a matching record untouched" do
      record.identifier = "no-match"
      record.region = "west"

      RevisionRecord.synchronize [record], [:identifier], columns: [:revision]

      assert_equal 1, record.revision
      assert_equal "west", record.region
      assert_includes record.changed, "region"
      assert_includes record.changed, "identifier"
    end

    it "is available through the instance method" do
      record.region = "west"

      record.synchronize([record], [RevisionRecord.primary_key], columns: [:revision])

      assert_equal 2, record.revision
      assert_equal ["region"], record.changed
    end

    it "still refreshes all columns and clears dirty changes without the option" do
      RevisionRecord.connection_pool.with_connection do |conn|
        conn.execute(
          "UPDATE #{RevisionRecord.table_name} SET region='north' WHERE id=#{record.id}",
          "Updating region without ActiveRecord"
        )
      end
      record.region = "west"

      RevisionRecord.synchronize [record]

      assert_equal 2, record.revision
      assert_equal "north", record.region
      assert_equal false, record.changed?
    end
  end
end
