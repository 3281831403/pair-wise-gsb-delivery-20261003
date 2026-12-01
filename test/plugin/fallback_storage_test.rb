require "test_helper"
require "shrine/plugins/fallback_storage"

# Storage double whose `#exists?` and `#open` can be controlled independently,
# while recording every operation (and its options) it receives.
class RecordingStorage < Shrine::Storage::Memory
  attr_reader :calls, :opened_ios
  attr_accessor :exists_result, :open_error, :open_io

  def initialize(*)
    super
    @calls = []
    @opened_ios = []
  end

  def exists?(id)
    @calls << [:exists?, id]
    return @exists_result unless @exists_result.nil?

    super
  end

  def open(id, **options)
    @calls << [:open, id, options]
    raise @open_error, "open failed" if @open_error

    io = @open_io || super
    @opened_ios << io
    io
  end
end

# Stream double that serves one successful read and raises on the next read,
# simulating a connection that breaks while the stream is being consumed.
class FlakyStream
  def initialize(content, error_class)
    @content = StringIO.new(content)
    @error_class = error_class
    @served = false
    @closed = false
  end

  def read(*)
    unless @served
      @served = true
      return @content.read(*)
    end

    raise @error_class, "stream interrupted while reading"
  end

  def rewind
    @content.rewind
    @served = false
  end

  def close
    @closed = true
  end

  def closed?
    @closed
  end
end

describe Shrine::Plugins::FallbackStorage do
  before do
    @shrine = shrine { plugin :fallback_storage, store: :other_store }
    @uploader = @shrine.new(:store)
  end

  def build_uploaded_file(primary, fallback, id = "file")
    uploader_class = shrine { plugin :fallback_storage, store: :other_store }
    uploader_class.storages[:store] = primary
    uploader_class.storages[:other_store] = fallback
    uploader_class.uploaded_file("id" => id, "storage" => "store")
  end

  describe "Shrine" do
    describe ".plugin" do
      it "raises Shrine::MissingStorage if fallback storage not exists" do
        assert_raises Shrine::MissingStorage do
          shrine { plugin :fallback_storage, store: :not_exists }
        end
      end
    end

    describe "#upload" do
      it "not upload to fallback storage" do
        file = @uploader.upload(fakeio)

        assert_equal :store, file.storage_key
        refute @shrine.storages[:other_store].exists?(file.id)
      end
    end
  end

  describe "UploadedFile" do
    describe "#exists?" do
      it "exists in primary storage" do
        file = @uploader.upload(fakeio)

        assert file.exists?
        refute @shrine.storages[:other_store].exists?(file.id)
        assert @uploader.storage.exists?(file.id)
      end

      it "exists in fallback storage" do
        id = SecureRandom.hex
        @shrine.storages[:other_store].upload(fakeio, id)
        file = @shrine.uploaded_file({ "id" => id, "storage" => "store" })

        assert file.exists?
        assert @shrine.storages[:other_store].exists?(file.id)
        refute @uploader.storage.exists?(file.id)
      end

      it "exists in both storages" do
        id = SecureRandom.hex
        @shrine.storages[:store].upload(fakeio("primary"), id)
        @shrine.storages[:other_store].upload(fakeio("fallback"), id)
        file = @shrine.uploaded_file({ "id" => id, "storage" => "store" })

        assert file.exists?
        assert_equal "primary", file.read
      end

      it "not exists in both storages" do
        file = @shrine.uploaded_file({ "id" => SecureRandom.hex, "storage" => "store" })

        refute file.exists?
        refute @shrine.storages[:other_store].exists?(file.id)
        refute @uploader.storage.exists?(file.id)
      end
    end

    describe "#delete" do
      it "delete only from primary storage" do
        id = SecureRandom.hex
        @shrine.storages[:store].upload(fakeio("primary"), id)
        @shrine.storages[:other_store].upload(fakeio("fallback"), id)
        file = @shrine.uploaded_file({ "id" => id, "storage" => "store" })
        file.delete

        assert file.exists?
        assert_equal "fallback", file.read

        file = @shrine.uploaded_file({ "id" => id, "storage" => "store" })
        file.delete

        assert file.exists?
        assert_equal "fallback", file.read
      end
    end

    describe "#replace" do
      it "replace only from primary storage" do
        id = SecureRandom.hex
        @shrine.storages[:store].upload(fakeio("primary"), id)
        @shrine.storages[:other_store].upload(fakeio("fallback"), id)
        file = @shrine.uploaded_file({ "id" => id, "storage" => "store" })
        file.replace(fakeio("primary2"))

        assert file.exists?
        assert_equal "primary2", file.read
        assert_equal "fallback", @shrine.storages[:other_store].open(id).read
      end
    end

    describe "#open" do
      it "falls back when primary open confirms the file is missing despite stale exists? result" do
        primary = RecordingStorage.new
        fallback = RecordingStorage.new
        fallback.upload(fakeio("old version"), "file")
        primary.exists_result = true
        primary.open_error = Shrine::FileNotFound
        file = build_uploaded_file(primary, fallback)

        assert file.exists?
        assert_equal [[:exists?, "file"]], primary.calls
        assert_equal [], fallback.calls

        io = file.open(rewindable: false)

        assert_equal "old version", io.read
        assert_instance_of StringIO, io
        assert_same fallback.opened_ios.last, io
        assert_equal [[:exists?, "file"], [:open, "file", { rewindable: false }]], primary.calls
        assert_equal [[:open, "file", { rewindable: false }]], fallback.calls
        assert_equal :store, file.storage_key
      ensure
        file.close
      end

      it "keeps original failure when the primary stream breaks after delivering content" do
        primary = RecordingStorage.new
        fallback = RecordingStorage.new
        fallback.upload(fakeio("old version"), "file")
        broken_stream = FlakyStream.new("partial", IOError)
        primary.open_io = broken_stream
        file = build_uploaded_file(primary, fallback)

        error = assert_raises(IOError) do
          file.open do |io|
            assert_equal "partial", io.read(7)
            io.read
          end
        end

        assert_equal "stream interrupted while reading", error.message
        assert broken_stream.closed?
        refute file.opened?
        assert_equal [[:open, "file", {}]], primary.calls
        assert_equal [], fallback.calls
        assert_equal [], fallback.opened_ios
      end

      it "does not fall back on ordinary primary open I/O failures" do
        primary = RecordingStorage.new
        fallback = RecordingStorage.new
        fallback.upload(fakeio("old version"), "file")
        primary.open_error = IOError
        file = build_uploaded_file(primary, fallback)

        assert_raises(IOError) { file.open }

        assert_equal [[:open, "file", {}]], primary.calls
        assert_equal [], fallback.calls
        refute file.opened?
      end

      it "raises a locatable FileNotFound error when the file is missing in both storages" do
        primary = RecordingStorage.new
        fallback = RecordingStorage.new
        file = build_uploaded_file(primary, fallback)

        error = assert_raises(Shrine::FileNotFound) { file.open }

        assert_match "file", error.message
        assert_match ":store", error.message
        assert_match ":other_store", error.message
        assert_equal [[:open, "file", {}]], primary.calls
        assert_equal [[:open, "file", {}]], fallback.calls
      end

      it "reads from the primary storage without touching the fallback on success" do
        primary = RecordingStorage.new
        fallback = RecordingStorage.new
        primary.upload(fakeio("primary"), "file")
        file = build_uploaded_file(primary, fallback)

        io = file.open(rewindable: false)

        assert_equal "primary", io.read
        assert_same primary.opened_ios.last, io
        assert_equal [[:open, "file", { rewindable: false }]], primary.calls
        assert_equal [], fallback.calls
        assert_equal [], fallback.opened_ios
      ensure
        file.close
      end
    end
  end
end
