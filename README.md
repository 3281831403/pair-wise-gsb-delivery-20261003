# MaxMind DB Reader Ruby API

## Description

This is the Ruby API for reading [MaxMind
DB](https://maxmind.github.io/MaxMind-DB/) files. MaxMind DB is a binary
file format that stores data indexed by IP address subnets (IPv4 or IPv6).

## Installation

```
gem install maxmind-db
```

## Usage

```ruby
require 'maxmind/db'

reader = MaxMind::DB.new('GeoIP2-City.mmdb', mode: MaxMind::DB::MODE_MEMORY)

record = reader.get('1.1.1.1')
if record.nil?
  puts '1.1.1.1 was not found in the database'
else
  puts record['country']['iso_code']
  puts record['country']['names']['en']
end

reader.close
```

## Type audit

Two fields can both decode to the same Ruby value (for example `7`) while
using different binary encodings and widths. `DB#audit` returns a read-only
`MaxMind::DB::AuditReport` that links each logical field to the type the
generator actually encoded, the exact byte ranges used, and the pointer
reference/definition locations for fields reached through pointers:

```ruby
reader = MaxMind::DB.new('GeoIP2-City.mmdb', mode: MaxMind::DB::MODE_MEMORY)

report = reader.audit('1.1.1.1')
report['a'].type_name        # => "uint16" (the original wire type)
report['a'].range            # => [3, 5] (half-open byte offsets in the file)
report['c'].type_name        # => "pointer"
report['c'].resolved_type_name # => "uint32" (the type at the pointer target)
report['c'].pointer          # => { "site_offset" => 14, "target_offset" => 7, ... }
report.shared_groups         # fields sharing one physical value, e.g. b and c
report.to_h                  # JSON-safe snapshot of the full evidence

# Optionally present only selected fields (names or nested path arrays); the
# whole record is still decoded and traced, and `get` is never affected.
reader.audit('1.1.1.1', fields: %w[a b c])
reader.close
```

The audit is a separate, read-only decode through the same bounded decoder as
`get`; it never changes the values returned by `get` or the database bytes.
For raw data-section buffers, `MaxMind::DB::Decoder#audit(offset)` provides
the same report with buffer-relative offsets.

For more information see the
[documentation](https://www.rubydoc.info/gems/maxmind-db).

## Requirements

This code requires Ruby version 3.2 or higher.

## Contributing

Patches and pull requests are encouraged. Please include unit tests
whenever possible.

## Support

Please report all issues with this code using the [GitHub issue
tracker](https://github.com/maxmind/MaxMind-DB-Reader-ruby/issues).

If you are having an issue with a MaxMind service that is not specific to the
client API, please see [our support page](https://support.maxmind.com/knowledge-base).

## Versioning

This library uses [Semantic Versioning](https://semver.org/).

## Copyright and License

This software is Copyright (c) 2018 - 2026 by MaxMind, Inc.

This is free software, licensed under the [Apache License, Version
2.0](LICENSE-APACHE) or the [MIT License](LICENSE-MIT), at your option.
