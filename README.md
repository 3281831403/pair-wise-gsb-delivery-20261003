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

### Directory differences and rename detection

`Net::FTP::DirectoryDiff` compares two directory listings (for example two
`Net::FTP#mlsd` results) so a mirror can recognize renames and avoid
downloading the same bytes again.  It works purely on the parsed
`Net::FTP::MLSxEntry` objects and performs no network I/O.

A rename is only reported when both entries can be matched to the same
object:

* a *strong* match uses the `unique` fact, which is only valid within one
  server `generation`; and
* an explicitly marked *weak* match falls back to identical type, size, and
  modification time when no `unique` fact is available.

```ruby
old_listing = ftp.mlsd("/mirror")
old = Net::FTP::DirectorySnapshot.new(old_listing, generation: "conn-123")

begin
  new_listing = ftp.mlsd("/mirror")
  new = Net::FTP::DirectorySnapshot.new(new_listing,
                                       generation: "conn-123",
                                       complete: true)
rescue Net::FTPError
  # The listing was only read partially: keep what we got, but mark it
  # incomplete so nothing is wrongly reported as deleted.
  new = Net::FTP::DirectorySnapshot.new(new_listing || [],
                                       generation: "conn-123",
                                       complete: false)
end

result = Net::FTP::DirectoryDiff.diff(old, new)
result.renames.each do |rename|
  # rename.old_path, rename.new_path, rename.basis, rename.weak?
  move_local_file(rename.old_path, rename.new_path) if rename.reuse_local_copy?
end
# Only these entries actually have to be downloaded.
result.entries_to_download
```

When the new listing is incomplete, matches are returned through
`result.pending_renames` instead of `result.renames`, and missing objects go
to `result.unconfirmed_removals` rather than `result.deletions`.  A `unique`
value shared by several paths is reported under `result.ambiguities` instead
of producing an arbitrary one-to-one rename.

## Development

After checking out the repo, run `bin/setup` to install dependencies. Then, run `rake test` to run the tests. You can also run `bin/console` for an interactive prompt that will allow you to experiment.

To install this gem onto your local machine, run `bundle exec rake install`. To release a new version, update the version number in `version.rb`, and then run `bundle exec rake release`, which will create a git tag for the version, push git commits and tags, and push the `.gem` file to [rubygems.org](https://rubygems.org).

## Contributing

Bug reports and pull requests are welcome on GitHub at https://github.com/ruby/net-ftp.
