require "test_helper"
require "shrine/storage/file_system"
require "set"

class SwitchingOpenError < StandardError; end

class CloseIOError < StandardError; end

OLD_IO_CLOSE_ERROR_MESSAGE      = "old stream could not be closed"
CANDIDATE_CLOSE_ERROR_MESSAGE   = "candidate stream could not be closed"
CANDIDATE_OPEN_ERROR_MESSAGE    = "candidate stream failed to initialize"

class SwitchingIO
  attr_accessor :fail_close
  attr_reader :close_record, :pos

  def initialize(content, close_record:, close_error_message: OLD_IO_CLOSE_ERROR_MESSAGE,
                 fail_close: false, open_error: false)
    @io           = StringIO.new(content)
    @close_record = close_record
    @close_error_message = close_error_message
    @fail_close   = fail_close
    @open_error   = open_error
    @closed       = false
    @pos          = 0
  end

  def read(length = nil)
    result = @io.read(length)
    @pos = @io.pos
    result
  end

  def eof?
    @io.eof?
  end

  def initialize_uploaded_file_io
    raise SwitchingOpenError.new(CANDIDATE_OPEN_ERROR_MESSAGE) if @open_error
  end

  def rewind
    @io.rewind
    @pos = 0
  end

  def size
    @io.size
  end

  def close
    @close_record << self
    raise CloseIOError.new(@close_error_message) if @fail_close

    @closed = true
  end

  def closed?
    @closed
  end
end

class SwitchingStorage < Shrine::Storage::Memory
  attr_reader :handles

  def initialize(*)
    super
    @handles      = []
    @close_record = []
    @next_options = []
  end

  def fail_next_open
    @next_options << { open_error: true }
  end

  def fail_next_candidate_close
    @next_options << { fail_close: true }
  end

  def open(id, **)
    options = @next_options.shift || {}

    if options[:fail_close]
      handle = SwitchingIO.new(
        store.fetch(id),
        close_record:        @close_record,
        close_error_message: CANDIDATE_CLOSE_ERROR_MESSAGE,
        fail_close:          true,
      )
    elsif options[:open_error]
      handle = SwitchingIO.new(
        store.fetch(id),
        close_record: @close_record,
        open_error:   true,
      )
    else
      handle = SwitchingIO.new(store.fetch(id), close_record: @close_record)
    end
    @handles << handle
    handle
  end

  def close_record
    @close_record
  end
end

describe Shrine::UploadedFile do
  before do
    @uploader = uploader(:store)
    @shrine   = @uploader.class
  end

  def uploaded_file(data = {})
    data = { id: "foo", storage: :store, metadata: {} }.merge(data)
    @shrine::UploadedFile.new(data)
  end

  def switching_storage
    @switching_storage ||= SwitchingStorage.new
  end

  def switching_uploaded_file(content)
    @switching_storage = SwitchingStorage.new
    @shrine.storages[:switching] = switching_storage
    switching_storage.upload(fakeio(content), "foo")
    @shrine::UploadedFile.new(id: "foo", storage: :switching, metadata: {})
  end

  it "is an IO" do
    uploaded_file = @uploader.upload(fakeio)

    assert_respond_to uploaded_file, :read
    assert_respond_to uploaded_file, :rewind
    assert_respond_to uploaded_file, :eof?
    assert_respond_to uploaded_file, :close
  end

  describe "#initialize" do
    it "accepts data hash with symbol keys" do
      uploaded_file = @shrine::UploadedFile.new(
        id:       "foo",
        storage:  :store,
        metadata: { "foo" => "bar" },
      )

      assert_equal "foo",                uploaded_file.id
      assert_equal :store,               uploaded_file.storage_key
      assert_equal Hash["foo" => "bar"], uploaded_file.metadata
    end

    it "accepts data hash with string keys" do
      uploaded_file = @shrine::UploadedFile.new(
        "id"       => "foo",
        "storage"  => "store",
        "metadata" => { "foo" => "bar" },
      )

      assert_equal "foo",                uploaded_file.id
      assert_equal :store,               uploaded_file.storage_key
      assert_equal Hash["foo" => "bar"], uploaded_file.metadata
    end

    it "allows being initialized with a frozen hash" do
      @shrine::UploadedFile.new({
        id:       "foo",
        storage:  :store,
        metadata: { "foo" => "bar" },
      }.freeze)
    end

    it "initializes metadata if absent" do
      uploaded_file = uploaded_file(metadata: nil)

      assert_equal Hash.new, uploaded_file.metadata
    end

    it "raises an error if storage is not registered" do
      assert_raises(Shrine::Error) { uploaded_file(storage: :foo) }
    end

    it "raises an error on invalid data" do
      assert_raises(Shrine::Error) { uploaded_file(id: nil, storage: nil) }
      assert_raises(Shrine::Error) { uploaded_file(id: nil) }
      assert_raises(Shrine::Error) { uploaded_file(storage: nil) }
    end
  end

  describe "#original_filename" do
    it "returns filename from metadata" do
      uploaded_file = uploaded_file(metadata: { "filename" => "foo.jpg" })
      assert_equal "foo.jpg", uploaded_file.original_filename

      uploaded_file = uploaded_file(metadata: { "filename" => nil })
      assert_nil uploaded_file.original_filename

      uploaded_file = uploaded_file(metadata: {})
      assert_nil uploaded_file.original_filename
    end
  end

  describe "#extension" do
    it "extracts file extension from id" do
      uploaded_file = uploaded_file(id: "foo.jpg")
      assert_equal "jpg", uploaded_file.extension

      uploaded_file = uploaded_file(id: "foo")
      assert_nil uploaded_file.extension
    end

    it "extracts file extension from filename" do
      uploaded_file = uploaded_file(metadata: { "filename" => "foo.jpg" })
      assert_equal "jpg", uploaded_file.extension

      uploaded_file = uploaded_file(metadata: { "filename" => "foo" })
      assert_nil uploaded_file.extension

      uploaded_file = uploaded_file(metadata: {})
      assert_nil uploaded_file.extension
    end

    # Some storages may reformat the file on upload, changing its extension,
    # so we want to make sure that we take the new extension, and not the
    # extension file had before upload.
    it "prefers extension from id over one from filename" do
      uploaded_file = uploaded_file(id: "foo.jpg", metadata: { "filename" => "foo.png" })
      assert_equal "jpg", uploaded_file.extension
    end

    it "downcases the extracted extension" do
      uploaded_file = uploaded_file(id: "foo.JPG")
      assert_equal "jpg", uploaded_file.extension

      uploaded_file = uploaded_file(metadata: { "filename" => "foo.JPG" })
      assert_equal "jpg", uploaded_file.extension
    end

    it "does not include query params from shrine-url ids in extension" do
      uploaded_file = uploaded_file(id: "http://example.com/path.html?key=value", storage: :cache)
      assert_equal "html", uploaded_file.extension

      uploaded_file = uploaded_file(id: "http://example.com/path.jpg?test.w23fs", storage: :cache)
      assert_equal "jpg", uploaded_file.extension

      uploaded_file = uploaded_file(id: "http://example.com/path?key=value", storage: :cache)
      assert_nil uploaded_file.extension
    end

    it "can still handle non-url extensions with question marks" do
      uploaded_file = uploaded_file(id: "foo.?xx")
      assert_equal "?xx", uploaded_file.extension

      uploaded_file = uploaded_file(id: "foo.x?x")
      assert_equal "x?x", uploaded_file.extension

      uploaded_file = uploaded_file(id: "foo.xx?")
      assert_equal "xx?", uploaded_file.extension
    end
  end

  describe "#size" do
    it "returns size from metadata" do
      uploaded_file = uploaded_file(metadata: { "size" => 50 })
      assert_equal 50, uploaded_file.size

      uploaded_file = uploaded_file(metadata: { "size" => nil })
      assert_nil uploaded_file.size

      uploaded_file = uploaded_file(metadata: {})
      assert_nil uploaded_file.size
    end

    it "converts the value to integer" do
      uploaded_file = uploaded_file(metadata: { "size" => "50" })
      assert_equal 50, uploaded_file.size

      uploaded_file = uploaded_file(metadata: { "size" => "not a number" })
      assert_raises(ArgumentError) { uploaded_file.size }
    end
  end

  describe "#mime_type" do
    it "returns mime_type from metadata" do
      uploaded_file = uploaded_file(metadata: { "mime_type" => "image/jpeg" })
      assert_equal "image/jpeg", uploaded_file.mime_type

      uploaded_file = uploaded_file(metadata: { "mime_type" => nil })
      assert_nil uploaded_file.mime_type

      uploaded_file = uploaded_file(metadata: {})
      assert_nil uploaded_file.mime_type
    end

    it "has #content_type alias" do
      uploaded_file = uploaded_file(metadata: { "mime_type" => "image/jpeg" })
      assert_equal "image/jpeg", uploaded_file.content_type
    end
  end

  describe "#[]" do
    it "retrieves specified metadata value" do
      uploaded_file = uploaded_file(metadata: { "mime_type" => "image/jpeg" })
      assert_equal "image/jpeg", uploaded_file["mime_type"]
    end

    it "returns nil for missing metadata" do
      uploaded_file = uploaded_file(metadata: {})
      assert_nil uploaded_file["mime_type"]
    end
  end

  describe "#read" do
    it "delegates to underlying IO" do
      uploaded_file = @uploader.upload(fakeio("file"))
      assert_equal "file", uploaded_file.read
      uploaded_file.rewind
      assert_equal "fi", uploaded_file.read(2)
      assert_equal "le", uploaded_file.read(2)
      assert_nil  uploaded_file.read(2)
    end
  end

  describe "#eof?" do
    it "delegates to underlying IO" do
      uploaded_file = @uploader.upload(fakeio("file"))
      refute uploaded_file.eof?
      uploaded_file.read
      assert uploaded_file.eof?
    end
  end

  describe "#rewind" do
    it "delegates to underlying IO" do
      uploaded_file = @uploader.upload(fakeio("file"))
      assert_equal "file", uploaded_file.read
      uploaded_file.rewind
      assert_equal "file", uploaded_file.read
    end
  end

  describe "#close" do
    it "closes the underlying IO object" do
      uploaded_file = @uploader.upload(fakeio)
      io = uploaded_file.to_io
      uploaded_file.read
      uploaded_file.close
      assert io.closed?
    end

    # Sometimes an uploaded file will be copied over instead of reuploaded (S3),
    # in which case it's not downloaded, so we don't want that closing actually
    # downloads the file.
    it "doesn't open the file if it wasn't opened yet" do
      uploaded_file = @uploader.upload(fakeio)
      uploaded_file.storage.expects(:open).never
      uploaded_file.close
    end

    it "leaves the UploadedFile no longer #opened?" do
      uploaded_file = @uploader.upload(fakeio)
      uploaded_file.open
      uploaded_file.close

      refute uploaded_file.opened?
    end
  end

  describe "#url" do
    it "delegates to underlying storage" do
      uploaded_file = uploaded_file(id: "foo")
      assert_equal "memory://foo", uploaded_file.url
    end

    it "forwards given options to storage" do
      uploaded_file = uploaded_file(id: "foo")
      uploaded_file.storage.expects(:url).with("foo", { foo: "foo" })
      uploaded_file.url(foo: "foo")
    end
  end

  describe "#exists?" do
    it "delegates to underlying storage" do
      uploaded_file = @uploader.upload(fakeio)
      assert uploaded_file.exists?

      uploaded_file = uploaded_file({})
      refute uploaded_file.exists?
    end
  end

  describe "#open" do
    it "returns the underlying IO if no block given" do
      uploaded_file = @uploader.upload(fakeio)
      assert_instance_of StringIO, uploaded_file.open
      refute uploaded_file.open.closed?
      refute_equal uploaded_file, uploaded_file.open
    end

    it "closes the previuos IO" do
      uploaded_file = @uploader.upload(fakeio)
      io1 = uploaded_file.open
      io2 = uploaded_file.open
      refute_equal io1, io2
      assert io1.closed?
    end

    it "yields to the block if it's given" do
      uploaded_file = @uploader.upload(fakeio)
      uploaded_file.open { @called = true }
      assert @called
    end

    it "yields the opened IO" do
      uploaded_file = @uploader.upload(fakeio("file"))
      uploaded_file.open do |io|
        assert_instance_of StringIO, io
        assert_equal "file", io.read
      end
    end

    it "makes itself open as well" do
      uploaded_file = @uploader.upload(fakeio)
      uploaded_file.open do |io|
        assert_equal uploaded_file.to_io, io
      end
    end

    it "closes the IO after block finishes" do
      uploaded_file = @uploader.upload(fakeio)
      uploaded_file.open { |io| @io = io }
      assert_raises(IOError) { @io.read }
    end

    it "resets the uploaded file ready to be opened again" do
      uploaded_file = @uploader.upload(fakeio("file"))
      uploaded_file.open { }
      assert_equal "file", uploaded_file.read
    end

    it "opens even if it was closed" do
      uploaded_file = @uploader.upload(fakeio("file"))
      uploaded_file.read
      uploaded_file.close
      uploaded_file.open { |io| assert_equal "file", io.read }
    end

    it "closes the file even if error has occured" do
      uploaded_file = @uploader.upload(fakeio)
      assert_raises(RuntimeError, "error occured") do
        uploaded_file.open do |io|
          @io = io
          fail "error ocurred"
        end
      end
      assert @io.closed?
    end

    it "propagates any error raised in Storage#open" do
      @uploader.storage.expects(:open).raises(SystemStackError.new("open error"))
      assert_raises(SystemStackError) do
        uploaded_file.open {}
      end
    end

    it "forwards any options to Storage#open" do
      uploaded_file = @uploader.upload(fakeio)
      @uploader.storage.expects(:open).with(uploaded_file.id, foo: "bar").returns(fakeio)
      uploaded_file.open(foo: "bar") {}
    end

    it "keeps reading from the old stream when the replacement open fails" do
      uploaded_file = switching_uploaded_file("abcdef")
      old_io       = uploaded_file.to_io

      assert_equal "ab", uploaded_file.read(2)

      switching_storage.fail_next_open
      error = assert_raises(SwitchingOpenError) { uploaded_file.open(foo: "bar") }

      candidate_io = switching_storage.handles.last
      assert_equal "cd", uploaded_file.read(2)
      assert_equal "ef", uploaded_file.read(2)
      assert_equal old_io, uploaded_file.to_io
      refute old_io.closed?
      assert_equal 6, old_io.pos
      assert_equal CANDIDATE_OPEN_ERROR_MESSAGE, error.message
      assert_includes candidate_io.close_record, candidate_io
      refute_includes old_io.close_record, old_io
    end

    it "switches to the new stream once it has been fully opened" do
      uploaded_file = switching_uploaded_file("abcdef")

      old_io = uploaded_file.open
      old_io.read(2)
      new_io = uploaded_file.open(foo: "bar")

      assert_includes old_io.close_record, old_io
      assert_equal new_io, uploaded_file.to_io
      assert_equal 0, new_io.pos
      assert_equal "abcdef", uploaded_file.read
    end

    it "does not swap the IO while it is lent to a block" do
      uploaded_file = switching_uploaded_file("abcdef")

      block_io = nil
      uploaded_file.open do |io|
        block_io = io
        io.read(2)

        handles_before = switching_storage.handles.size
        uploaded_file.open(foo: "bar") { }
        replacement    = switching_storage.handles[handles_before]

        assert_equal block_io, uploaded_file.to_io
        assert replacement.closed?
        assert_equal "cd", uploaded_file.read(2)
      end

      assert block_io.closed?
      assert_includes block_io.close_record, block_io
      refute uploaded_file.opened?
    end

    it "closes the candidate when the old stream cannot be closed" do
      uploaded_file = switching_uploaded_file("abcdef")

      old_io = uploaded_file.open
      old_io.read(2)
      old_io.fail_close = true

      error = assert_raises(CloseIOError) { uploaded_file.open(foo: "bar") }

      candidate_io = switching_storage.handles.last
      assert_equal OLD_IO_CLOSE_ERROR_MESSAGE, error.message
      assert_equal old_io, uploaded_file.to_io
      assert_equal 2, old_io.pos
      assert_includes candidate_io.close_record, candidate_io
    end

    it "reports the candidate close error without touching the old stream" do
      uploaded_file = switching_uploaded_file("abcdef")

      old_io = uploaded_file.open
      old_io.read(2)
      switching_storage.fail_next_candidate_close

      selected_io_during_error = nil
      error = assert_raises(CloseIOError) do
        uploaded_file.open do |io|
          io.read(1)
          begin
            uploaded_file.open(foo: "bar") { }
          rescue CloseIOError => nested_error
            selected_io_during_error = uploaded_file.to_io
            raise nested_error
          end
        end
      end

      candidate_io = switching_storage.handles.find(&:fail_close)
      assert_equal CANDIDATE_CLOSE_ERROR_MESSAGE, error.message
      assert_equal old_io, selected_io_during_error
      assert_equal 3, old_io.pos
      assert_includes candidate_io.close_record, candidate_io
    end
  end

  describe "#download" do
    it "downloads file content to a Tempfile in binary encoding" do
      uploaded_file = @uploader.upload(fakeio("file"))
      downloaded = uploaded_file.download
      assert_instance_of Tempfile, downloaded
      refute downloaded.closed?
      assert_match "file", downloaded.read
      assert downloaded.binmode?
    end

    it "reuses the internal IO object if opened" do
      uploaded_file = @uploader.upload(fakeio("file"))
      uploaded_file.open
      uploaded_file.storage.expects(:open).never
      downloaded = uploaded_file.download
      assert_match "file", downloaded.read
    end

    it "applies extension from #id" do
      uploaded_file = @uploader.upload(fakeio, location: "foo.jpg")
      assert_match(/\.jpg$/, uploaded_file.download.path)
    end

    it "applies extension from #original_filename" do
      uploaded_file = @uploader.upload(fakeio(filename: "foo.jpg"), location: "foo")
      assert_match(/\.jpg$/, uploaded_file.download.path)
    end

    it "forwards any options to Storage#open" do
      uploaded_file = @uploader.upload(fakeio)
      uploaded_file.expects(:open).with(foo: "bar")
      uploaded_file.download(foo: "bar")
    end

    it "yields the tempfile if block is given" do
      uploaded_file = @uploader.upload(fakeio)
      uploaded_file.download { |tempfile| @block = tempfile }
      assert_instance_of Tempfile, @block
    end

    it "returns the block return value" do
      uploaded_file = @uploader.upload(fakeio)
      result = uploaded_file.download { |tempfile| "result" }
      assert_equal "result", result
    end

    it "closes and deletes the tempfile after the block" do
      uploaded_file = @uploader.upload(fakeio)
      tempfile = uploaded_file.download { |tempfile| refute tempfile.closed?; tempfile }
      assert tempfile.closed?
      assert_nil tempfile.path
    end

    it "deletes the Tempfile in case of exceptions" do
      tempfile = Tempfile.new("")
      Tempfile.stubs(:new).returns(tempfile)
      assert_raises(Shrine::FileNotFound) { uploaded_file.download }
      assert tempfile.closed?
      assert_nil tempfile.path
    end

    it "rewinds the uploaded file and keeps it open if it was already open" do
      uploaded_file = @uploader.upload(fakeio("content"))
      uploaded_file.open
      uploaded_file.storage.expects(:open).never
      tempfile = uploaded_file.download
      assert_equal "content", tempfile.read
      assert_equal "content", uploaded_file.read
    end

    it "propagates exceptions that occured when creating the Tempfile" do
      Tempfile.stubs(:new).raises(Errno::EMFILE) # too many open files
      assert_raises(Errno::EMFILE) { uploaded_file.download }
    end
  end

  describe "#stream" do
    it "opens and closes the file after streaming if it was not open" do
      uploaded_file = @uploader.upload(fakeio("content"))
      uploaded_file.stream(destination = StringIO.new)
      assert_equal "content", destination.string
      uploaded_file.storage.expects(:open)
      uploaded_file.to_io
    end

    it "rewinds the uploaded file and keeps it open if it was already open" do
      uploaded_file = @uploader.upload(fakeio("content"))
      uploaded_file.open
      uploaded_file.storage.expects(:open).never
      uploaded_file.stream(destination = StringIO.new)
      assert_equal "content", destination.string
      assert_equal "content", uploaded_file.read
    end
  end

  describe "#replace" do
    it "uploads another file to the same location" do
      uploaded_file = @uploader.upload(fakeio("file"))
      new_uploaded_file = uploaded_file.replace(fakeio("replaced"))

      assert_equal uploaded_file.id, new_uploaded_file.id
      assert_equal "replaced", new_uploaded_file.read
      assert_equal 8, new_uploaded_file.size
    end
  end

  describe "#delete" do
    it "delegates to underlying storage" do
      uploaded_file = @uploader.upload(fakeio)
      uploaded_file.delete
      refute uploaded_file.exists?
    end
  end

  describe "#to_io" do
    it "returns the underlying IO" do
      uploaded_file = @uploader.upload(fakeio)
      assert_instance_of StringIO, uploaded_file.to_io
      assert_equal uploaded_file.to_io, uploaded_file.to_io
    end
  end

  describe "#data" do
    it "returns uploaded file data hash" do
      uploaded_file = uploaded_file(
        id:       "foo",
        storage:  :store,
        metadata: { "foo" => "bar" },
      )

      assert_equal Hash[
        "id"       => "foo",
        "storage"  => "store",
        "metadata" => { "foo" => "bar" },
      ], uploaded_file.data
    end
  end

  it "exposes #storage and #uploader" do
    uploaded_file = uploaded_file({})
    assert_instance_of Shrine::Storage::Memory, uploaded_file.storage
    assert_instance_of uploaded_file.shrine_class, uploaded_file.uploader
  end

  it "implements #to_json" do
    uploaded_file = uploaded_file(id: "foo", storage: :store, metadata: {})
    assert_equal '{"id":"foo","storage":"store","metadata":{}}', uploaded_file.to_json
    assert_equal '{"thumb":{"id":"foo","storage":"store","metadata":{}}}', {thumb: uploaded_file}.to_json
  end

  it "implements equality" do
    assert_equal uploaded_file, uploaded_file
    assert_equal uploaded_file(metadata: { "foo" => "foo" }), uploaded_file(metadata: { "bar" => "bar" })
    refute_equal uploaded_file(id: "foo"), uploaded_file(id: "bar")
    refute_equal uploaded_file(storage: :store), uploaded_file(storage: :cache)
    refute_equal StringIO.new, uploaded_file
  end

  it "implements hash equality" do
    assert_equal 1, Set.new([uploaded_file, uploaded_file]).size
    assert_equal 2, Set.new([uploaded_file(id: "foo"), uploaded_file(id: "bar")]).size
    assert_equal 2, Set.new([uploaded_file(storage: :store), uploaded_file(storage: :cache)]).size
  end

  it "has custom .inspect" do
    assert_equal "#{@shrine}::UploadedFile", uploaded_file.class.inspect
  end

  it "has custom #inspect" do
    assert_equal %(#<#{@shrine}::UploadedFile storage=:store id="foo" metadata=#{{ "bar" => "quux" }.inspect}>),
                 uploaded_file(id: "foo", storage: :store, metadata: { "bar" => "quux" }).inspect
  end
end
