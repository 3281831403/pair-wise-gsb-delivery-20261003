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

describe "debug" do
  before do
    @shrine = shrine do
      plugin :mirroring, mirror: { store: [:mirror_a, :mirror_b] }, restorable: true
      storages[:mirror_a] = FailingMemoryStorage.new
      storages[:mirror_b] = FailingMemoryStorage.new
    end
  end

  it "keeps main object" do
    @shrine.storages[:mirror_a].define_singleton_method(:upload) { |io, id, **| io.read; raise RuntimeError, "boom" }
    assert_raises(RuntimeError) { @shrine.new(:store).upload(fakeio("content")) }
    puts "store=#{@shrine.storages[:store].store.inspect}"
    puts "b=#{@shrine.storages[:mirror_b].store.inspect}"
    id = @shrine.storages[:store].store.keys.first
    file = @shrine.uploaded_file(id: id, storage: :store)
    puts "read=#{file.read.inspect}"
    mf = @shrine.uploaded_file(id: id, storage: :mirror_b)
    puts "mirror_b read=#{mf.read.inspect}"
    puts "pending=#{file.pending_mirrors.inspect}"
    puts "confirmed=#{file.confirmed_mirrors.inspect}"
  end
end
