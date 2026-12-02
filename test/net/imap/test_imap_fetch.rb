# frozen_string_literal: true

require "net/imap"
require "test/unit"
require_relative "fake_server"

class IMAPFetchTest < Net::IMAP::TestCase
  include Net::IMAP::FakeServer::TestHelper

  test "argument errors" do
    with_fake_server select: "inbox" do |_, imap|
      assert_raise_with_message(ArgumentError, /\Apartial.*uid_fetch/) do
        imap.fetch(1, "FAST", partial: 1..10)
      end
    end
  end

  test "#fetch with FETCH responses" do
    with_fake_server select: "inbox" do |server, imap|
      server.on("FETCH") do |resp|
        resp.untagged("123 FETCH (UID 1111 FLAGS (\\Seen $MDNSent))")
        resp.untagged("456 FETCH (UID 4444 FLAGS (\\Seen \\Answered))")
        resp.untagged("789 FETCH (UID 7777 FLAGS ())")
        resp.done_ok
      end
      fetched = imap.fetch [123, 456, 789], %w[UID FLAGS]
      assert_equal 3, fetched.size
      assert_instance_of Net::IMAP::FetchData, fetched[0]
      assert_instance_of Net::IMAP::FetchData, fetched[1]
      assert_instance_of Net::IMAP::FetchData, fetched[2]
      assert_equal 123,  fetched[0].seqno
      assert_equal 456,  fetched[1].seqno
      assert_equal 789,  fetched[2].seqno
      assert_equal 1111, fetched[0].uid
      assert_equal 4444, fetched[1].uid
      assert_equal 7777, fetched[2].uid
      assert_equal [:Seen, "$MDNSent"], fetched[0].flags
      assert_equal [:Seen, :Answered],  fetched[1].flags
      assert_equal [],                  fetched[2].flags
      assert_equal("RUBY0002 FETCH 123,456,789 (UID FLAGS)",
                   server.commands.pop.raw.strip)
    end
  end

  test "#uid_fetch with UIDFETCH responses" do
    with_fake_server select: "inbox" do |server, imap|
      server.on("UID FETCH") do |resp|
        resp.untagged("1111 UIDFETCH (FLAGS (\\Seen $MDNSent))")
        resp.untagged("4444 UIDFETCH (FLAGS (\\Seen \\Answered))")
        resp.untagged("7777 UIDFETCH (FLAGS ())")
        resp.done_ok
      end
      fetched = imap.uid_fetch [123, 456, 789], %w[FLAGS]
      assert_equal 3, fetched.size
      assert_instance_of Net::IMAP::UIDFetchData, fetched[0]
      assert_instance_of Net::IMAP::UIDFetchData, fetched[1]
      assert_instance_of Net::IMAP::UIDFetchData, fetched[2]
      assert_equal 1111, fetched[0].uid
      assert_equal 4444, fetched[1].uid
      assert_equal 7777, fetched[2].uid
      assert_equal [:Seen, "$MDNSent"], fetched[0].flags
      assert_equal [:Seen, :Answered],  fetched[1].flags
      assert_equal [],                  fetched[2].flags
      assert_equal("RUBY0002 UID FETCH 123,456,789 (FLAGS)",
                   server.commands.pop.raw.strip)
    end
  end

  test "#fetch with changedsince" do
    with_fake_server select: "inbox" do |server, imap|
      server.on("FETCH", &:done_ok)
      fetched = imap.fetch 1..-1, %w[FLAGS], changedsince: 12345
      assert_empty fetched
      assert_equal("RUBY0002 FETCH 1:* (FLAGS) (CHANGEDSINCE 12345)",
                   server.commands.pop.raw.strip)
    end
  end

  test "#uid_fetch with changedsince" do
    with_fake_server select: "inbox" do |server, imap|
      server.on("UID FETCH", &:done_ok)
      fetched = imap.uid_fetch 1..-1, %w[FLAGS], changedsince: 12345
      assert_empty fetched
      assert_equal("RUBY0002 UID FETCH 1:* (FLAGS) (CHANGEDSINCE 12345)",
                   server.commands.pop.raw.strip)
    end
  end

  test "#uid_fetch with partial" do
    with_fake_server select: "inbox" do |server, imap|
      server.on("UID FETCH", &:done_ok)
      imap.uid_fetch 1.., "FAST", partial: 1..500
      assert_equal("RUBY0002 UID FETCH 1:* FAST (PARTIAL 1:500)",
                   server.commands.pop.raw.strip)
      imap.uid_fetch 1.., "FAST", partial: 1...501
      assert_equal("RUBY0003 UID FETCH 1:* FAST (PARTIAL 1:500)",
                   server.commands.pop.raw.strip)
      imap.uid_fetch 1.., "FAST", partial: -500..-1
      assert_equal("RUBY0004 UID FETCH 1:* FAST (PARTIAL -500:-1)",
                   server.commands.pop.raw.strip)
      imap.uid_fetch 1.., "FAST", partial: -500...-1
      assert_equal("RUBY0005 UID FETCH 1:* FAST (PARTIAL -500:-2)",
                   server.commands.pop.raw.strip)
      imap.uid_fetch 1.., "FAST", partial: 1..20, changedsince: 1234
      assert_equal("RUBY0006 UID FETCH 1:* FAST (PARTIAL 1:20 CHANGEDSINCE 1234)",
                   server.commands.pop.raw.strip)
    end
  end

  test "#uid_fetch keeps an unsolicited plain FETCH flag notification separate" do
    with_fake_server select: "inbox" do |server, imap|
      server.on("UID FETCH") do |resp|
        # Requested UID 17 data (UIDFETCH, UID-paired).
        resp.untagged("17 UIDFETCH (UID 17 RFC822.SIZE 3)")
        # Independent flag change for sequence number 17 (no UID).
        resp.untagged("17 FETCH (FLAGS (\\Seen))")
        resp.done_ok
      end

      fetched = imap.uid_fetch(17, ["RFC822.SIZE"])

      # The command result is still consumed by UID and contains only UID 17.
      assert_equal 1, fetched.size
      assert_instance_of Net::IMAP::UIDFetchData, fetched.first
      assert_equal 17, fetched.first.uid
      assert_equal 3, fetched.first.rfc822_size

      # The plain FETCH notification remains readable as a sequence-numbered
      # notification, not as part of the UID result.
      notifications = imap.responses("FETCH")
      assert_equal 1, notifications.size
      notification = notifications.first
      assert_instance_of Net::IMAP::FetchData, notification
      assert_equal 17, notification.seqno
      assert_equal [:Seen], notification.flags
      assert_nil notification.uid
      assert_empty imap.responses("UIDFETCH")

      # It can be consumed through the standard responses API exactly once.
      cleared = imap.clear_responses("FETCH")
      assert_equal [notification], cleared
      assert_empty imap.responses("FETCH")
    end
  end

  test "#uid_fetch include_notifications returns a FetchRound" do
    with_fake_server select: "inbox" do |server, imap|
      server.on("UID FETCH") do |resp|
        resp.untagged("17 UIDFETCH (UID 17 RFC822.SIZE 3)")
        resp.untagged("17 FETCH (FLAGS (\\Seen))")
        resp.done_ok
      end

      round = imap.uid_fetch(17, ["RFC822.SIZE"], include_notifications: true)

      assert_instance_of Net::IMAP::FetchRound, round
      assert_equal 1, round.results.size
      assert_instance_of Net::IMAP::UIDFetchData, round.results.first
      assert_equal 17, round.results.first.uid

      assert_equal 1, round.notifications.size
      note = round.notifications.first
      assert_instance_of Net::IMAP::FetchData, note
      assert_equal 17, note.seqno
      assert_equal [:Seen], note.flags

      identities = round.each_notification.to_a
      assert_equal [[note, [:sequence, 17]]], identities
      assert_equal [note], round.sequence_notifications
      assert_empty round.uid_notifications

      # The bundle owns the notifications, so they are not also left in the
      # unhandled responses store.
      assert_empty imap.responses("FETCH")
      assert_equal [], round.results & round.notifications

      # Without the keyword the original plain Array return is preserved.
      server.on("UID FETCH") do |resp|
        resp.untagged("18 UIDFETCH (UID 18 FLAGS ())")
        resp.done_ok
      end
      plain = imap.uid_fetch(18, ["FLAGS"])
      assert_instance_of Array, plain
      assert_instance_of Net::IMAP::UIDFetchData, plain.first
      assert_equal 18, plain.first.uid
    end
  end

  test "unsolicited FETCH notifications are scoped to the selected mailbox" do
    mailboxes = {
      "INBOX"   => { name: "INBOX" },
      "ARCHIVE" => { name: "ARCHIVE" },
    }
    with_fake_server select: "inbox", mailboxes: mailboxes do |server, imap|
      server.on("UID FETCH") do |resp|
        resp.untagged("17 UIDFETCH (UID 17 RFC822.SIZE 3)")
        resp.untagged("17 FETCH (FLAGS (\\Seen))")
        resp.done_ok
      end
      imap.uid_fetch(17, ["RFC822.SIZE"])
      assert_equal [:Seen], imap.responses("FETCH").first.flags

      # Changing the selected mailbox clears the previous round's pending
      # sequence-numbered notifications: number 17 in ARCHIVE is another
      # message and must not inherit INBOX's \\Seen update.
      imap.select("ARCHIVE")
      assert_empty imap.responses("FETCH")

      server.on("UID FETCH") do |resp|
        resp.untagged("999 UIDFETCH (UID 999 RFC822.SIZE 9)")
        resp.untagged("17 FETCH (FLAGS (\\Flagged))")
        resp.done_ok
      end
      results = imap.uid_fetch(999, ["RFC822.SIZE"])
      assert_equal 999, results.first.uid

      note = imap.responses("FETCH").first
      assert_equal 17, note.seqno
      assert_equal [:Flagged], note.flags
      assert_equal 1, imap.responses("FETCH").size
    end
  end

end
