require "test_helper"
require "shrine/plugins/atomic_helpers"

describe Shrine::Plugins::AtomicHelpers do
  before do
    @attacher = attacher { plugin :atomic_helpers }
    @shrine   = @attacher.shrine_class
  end

  describe "Attacher" do
    describe ".retrieve" do
      describe "for entities" do
        before do
          @shrine.plugin :entity

          @file = @attacher.upload(fakeio)

          @entity_class = entity_class(:file_data)
          @entity       = @entity_class.new(file_data: @file.to_json)
        end

        it "reads attacher attribute on an entity" do
          @entity_class.include @shrine::Attachment.new(:file, store: :other_store)

          attacher = @shrine::Attacher.retrieve(
            entity: @entity,
            name:   :file,
            file:   @file,
          )

          assert_equal @entity,      attacher.record
          assert_equal :file,        attacher.name
          assert_equal :other_store, attacher.store_key
        end

        it "forwards additional options to attacher attribute" do
          @entity_class.include @shrine::Attachment.new(:file, store: :other_store)

          attacher = @shrine::Attacher.retrieve(
            entity: @entity,
            name:   :file,
            file:   @file,
            cache:  :other_cache,
          )

          assert_equal :other_cache, attacher.cache_key
          assert_equal :other_store, attacher.store_key
        end

        it "creates entity attacher if attacher attribute is not defined" do
          attacher = @shrine::Attacher.retrieve(
            entity: @entity,
            name:   :file,
            file:   @file,
          )

          assert_instance_of @shrine::Attacher, attacher
          assert_equal @entity, attacher.record
          assert_equal :file,   attacher.name
          assert_equal :cache,  attacher.cache_key
          assert_equal :store,  attacher.store_key

          attacher.set(nil) # attacher doesn't attempt to write
        end

        it "forwards additional options when creating attacher" do
          attacher = @shrine::Attacher.retrieve(
            entity: @entity,
            name:   :file,
            file:   @file,
            store:  :other_store,
          )

          assert_equal :other_store, attacher.store_key
        end

        it "fails when attached file is different" do
          different_file = @attacher.upload(fakeio)

          assert_raises Shrine::AttachmentChanged do
            @shrine::Attacher.retrieve(
              entity: @entity,
              name:   :file,
              file:   different_file.data,
            )
          end

          @entity_class.include @shrine::Attachment.new(:file)

          assert_raises Shrine::AttachmentChanged do
            @shrine::Attacher.retrieve(
              entity: @entity,
              name:   :file,
              file:   different_file.data,
            )
          end
        end

        it "fails when there is no attached file" do
          @entity = @entity_class.new(file_data: nil)

          assert_raises Shrine::AttachmentChanged do
            @shrine::Attacher.retrieve(
              entity: @entity,
              name:   :file,
              file:   @file.data,
            )
          end

          @entity_class.include @shrine::Attachment.new(:file)

          assert_raises Shrine::AttachmentChanged do
            @shrine::Attacher.retrieve(
              entity: @entity,
              name:   :file,
              file:   @file.data,
            )
          end
        end
      end

      describe "for models" do
        before do
          @shrine.plugin :model

          @file = @attacher.upload(fakeio)

          @model_class = model_class(:file_data)
          @model       = @model_class.new(file_data: @file.to_json)
        end

        it "reads attacher attribute on a model" do
          @model_class.include @shrine::Attachment.new(:file, store: :other_store)

          attacher = @shrine::Attacher.retrieve(
            model: @model,
            name:  :file,
            file:  @file,
          )

          assert_equal @model,       attacher.record
          assert_equal :file,        attacher.name
          assert_equal :other_store, attacher.store_key
        end

        it "forwards additional options to attacher attribute" do
          @model_class.include @shrine::Attachment.new(:file, store: :other_store)

          attacher = @shrine::Attacher.retrieve(
            model: @model,
            name:  :file,
            file:  @file,
            cache: :other_cache,
          )

          assert_equal :other_cache, attacher.cache_key
          assert_equal :other_store, attacher.store_key
        end

        it "creates model attacher if attacher attribute is not defined" do
          attacher = @shrine::Attacher.retrieve(
            model: @model,
            name:  :file,
            file:  @file,
          )

          assert_instance_of @shrine::Attacher, attacher
          assert_equal @model, attacher.record
          assert_equal :file,  attacher.name
          assert_equal :cache, attacher.cache_key
          assert_equal :store, attacher.store_key

          attacher.attach(fakeio)

          assert_equal attacher.file.to_json, @model.file_data # model attachers write
        end

        it "forwards additional options when creating attacher" do
          attacher = @shrine::Attacher.retrieve(
            model: @model,
            name:  :file,
            file:  @file,
            store: :other_store,
          )

          assert_equal :other_store, attacher.store_key
        end

        it "fails when attached file is different" do
          different_file = @attacher.upload(fakeio)

          assert_raises Shrine::AttachmentChanged do
            @shrine::Attacher.retrieve(
              model: @model,
              name:  :file,
              file:  different_file.data,
            )
          end

          @model_class.include @shrine::Attachment.new(:file)

          assert_raises Shrine::AttachmentChanged do
            @shrine::Attacher.retrieve(
              model: @model,
              name:   :file,
              file:   different_file.data,
            )
          end
        end

        it "fails when there is no attached file" do
          @model = @model_class.new(file_data: nil)

          assert_raises Shrine::AttachmentChanged do
            @shrine::Attacher.retrieve(
              model: @model,
              name:  :file,
              file:  @file.data,
            )
          end

          @model_class.include @shrine::Attachment.new(:file)

          assert_raises Shrine::AttachmentChanged do
            @shrine::Attacher.retrieve(
              model: @model,
              name:  :file,
              file:  @file.data,
            )
          end
        end
      end

      it "requires either entity or model to be passed in" do
        assert_raises ArgumentError do
          @shrine::Attacher.retrieve(
            name: :file,
            file: @file,
          )
        end
      end
    end

    describe "#abstract_atomic_promote" do
      # Simulates a database row: the in-memory attacher writes to the
      # instance, while reloads read from a separately tracked committed
      # value, mirroring how ActiveRecord/Sequel reload a fresh row.
      class CommittedRow
        attr_accessor :file_data

        def initialize(committed_data = nil)
          @committed_data = committed_data
          @file_data      = committed_data
        end

        def self.reload(row)
          new(row.committed_data)
        end

        attr_reader :committed_data

        def commit!(value)
          @committed_data = value
        end
      end

      def promotion_shrine
        shrine do
          plugin :model
          plugin :atomic_helpers
        end
      end

      def promotion_attacher(shrine, row)
        shrine::Attacher.from_model(row, :file)
      end

      def reload_strategy(shrine, row)
        -> (&block) { block.call(CommittedRow.reload(row)) }
      end

      it "reclaims the promoted orphan and keeps the cache when persistence raises" do
        shrine   = promotion_shrine
        row      = CommittedRow.new
        attacher = promotion_attacher(shrine, row)

        cached_file = attacher.attach_cached(fakeio("cache content"))
        row.commit!(attacher.column_data)

        assert_raises(IOError) do
          attacher.abstract_atomic_promote(
            reload:  reload_strategy(shrine, row),
            persist: -> { raise IOError, "persistence failed" },
          )
        end

        # The promoted store object is reclaimed, but the cached object is
        # retained so the same cache reference can be retried.
        refute attacher.file.exists?
        assert cached_file.exists?
        assert_equal 0, shrine.storages[:store].store.size
      end

      it "preserves the original storage exception" do
        shrine   = promotion_shrine
        row      = CommittedRow.new
        attacher = promotion_attacher(shrine, row)

        attacher.attach_cached(fakeio)
        row.commit!(attacher.column_data)

        error = assert_raises(IOError) do
          attacher.abstract_atomic_promote(
            reload:  reload_strategy(shrine, row),
            persist: -> { raise IOError, "persistence failed" },
          )
        end

        assert_equal "persistence failed", error.message
      end

      it "preserves application exceptions raised from the persist strategy" do
        shrine   = promotion_shrine
        row      = CommittedRow.new
        attacher = promotion_attacher(shrine, row)

        attacher.attach_cached(fakeio)
        row.commit!(attacher.column_data)

        application_error = Class.new(StandardError)

        assert_raises(application_error) do
          attacher.abstract_atomic_promote(
            reload:  reload_strategy(shrine, row),
            persist: -> { raise application_error, "application failed" },
          )
        end

        refute attacher.file.exists?
        assert_equal 0, shrine.storages[:store].store.size
      end

      it "allows retrying promotion from the still-valid cache reference" do
        shrine   = promotion_shrine
        row      = CommittedRow.new
        attacher = promotion_attacher(shrine, row)

        cached_file = attacher.attach_cached(fakeio("cache content"))
        row.commit!(attacher.column_data)

        assert_raises(IOError) do
          attacher.abstract_atomic_promote(
            reload:  reload_strategy(shrine, row),
            persist: -> { raise IOError, "persistence failed" },
          )
        end

        # Replay the same cache input in a fresh attempt.
        attacher.set(cached_file)
        promoted = attacher.abstract_atomic_promote(
          reload:  reload_strategy(shrine, row),
          persist: -> { row.commit!(attacher.column_data) },
        )

        assert attacher.stored?
        assert promoted.exists?
        assert_equal "cache content", promoted.read

        committed = shrine::Attacher.from_model(CommittedRow.reload(row), :file).file
        assert_equal promoted, committed
        assert_equal "cache content", committed.read
      end

      it "reclaims only this run's orphan when another run commits a different store id" do
        shrine = promotion_shrine
        row   = CommittedRow.new

        first_attacher  = promotion_attacher(shrine, row)
        cached_file     = first_attacher.attach_cached(fakeio("cache content"))
        row.commit!(first_attacher.column_data)
        second_attacher = promotion_attacher(shrine, CommittedRow.reload(row))

        # Two scheduling cuts determine the ordering without relying on
        # background timing.
        first_persist_cut  = Queue.new
        cleanup_gate       = Queue.new

        first_error = nil
        thread = Thread.new do
          begin
            first_attacher.abstract_atomic_promote(
              reload:  reload_strategy(shrine, row),
              persist: -> {
                first_persist_cut << :promoted
                cleanup_gate.pop
                raise IOError, "first run persistence failed"
              },
            )
          rescue IOError => error
            first_error = error
          end
        end

        first_persist_cut.pop # wait for the first run's store write

        # The second run promotes the same cache input and commits.
        second_file = second_attacher.abstract_atomic_promote(
          reload:  reload_strategy(shrine, row),
          persist: -> { row.commit!(second_attacher.column_data) },
        )

        cleanup_gate << :continue # let the first run reach its cleanup
        thread.join

        assert_instance_of IOError, first_error
        assert_equal "first run persistence failed", first_error.message

        # The second run's committed store content stays readable.
        assert second_file.exists?
        assert_equal "cache content", second_file.read

        # The first run's orphan is reclaimed; only the committed object
        # remains, and the cache survives for a retry.
        refute first_attacher.file.exists?
        assert cached_file.exists?
        assert_equal [second_file.id], shrine.storages[:store].store.keys
        assert first_attacher.file.id != second_file.id
      end

      it "preserves the committed content when another run reuses the same store location" do
        shrine = promotion_shrine
        row   = CommittedRow.new

        first_attacher  = promotion_attacher(shrine, row)
        cached_file     = first_attacher.attach_cached(fakeio("cache content"))
        row.commit!(first_attacher.column_data)
        second_attacher = promotion_attacher(shrine, CommittedRow.reload(row))

        first_persist_cut = Queue.new
        cleanup_gate      = Queue.new

        first_error = nil
        thread = Thread.new do
          begin
            first_attacher.abstract_atomic_promote(
              reload:  reload_strategy(shrine, row),
              persist: -> {
                first_persist_cut << :promoted
                cleanup_gate.pop
                raise IOError, "first run persistence failed"
              },
              location: "shared-location",
            )
          rescue IOError => error
            first_error = error
          end
        end

        first_persist_cut.pop

        # The second run writes its result to the same reusable location and
        # commits it.
        second_file = second_attacher.abstract_atomic_promote(
          reload:  reload_strategy(shrine, row),
          persist: -> { row.commit!(second_attacher.column_data) },
          location: "shared-location",
        )

        cleanup_gate << :continue
        thread.join

        assert_instance_of IOError, first_error

        # Both runs point at the same location. The second run's committed
        # content must not be deleted by the first run's failure cleanup.
        assert_equal first_attacher.file.id, second_file.id
        assert second_file.exists?
        assert_equal "cache content", second_file.read
        assert_equal 1, shrine.storages[:store].store.size
        assert cached_file.exists?
      end

      it "leaves no promoted objects behind after a replayed uncommitted run" do
        shrine   = promotion_shrine
        row      = CommittedRow.new
        attacher = promotion_attacher(shrine, row)

        cached_file = attacher.attach_cached(fakeio("cache content"))
        row.commit!(attacher.column_data)

        # A first attempt fails after promotion.
        assert_raises(IOError) do
          attacher.abstract_atomic_promote(
            reload:  reload_strategy(shrine, row),
            persist: -> { raise IOError, "persistence failed" },
          )
        end
        assert_equal 0, shrine.storages[:store].store.size

        # Replaying from the cache input commits exactly one store reference.
        attacher.set(cached_file)
        promoted = attacher.abstract_atomic_promote(
          reload:  reload_strategy(shrine, row),
          persist: -> { row.commit!(attacher.column_data) },
        )

        assert_equal [promoted.id], shrine.storages[:store].store.keys
        assert_equal 1, shrine.storages[:store].store.size
        assert promoted.exists?
      end

      it "does not leave promoted objects behind when reloading is disabled" do
        shrine   = promotion_shrine
        row      = CommittedRow.new
        attacher = promotion_attacher(shrine, row)

        attacher.attach_cached(fakeio)
        row.commit!(attacher.column_data)

        assert_raises(IOError) do
          attacher.abstract_atomic_promote(
            reload:  false,
            persist: -> { raise IOError, "persistence failed" },
          )
        end

        assert_equal 0, shrine.storages[:store].store.size
      end

      it "still reclaims the promoted file on an attachment change" do
        shrine   = promotion_shrine
        row      = CommittedRow.new
        attacher = promotion_attacher(shrine, row)

        cached_file = attacher.attach_cached(fakeio)
        row.commit!(attacher.column_data)

        # A concurrent update removes the attachment before persistence.
        reloaded_without_attachment = CommittedRow.new(nil)

        assert_raises(Shrine::AttachmentChanged) do
          attacher.abstract_atomic_promote(
            reload:  -> (&block) { block.call(reloaded_without_attachment) },
            persist: -> { row.commit!(attacher.column_data) },
          )
        end

        refute attacher.file.exists?
        assert cached_file.exists?
        assert_equal 0, shrine.storages[:store].store.size
      end
    end

    describe "#abstract_atomic_persist" do
      # tested in activerecord & sequel plugin tests
    end

    describe "#file_data" do
      it "returns file data without metadata or derivatives" do
        @shrine.plugin :derivatives
        @attacher = @shrine::Attacher.new

        @attacher.attach(fakeio, metadata: { "foo" => "bar" })
        @attacher.add_derivatives({ one: fakeio, two: fakeio })

        assert_equal Hash[
          "id"      => @attacher.file.id,
          "storage" => @attacher.file.storage_key.to_s,
        ], @attacher.file_data
      end
    end
  end
end
