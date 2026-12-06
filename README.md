# IPAddr

IPAddr provides a set of methods to manipulate an IP address.  Both
IPv4 and IPv6 are supported.

[![build](https://github.com/ruby/ipaddr/actions/workflows/test.yml/badge.svg)](https://github.com/ruby/ipaddr/actions/workflows/test.yml)

## Installation

This library is part of the standard ruby distribution as default gem
and synchronized periodically, but you can explicitly depend on this
gem with version constraints as necessary, like when you need a newer
version than comes with older versions of ruby.

For example, you can add this line to your application's Gemfile:

```ruby
gem 'ipaddr'
```

And then execute:

    $ bundle

Or install it yourself as:

    $ gem install ipaddr

## Usage

```ruby
require 'ipaddr'

ipaddr1 = IPAddr.new "3ffe:505:2::1"

p ipaddr1                   #=> #<IPAddr: IPv6:3ffe:0505:0002:0000:0000:0000:0000:0001/ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff>

p ipaddr1.to_s              #=> "3ffe:505:2::1"

ipaddr2 = ipaddr1.mask(48)  #=> #<IPAddr: IPv6:3ffe:0505:0002:0000:0000:0000:0000:0000/ffff:ffff:ffff:0000:0000:0000:0000:0000>

p ipaddr2.to_s              #=> "3ffe:505:2::"

ipaddr3 = IPAddr.new "192.168.2.0/24"

p ipaddr3                   #=> #<IPAddr: IPv4:192.168.2.0/255.255.255.0>

IPAddr.new("2001:db8::/64").reverse_network
#=> "0.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2.ip6.arpa"

IPAddr.from_reverse("2.168.192.in-addr.arpa").cidr
#=> "192.168.2.0/24"
```

## Reverse lookup plans

`IPAddr#reverse` keeps its original host-oriented behavior.  Use
`IPAddr#reverse_network` for the canonical reverse zone of an aligned
IPv6 network (or octet-aligned IPv4 network).  If a prefix does not
fall on a label boundary, `reverse_network` and `reverse_zones` return
the exact split records, each carrying its actual network coverage.

`IPAddr.reverse_plan` combines network requests, removes coverage that
is already delegated, and emits only the zones this plan is responsible
for.  Requests that overlap are unioned and adjacent label-aligned
ranges are coalesced.  Existing delegations are retained as records with
their owner.

```ruby
requests = ["2001:db8::/62"]
delegations = [
  ["2001:db8:0:2::/64", "other group"],
]

plan = IPAddr.reverse_plan(requests, delegations)
plan.publish.map(&:to_s)
#=> three /64 reverse zones

plan.delegated.first.network.cidr
#=> "2001:db8:0:2::/64"
plan.delegated.first.owner
#=> "other group"

plan.readback.map(&:cidr)
#=> the three published /64 networks, parsed back from their zone names
plan.verified?
#=> true
```

Plans also accept a request label or hash for provenance:

```ruby
plan = IPAddr.reverse_plan([
  { network: "2001:db8::/65", name: "request-a" },
  { network: "2001:db8:0:0:8000::/65", name: "request-b" },
])
plan.publish.first.source_ids
#=> ["request-a", "request-b"]
plan.readback.first.cidr
#=> "2001:db8::/64"
```

## Alternative

The [ipaddress](https://rubygems.org/gems/ipaddress) gem is a popular,
extensive library for manipulating IP addresses with a layer of
compatibility with `ipaddr`.  If you need a richer set of features
than `ipaddr` has, try this library instead.

## Development

After checking out the repo, run `bundle install` to install dependencies. Then, run `rake test` to run the tests.

To install this gem onto your local machine, run `bundle exec rake install`. To release a new version, update the version number in `version.rb`, and then run `bundle exec rake release`, which will create a git tag for the version, push git commits and tags, and push the `.gem` file to [rubygems.org](https://rubygems.org).

## Contributing

Bug reports and pull requests are welcome on GitHub at https://github.com/ruby/ipaddr.

## License

The gem is available as open source under the terms of the [2-Clause BSD License](https://opensource.org/licenses/BSD-2-Clause).
