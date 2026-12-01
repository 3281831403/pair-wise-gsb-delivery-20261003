$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))
$LOAD_PATH.unshift(File.expand_path("../test", __dir__))
$LOAD_PATH.unshift(File.expand_path("test-support", __dir__))
module Kernel
  alias_method :__original_require, :require
  def require(name)
    return true if name == "bundler/setup"
    __original_require(name)
  end
end
module Warning
  def self.process(*, **)
  end
end unless Warning.respond_to?(:process)

require "minitest/autorun"
MiniTest = Minitest unless defined?(MiniTest)
require "mocha/minitest"
require "shrine"
Shrine.logger = Logger.new(nil)
require "./test/support/shrine_helper"
require "./test/support/file_helper"
require "./test/support/mirroring_helpers"
require "shrine/plugins/mirroring"

describe "headline scenario" do
  before do
    @shrine = shrine do
      plugin :mirroring, mirror: { store: [:mirror_a, :mirror_b] }, restorable: true
      storages[:mirror_a] = FailingMemoryStorage.new
      storages[:mirror_b] = FailingMemoryStorage.new
    end
  end

  it "keeps generations separate and never merges or false-confirms" do
    uploader = @shrine.new(:store)

    # Publish version one; A fails, B succeeds.
    v1 = uploader.upload(fakeio("version one"), mirror: false)
    info1 = v1.mirroring_info
    v1.mirror_restore(info1.merge("pending_mirrors" => ["mirror_b"]))

    a = -> { @shrine.uploaded_file(id: v1.id, storage: :mirror_a) }
    b = -> { @shrine.uploaded_file(id: v1.id, storage: :mirror_b) }

    refute a.call.exists?
    assert_equal "version one", b.call.read

    # Before the backfill of A runs, version two is published under same id.
    # The replacement is itself a confirmed main-object write (mirroring
    # handled separately), mirror: false keeps this assertion focused on the
    # stale job's isolation guarantee.
    v2 = v1.replace(fakeio("version two"), mirror: false)

    # Stale job for version one must fail without touching anything.
    assert_raises(Shrine::MirrorChanged) { v1.mirror_restore(info1) }

    refute a.call.exists?                                  # A never written
    assert_equal "version one", b.call.read               # B still v1, no merge
    assert_equal "version two", @shrine.uploaded_file(id: v1.id, storage: :store).read

    # Fresh v2 backfill writes both mirrors with v2 only.
    info2 = v2.mirroring_info
    v2.mirror_restore(info2)
    assert_equal "version two", a.call.read
    assert_equal "version two", b.call.read

    # No concatenation: exact lengths.
    assert_equal 11, a.call.read.bytesize
    assert_equal 11, b.call.read.bytesize
  end
end
