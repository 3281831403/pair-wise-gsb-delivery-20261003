require_relative "test-support/standalone_helper"
require "shrine/plugins/mirroring"

describe "sanity" do
  before do
    @shrine   = shrine { plugin :mirroring, mirror: { store: :other_store } }
    @uploader = @shrine.new(:store)
  end

  it "mirrors" do
    file = @uploader.upload(fakeio("hello"))
    mirrored = @shrine.uploaded_file(id: file.id, storage: :other_store)
    assert mirrored.exists?
    assert_equal "hello", mirrored.read
  end
end
