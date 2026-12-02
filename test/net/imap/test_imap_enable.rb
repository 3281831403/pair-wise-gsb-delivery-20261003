# frozen_string_literal: true

require "net/imap"
require "test/unit"
require_relative "fake_server"

class IMAPEnableTest < Net::IMAP::TestCase
  include Net::IMAP::FakeServer::TestHelper

  def test_enable
    with_fake_server(
      with_extensions: %i[ENABLE CONDSTORE UTF8=ACCEPT],
      capabilities_enablable: %w[CONDSTORE UTF8=ACCEPT]
    ) do |server, imap|
      cmdq = server.commands

      assert_equal Set.new, imap.enabled
      refute imap.enabled?("condstore")
      refute imap.enabled?(:utf8)
      refute imap.utf8_enabled?

      enabled = imap.enable(%w[CONDSTORE x-pig-latin])
      assert_equal "RUBY0001 ENABLE CONDSTORE x-pig-latin", cmdq.pop.raw.strip
      assert_equal %w[CONDSTORE], enabled
      assert_equal Set.new(%w[CONDSTORE]), imap.enabled
      assert imap.enabled?("condstore")
      assert imap.enabled?("CondStore")
      refute imap.enabled?("x-pig-latin")
      refute imap.enabled?(:utf8)
      refute imap.utf8_enabled?

      enabled = imap.enable(:utf8, "condstore QResync")
      assert_equal("RUBY0002 ENABLE UTF8=ACCEPT condstore QResync",
                   cmdq.pop.raw.strip)
      assert_equal %w[UTF8=ACCEPT], enabled
      assert_equal Set.new(%w[CONDSTORE UTF8=ACCEPT]), imap.enabled
      assert imap.enabled?(:utf8)
      assert imap.enabled?("UTF8=accept")
      refute imap.enabled?("IMAP4rev2")
      assert imap.utf8_enabled?

      assert_empty cmdq

      assert_raise(Net::IMAP::DataFormatError) do
        imap.enable "injection\r\ninjected logout"
      end
      assert_empty cmdq
      assert_raise(Net::IMAP::DataFormatError) do
        imap.enable "foo", "", "bar"
      end
    end
  end

  test("enable IMAP4rev2") do
    with_fake_server(
      with_extensions: %i[ENABLE CONDSTORE IMAP4rev2 UTF8=ACCEPT],
      capabilities_enablable: %w[CONDSTORE UTF8=ACCEPT IMAP4rev2]
    ) do |server, imap|
      cmdq = server.commands

      enabled = imap.enable("IMAP4rev2")
      assert_equal "RUBY0001 ENABLE IMAP4rev2", cmdq.pop.raw.strip
      assert_equal %w[IMAP4REV2], enabled
      assert_equal Set.new(%w[IMAP4REV2]), imap.enabled
      assert imap.utf8_enabled?

      assert_empty cmdq
    end
  end

  test("missing server ENABLED response") do
    with_fake_server do |server, imap|
      server.on "ENABLE", &:done_ok
      enabled = imap.enable "foo", "bar", "baz"
      assert_equal [], enabled
    end
  end

  test("enable combines every ENABLED response and ignores stale ones") do
    with_fake_server do |server, imap|
      server.on "NOOP" do |resp|
        resp.untagged "ENABLED", "UTF8=ACCEPT"
        resp.done_ok
      end
      server.on "ENABLE" do |resp|
        resp.untagged "ENABLED", "X-NOTIFY"
        resp.untagged "ENABLED", "X-STREAM"
        resp.done_ok
      end

      imap.noop # leaves an unrelated ENABLED response in the cache
      assert_equal %w[UTF8=ACCEPT], imap.responses("ENABLED").last

      enabled = imap.enable("X-NOTIFY", "X-STREAM", "X-UNLISTED")
      assert_equal %w[X-NOTIFY X-STREAM], enabled
      assert_equal Set.new(%w[X-NOTIFY X-STREAM]), imap.enabled
      assert imap.enabled?("x-notify")
      assert imap.enabled?("X-Stream")
      refute imap.enabled?("X-UNLISTED")
      refute imap.enabled?("UTF8=ACCEPT")
      refute imap.utf8_enabled?
    end
  end

  test("tagged NO keeps confirmed ENABLED responses and raises") do
    with_fake_server do |server, imap|
      server.on "ENABLE" do |resp|
        resp.untagged "ENABLED", "X-NOTIFY"
        resp.fail_no "cannot enable"
      end

      assert_raise(Net::IMAP::NoResponseError) do
        imap.enable("X-NOTIFY", "X-STREAM")
      end
      assert_equal Set.new(%w[X-NOTIFY]), imap.enabled
      assert imap.enabled?("X-NOTIFY")
      refute imap.enabled?("X-STREAM")
    end
  end

  test("enabled capabilities are not shared between connections") do
    2.times do |i|
      with_fake_server(
        with_extensions: %i[ENABLE X-NOTIFY],
        capabilities_enablable: %w[X-NOTIFY]
      ) do |server, imap|
        if i.zero?
          assert_equal %w[X-NOTIFY], imap.enable("X-NOTIFY")
          assert imap.enabled?("X-NOTIFY")
        else
          assert_empty imap.enabled
          refute imap.enabled?("X-NOTIFY")
        end
      end
    end
  end

end
