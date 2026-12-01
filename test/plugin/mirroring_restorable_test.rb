require "test_helper"
require "shrine/plugins/mirroring"
require_relative "../support/mirroring_helpers"

describe "Shrine::Plugins::Mirroring restorable mode" do
  before do
    @shrine = shrine do
      plugin :mirroring, mirror: { store: [:mirror_a, :mirror_b] }, restorable: true
      storages[:mirror_a] = FailingMemoryStorage.new
      storages[:mirror_b] = FailingMemoryStorage.new
    end

    @uploader = @shrine.new(:store)
  end

  def mirror_a
    @shrine.storages[:mirror_a]
  end

  def mirror_b
    @shrine.storages[:mirror_b]
  end

  def mirrored_file(file, storage)
    @shrine.uploaded_file(id: file.id, storage: storage)
  end

  describe "synchronous mirroring" do
    it "uploads the main object and every mirror" do
      file = @uploader.upload(fakeio("content"))

      assert_equal "content", file.read
      assert_equal "content", mirrored_file(file, :mirror_a).read
      assert_equal "content", mirrored_file(file, :mirror_b).read
    end

    it "records the generation digest on the main object" do
      file = @uploader.upload(fakeio("content"))

      refute_nil file.metadata["mirror_digest"]
      assert_equal Digest::SHA256.hexdigest("content"), file.metadata["mirror_digest"]
    end

    it "computes the digest over the full multi-chunk content for any source" do
      content = "abc" * 20_000 # spans several 16KB digest chunks
      expected = Digest::SHA256.hexdigest(content)

      rewindable = @uploader.upload(fakeio(content))
      sequential  = @uploader.upload(SequentialIO.new(content))

      assert_equal expected, rewindable.metadata["mirror_digest"]
      assert_equal expected, sequential.metadata["mirror_digest"]

      # A restore-time recomputation from storage yields the same generation.
      restored = @shrine.uploaded_file(id: rewindable.id, storage: :store)
      assert_equal expected, restored.send(:current_mirror_digest)
    end

    it "produces mirroring information without pending mirrors" do
      file = @uploader.upload(fakeio("content"))

      info = file.mirroring_info

      assert_equal [], info["pending_mirrors"]
      assert_equal %w[mirror_a mirror_b], info["confirmed_mirrors"]
      assert_equal file.metadata["mirror_digest"], info["mirror_digest"]
    end

    it "keeps the main object readable when a mirror fails and reports the pending mirror" do
      @shrine.storages[:mirror_a].define_singleton_method(:upload) do |io, id, **options|
        io.read
        raise RuntimeError, "upload to mirror failed"
      end

      error = assert_raises(RuntimeError) { @uploader.upload(fakeio("content")) }
      assert_match(/upload to mirror failed/, error.message)

      # The main object was already written, so it can be referenced by id.
      id   = @shrine.storages[:store].store.keys.first
      file = @shrine.uploaded_file(id: id, storage: :store)

      # The main object and the healthy mirror are still in place.
      assert_equal "content", file.read
      assert_equal "content", mirrored_file(file, :mirror_b).read
      refute mirrored_file(file, :mirror_a).exists?

      # A freshly referenced file reports all mirrors as pending until a
      # mirroring run records confirmations on that instance.
      assert_equal [:mirror_a, :mirror_b], file.pending_mirrors
    end

    it "replays a sequential stream for every mirror without losing bytes" do
      io = SequentialIO.new("streamed content")

      file = @uploader.upload(io)

      assert_equal "streamed content", mirrored_file(file, :mirror_a).read
      assert_equal "streamed content", mirrored_file(file, :mirror_b).read
    end

    it "keeps closing ownership of the original sequential stream stable" do
      io = SequentialIO.new("streamed content")

      @uploader.upload(io)

      # The core upload closes the source exactly once; the mirroring layer
      # replays its own buffered copy and never closes the source itself.
      assert_equal 1, io.close_count
    end

    it "still delivers full content when the first mirror fails on a sequential stream" do
      io = SequentialIO.new("streamed content")

      @shrine.storages[:mirror_a].define_singleton_method(:upload) do |upload_io, id, **options|
        upload_io.read
        raise RuntimeError, "first mirror write failed"
      end

      assert_raises(RuntimeError) { @uploader.upload(io) }

      # The main object received the full sequential stream before mirroring.
      id = @shrine.storages[:store].store.keys.first
      file = @shrine.uploaded_file(id: id, storage: :store)

      assert_equal "streamed content", file.read
      assert_equal "streamed content", mirrored_file(file, :mirror_b).read
    end

    it "closes the source file it opened and leaves user-opened files open" do
      file = @uploader.upload(fakeio("content"), mirror: false)

      file.mirror_upload

      refute file.opened?

      file.open do
        file.mirror_upload

        assert file.opened?
        refute file.to_io.closed?
      end
    end
  end

  describe "background mirroring" do
    before do
      @jobs = []
    end

    it "passes mirroring information with pending mirrors to the background block" do
      @shrine.mirror_upload_block do |file, info, **|
        @jobs << [file, info]
      end

      file = @uploader.upload(fakeio("content"))

      assert_equal 1, @jobs.size

      job_file, info = @jobs.first

      assert_equal file.data, job_file.data
      assert_equal %w[mirror_a mirror_b], info["pending_mirrors"]
      assert_equal file.metadata["mirror_digest"], info["mirror_digest"]
    end
  end

  describe "#mirror_restore" do
    it "writes only the pending mirrors and marks them confirmed" do
      @shrine.plugin :mirroring, upload: false

      file = @uploader.upload(fakeio("content"))
      info = file.mirroring_info

      assert_equal %w[mirror_a mirror_b], info["pending_mirrors"]

      file.mirror_restore(info)

      assert_equal "content", mirrored_file(file, :mirror_a).read
      assert_equal "content", mirrored_file(file, :mirror_b).read
      assert_equal [], file.pending_mirrors
    end

    it "does not rewrite mirrors that were already confirmed" do
      @shrine.plugin :mirroring, upload: false

      file = @uploader.upload(fakeio("content"))
      info = file.mirroring_info

      write_count = 0
      mirror_b.define_singleton_method(:upload) do |io, id, **options|
        write_count += 1
        super(io, id, **options)
      end

      file.mirror_restore(info.merge("pending_mirrors" => ["mirror_a"]))

      assert_equal 0, write_count
      assert mirrored_file(file, :mirror_a).exists?
      refute mirrored_file(file, :mirror_b).exists?
    end

    it "honours the confirmed list carried inside the mirroring information" do
      @shrine.plugin :mirroring, upload: false

      file = @uploader.upload(fakeio("content"))
      info = file.mirroring_info

      write_count = 0
      mirror_b.define_singleton_method(:upload) do |io, id, **options|
        write_count += 1
        super(io, id, **options)
      end

      # Simulate a job whose payload still lists B as pending but also records
      # it as confirmed (e.g. a redelivered, partially progressed job).
      stale_info = info.merge(
        "pending_mirrors"   => %w[mirror_a mirror_b],
        "confirmed_mirrors" => %w[mirror_b],
      )

      # A freshly deserialized file has no in-memory confirmation state.
      deserialized = @shrine.uploaded_file(file.data)
      deserialized.mirror_restore(stale_info)

      assert_equal 0, write_count
      assert mirrored_file(file, :mirror_a).exists?
    end

    it "retries only the failed mirror after a partial failure and recovery" do
      @shrine.plugin :mirroring, upload: false

      file = @uploader.upload(fakeio("version one"))
      info = file.mirroring_info

      mirror_a.fail_upload(file.id)

      # First mirror (A) fails while B succeeds, mirroring the production
      # scenario where one replica is unhealthy.
      info_b_only = info.merge("pending_mirrors" => ["mirror_b"])
      file.mirror_restore(info_b_only)

      assert_equal [:mirror_b], file.confirmed_mirrors

      attempts_before = mirror_b.upload_attempts[file.id]

      assert_raises(RuntimeError) { file.mirror_restore(info) }

      # Only A was attempted again; the healthy mirror B is not rewritten.
      assert_equal attempts_before, mirror_b.upload_attempts[file.id]
      assert_equal [:mirror_b], file.confirmed_mirrors

      # The main object is untouched by the restore attempts.
      assert_equal "version one", file.read

      # A second failure on A, then a successful recovery run.
      mirror_a.fail_upload(file.id)
      assert_raises(RuntimeError) { file.mirror_restore(info) }
      assert_equal attempts_before, mirror_b.upload_attempts[file.id]

      file.mirror_restore(info)

      assert_equal "version one", mirrored_file(file, :mirror_a).read
      assert_equal "version one", mirrored_file(file, :mirror_b).read
      assert_equal [:mirror_a, :mirror_b], file.confirmed_mirrors.sort
      assert_equal attempts_before, mirror_b.upload_attempts[file.id]
    end

    it "raises MirrorChanged when the main object was replaced before reading" do
      @shrine.plugin :mirroring, upload: false

      file = @uploader.upload(fakeio("version one"))
      info = file.mirroring_info

      # Another confirmed upload replaces the content under the same id.
      replacement = file.replace(fakeio("version two"))

      assert_equal "version two", replacement.read
      assert_equal "version two", @shrine.uploaded_file(id: file.id, storage: :store).read

      error = assert_raises(Shrine::MirrorChanged) { file.mirror_restore(info) }

      assert_match(/has changed/, error.message)

      # No mirror is touched by the stale job.
      refute mirrored_file(file, :mirror_a).exists?
      refute mirrored_file(file, :mirror_b).exists?
    end

    it "keeps mirror contents separated by generation and never marks the new generation as restored" do
      @shrine.plugin :mirroring, upload: false

      version_one = @uploader.upload(fakeio("version one"))
      info_one    = version_one.mirroring_info

      # Mirror B succeeds for generation one, mirror A is pending.
      version_one.mirror_restore(info_one.merge("pending_mirrors" => ["mirror_b"]))

      assert_equal "version one", mirrored_file(version_one, :mirror_b).read

      # Generation two is published under the same id.
      version_two = version_one.replace(fakeio("version two"))

      refute_equal info_one["mirror_digest"], version_two.metadata["mirror_digest"]

      # The stale generation-one job must not write generation two anywhere.
      assert_raises(Shrine::MirrorChanged) { version_one.mirror_restore(info_one) }

      # Mirror B still holds generation one, mirror A has nothing.
      assert_equal "version one", mirrored_file(version_one, :mirror_b).read
      refute mirrored_file(version_one, :mirror_a).exists?

      # The caller reading the main object always gets generation two.
      assert_equal "version two", @shrine.uploaded_file(id: version_one.id, storage: :store).read

      # A fresh generation-two job restores both mirrors with generation two.
      info_two = version_two.mirroring_info
      version_two.mirror_restore(info_two)

      assert_equal "version two", mirrored_file(version_two, :mirror_a).read
      assert_equal "version two", mirrored_file(version_two, :mirror_b).read
    end

    it "accepts symbol keys in mirroring information" do
      @shrine.plugin :mirroring, upload: false

      file = @uploader.upload(fakeio("content"))
      info = file.mirroring_info.transform_keys(&:to_sym)

      file.mirror_restore(info)

      assert mirrored_file(file, :mirror_a).exists?
      assert mirrored_file(file, :mirror_b).exists?
    end

    it "streams from the main storage without rewinding a sequential source" do
      @shrine.plugin :mirroring, upload: false

      file = @uploader.upload(fakeio("content"))
      info = file.mirroring_info

      # The main storage returns rewindable StringIO objects; replace it with
      # a storage returning a sequential stream to prove buffering works.
      sequential_store = Class.new(Shrine::Storage::Memory) do
        def open(id, **)
          SequentialIO.new(store.fetch(id))
        end
      end.new(@shrine.storages[:store].store)

      @shrine.storages[:store] = sequential_store

      file.mirror_restore(info)

      assert_equal "content", mirrored_file(file, :mirror_a).read
      assert_equal "content", mirrored_file(file, :mirror_b).read
    end

    it "raises when restorable mode is not enabled" do
      shrine = shrine { plugin :mirroring, mirror: { store: :other_store } }
      file    = shrine.new(:store).upload(fakeio("content"), mirror: false)

      assert_raises(Shrine::Error) { file.mirroring_info }
      info = { "mirror_digest" => "x", "pending_mirrors" => [] }
      assert_raises(Shrine::Error) { file.mirror_restore(info) }
    end
  end

  describe "compatibility" do
    it "still supports the one-shot upload and mirror: false" do
      file = @uploader.upload(fakeio("content"), mirror: false)

      assert_equal "content", file.read
      refute mirrored_file(file, :mirror_a).exists?
      refute mirrored_file(file, :mirror_b).exists?
    end

    it "forwards upload options to mirror writes" do
      @shrine.plugin :mirroring, upload: false
      file = @uploader.upload(fakeio("content"), mirror: false)

      @shrine.expects(:upload).with { |io, mirror, options|
        options[:foo] == "bar" && options[:action] == :mirror && options[:location] == file.id
      }.at_least_once

      file.mirror_upload(foo: "bar")
    end

    it "does not change reading behaviour of the main object" do
      file = @uploader.upload(fakeio("content"))

      assert_equal "content", file.read
      assert file.exists?
      assert_equal :store, file.storage_key
    end
  end
end
