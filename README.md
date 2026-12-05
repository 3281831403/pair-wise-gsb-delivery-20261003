# Net::POP3

This library provides functionality for retrieving
email via POP3, the Post Office Protocol version 3. For details
of POP3, see [RFC1939](http://www.ietf.org/rfc/rfc1939.txt).

## Installation

Add this line to your application's Gemfile:

```ruby
gem 'net-pop'
```

And then execute:

    $ bundle

Or install it yourself as:

    $ gem install net-pop

## Usage

This example retrieves messages from the server and deletes them
on the server.

Messages are written to files named 'inbox/1', 'inbox/2', ....
Replace 'pop.example.com' with your POP3 server address, and
'YourAccount' and 'YourPassword' with the appropriate account
details.

```ruby
require 'net/pop'

pop = Net::POP3.new('pop.example.com')
pop.start('YourAccount', 'YourPassword')             # (1)
if pop.mails.empty?
  puts 'No mail.'
else
  i = 0
  pop.each_mail do |m|   # or "pop.mails.each ..."   # (2)
    File.open("inbox/#{i}", 'w') do |f|
      f.write m.pop
    end
    m.delete
    i += 1
  end
  puts "#{pop.mails.size} mails popped."
end
pop.finish                                           # (3)
```

1. Call Net::POP3#start and start POP session.
2. Access messages by using POP3#each_mail and/or POP3#mails.
3. Close POP session by calling POP3#finish or use the block form of #start.

### Observing the Whole Session with Versioned Snapshots

The classic `pop.mails`, `pop.n_mails` and `pop.n_bytes` accessors keep
their first-read cache for the whole session: the first `STAT`/`LIST` batch
is cached and later calls keep returning that batch, and the `POPMail`
references you already hold stay valid.  A download monitor that needs the
full current picture — active messages *and* items just marked for deletion —
uses the separate observation layer:

```ruby
pop = Net::POP3.new('pop.example.com')
pop.start('YourAccount', 'YourPassword')
original = pop.mails                 # first-read list and caches (unchanged)
original.first.delete                # mark the 20-byte message (#1)

snap = pop.observe                   # fresh STAT + LIST merged with the
                                     # session DELE/RSET ledger
snap.status                          # :consistent when STAT and LIST agree
snap.active_count                    # => 1  (server lists only #2, 40 bytes)
snap.active_bytes                    # => 40
snap.pending_messages.map(&:number)  # => [1]  (the 20-byte item is still
                                     #      reachable as pending-deletion)
snap.pending_messages.first.bytes     # => 20
pop.n_mails                          # => 2  (old first-read cache untouched)
pop.n_bytes                          # => 60

pop.reset                            # confirmed RSET clears the marks
recovered = pop.observe
recovered.active_count               # => 2  (the count recovers to 2/60)
recovered.changes_from(snap)[:reason]
                                     # => :rset_cleared_deletion_marks
puts pop.format_observations         # side-by-side table of every read batch
pop.finish
```

Each `Net::POP3::MailboxSnapshot` records when the values were read
(`read_at`), the monotonic `message_version` of the message-set content, an
optional `server_revision` exposed by a stateful test double, the raw
STAT/LIST replies, the merged rows and the command trace.  Totals are derived
from the rows and can be recomputed with
`Net::POP3::MailboxSnapshot.recompute_totals` or cross-checked against
`snap.to_h`.  When `STAT` and `LIST` disagree on counts or bytes the snapshot
is marked `:mismatch` with explicit discrepancies instead of splicing the new
`STAT` onto the old `LIST`; snapshots stay in `pop.observations` and are
rendered side by side without merging generations.

The scenario above is reproduced without a real server by
`examples/pop_monitor_walkthrough.rb`, which drives a small stateful protocol
double and keeps a per-turn response-version trace.  The executable spec is
`test/net/pop/test_monitor.rb`; run it with
`ruby -Ilib test/net/pop/test_monitor.rb`.

## Development

After checking out the repo, run `bin/setup` to install dependencies. Then, run `rake test` to run the tests (the new monitor spec also runs directly with `ruby -Ilib test/net/pop/test_monitor.rb`). You can also run `bin/console` for an interactive prompt that will allow you to experiment.

To install this gem onto your local machine, run `bundle exec rake install`. To release a new version, update the version number in `version.rb`, and then run `bundle exec rake release`, which will create a git tag for the version, push git commits and tags, and push the `.gem` file to [rubygems.org](https://rubygems.org).

## Contributing

Bug reports and pull requests are welcome on GitHub at https://github.com/ruby/net-pop.
