# Net::FTP

This class implements the File Transfer Protocol.  If you have used a
command-line FTP program, and are familiar with the commands, you will be
able to use this class easily.  Some extra features are included to take
advantage of Ruby's style and strengths.

## Installation

Add this line to your application's Gemfile:

```ruby
gem 'net-ftp'
```

And then execute:

    $ bundle install

Or install it yourself as:

    $ gem install net-ftp

## Usage

### Example 1

```ruby
ftp = Net::FTP.new('example.com')
ftp.login
files = ftp.chdir('pub/lang/ruby/contrib')
files = ftp.list('n*')
ftp.getbinaryfile('nif.rb-0.91.gz', 'nif.gz', 1024)
ftp.close
```

### Example 2

```ruby
Net::FTP.open('example.com') do |ftp|
  ftp.login
  files = ftp.chdir('pub/lang/ruby/contrib')
  files = ftp.list('n*')
  ftp.getbinaryfile('nif.rb-0.91.gz', 'nif.gz', 1024)
end
```

### File time precision

Standalone queries such as `ftp.mtime(path)` still return a `Time`. When a
transfer needs to combine an MLST observation with an MDTM follow-up, use the
structured fact API so the wire precision and command remain visible:

```ruby
mlst = Net::FTP::TimeFact.from_mlst("20261203123439.800",
                                    identity: "generation-1")
mdtm = Net::FTP::TimeFact.from_mdtm("20261203123439")

result = mlst.merge(mdtm)
result.time                  # 2026-12-03 12:34:39.8 UTC
result.precision             # (1/1000), in seconds
result.source                # :mlst
result.interval              # [12:34:39.800, 12:34:39.801)
result.identity_confirmed?   # false: MDTM cannot re-confirm identity
result.conflict?             # false
```

If `mlst` has already observed the same path on that FTP connection, `mtime`
uses the compatible, more precise cached fact and still returns a `Time`.

Intervals are compared as ranges, not as exact values. An MDTM value for the
next whole second does not intersect the MLST range above, so the result is a
conflict and `time` is `nil`. A changed `unique` fact is reported as
`:generation_changed`.

`Net::FTP::MirrorDecision` turns a previous and current observation into an
incremental action. It distinguishes `:skip` (same object and confirmed
identity), `:verify` (time agrees but identity is unconfirmed), `:replace`
(generation changed), and `:unsupported` (the selected time command is not
available).

## Development

After checking out the repo, run `bin/setup` to install dependencies. Then, run `rake test` to run the tests. You can also run `bin/console` for an interactive prompt that will allow you to experiment.

To install this gem onto your local machine, run `bundle exec rake install`. To release a new version, update the version number in `version.rb`, and then run `bundle exec rake release`, which will create a git tag for the version, push git commits and tags, and push the `.gem` file to [rubygems.org](https://rubygems.org).

## Contributing

Bug reports and pull requests are welcome on GitHub at https://github.com/ruby/net-ftp.
