require_relative 'test_helper'

class TestEntry < Test::Unit::TestCase
  def setup
    @entry = Net::LDAP::Entry.new 'cn=Barbara,o=corp'
  end

  def test_dn
    assert_equal 'cn=Barbara,o=corp', @entry.dn
  end

  def test_empty_array_when_accessing_nonexistent_attribute
    assert_equal [], @entry['sn']
  end

  def test_attribute_assignment
    @entry['sn'] = 'Jensen'
    assert_equal ['Jensen'], @entry['sn']
    assert_equal ['Jensen'], @entry.sn
    assert_equal ['Jensen'], @entry[:sn]

    @entry[:sn] = 'Jensen'
    assert_equal ['Jensen'], @entry['sn']
    assert_equal ['Jensen'], @entry.sn
    assert_equal ['Jensen'], @entry[:sn]

    @entry.sn = 'Jensen'
    assert_equal ['Jensen'], @entry['sn']
    assert_equal ['Jensen'], @entry.sn
    assert_equal ['Jensen'], @entry[:sn]
  end

  def test_case_insensitive_attribute_names
    @entry['sn'] = 'Jensen'
    assert_equal ['Jensen'], @entry.sn
    assert_equal ['Jensen'], @entry.Sn
    assert_equal ['Jensen'], @entry.SN
    assert_equal ['Jensen'], @entry['sn']
    assert_equal ['Jensen'], @entry['Sn']
    assert_equal ['Jensen'], @entry['SN']
  end

  def test_to_h
    @entry['sn'] = 'Jensen'
    expected     = {
      dn: ['cn=Barbara,o=corp'],
      sn: ['Jensen'],
    }
    duplicate = @entry.to_h
    assert_equal expected, duplicate

    # check that changing the duplicate
    # does not affect the internal state
    duplicate.delete(:sn)
    assert_not_equal duplicate, @entry.to_h
  end

  def test_equal_operator
    entry_two = Net::LDAP::Entry.new 'cn=Barbara,o=corp'
    assert_equal @entry, entry_two

    @entry['sn'] = 'Jensen'
    assert_not_equal @entry, entry_two

    entry_two['sn'] = 'Jensen'
    assert_equal @entry, entry_two
  end

  def test_attribute_description_is_case_insensitive_and_option_order_independent
    assert_equal 'cn;lang-en;phonetic',
                 Net::LDAP::Entry.attribute_description('CN;phonetic;LANG-en')
    assert_equal 'cn', Net::LDAP::Entry.attribute_description('CN')
    assert_equal 'cn;lang-fr',
                 Net::LDAP::Entry.attribute_description('cn;lang-fr')
  end

  def test_lookup_by_attribute_description_identity
    @entry['cn;LANG-en;phonetic'] = 'red'
    @entry['CN;phonetic;lang-en'] = 'blue'
    @entry['cn;lang-fr'] = 'bordeaux'
    @entry['cn'] = 'plain'

    assert_equal %w[red blue], @entry['cn;phonetic;lang-en']
    assert_equal ['bordeaux'], @entry['cn;lang-fr']
    assert_equal ['plain'], @entry['cn']
    assert_equal ['plain'], @entry.cn
  end
end

class TestEntryLDIF < Test::Unit::TestCase
  def setup
    @entry = Net::LDAP::Entry.from_single_ldif_string(
      %Q{dn: something
foo: foo
barAttribute: bar
      },
    )
  end

  def test_attribute
    assert_equal ['foo'], @entry.foo
    assert_equal ['foo'], @entry.Foo
  end

  def test_modify_attribute
    @entry.foo = 'bar'
    assert_equal ['bar'], @entry.foo

    @entry.fOo = 'baz'
    assert_equal ['baz'], @entry.foo
  end

  def test_option_identity_keeps_source_spelling_and_position
    ldif = [
      'dn: cn=a,dc=lab',
      'cn;LANG-en;phonetic: red',
      'CN;phonetic;lang-en: blue',
      'cn;lang-fr: bordeaux',
      ''
    ].join("\n")
    entry = Net::LDAP::Entry.from_single_ldif_string(ldif)

    assert_equal %w[red blue], entry['cn;phonetic;lang-en']
    assert_equal ['bordeaux'], entry['cn;lang-fr']
    assert_equal [], entry['cn']
    assert_equal [
      ['cn;LANG-en;phonetic', 2],
      ['CN;phonetic;lang-en', 3]
    ], entry.attribute_provenance('cn;phonetic;lang-en')
  end

  def test_ldif_name_modes
    ldif = [
      'dn: cn=a,dc=lab',
      'cn;LANG-en;phonetic: red',
      'CN;phonetic;lang-en: blue',
      ''
    ].join("\n")
    entry = Net::LDAP::Entry.from_single_ldif_string(ldif)

    canonical = entry.to_ldif(:canonical)
    assert_equal 2, canonical.scan(/^cn;lang-en;phonetic: /).size

    source = entry.to_ldif(:source)
    assert_match(/^cn;LANG-en;phonetic: red$/, source)
    assert_match(/^CN;phonetic;lang-en: blue$/, source)

    assert_equal entry.to_ldif, entry.to_ldif(:legacy)
  end

  def test_binary_value_survives_canonical_ldif_round_trip
    value = "\x00\xffbinary".b
    encoded = [value].pack('m').delete("\n")
    ldif = [
      'dn: cn=a,dc=lab',
      "cn;LANG-en;phonetic:: #{encoded}",
      ''
    ].join("\n")
    entry = Net::LDAP::Entry.from_single_ldif_string(ldif)

    assert_equal value, entry['cn;phonetic;lang-en'].first

    reread = Net::LDAP::Entry.from_single_ldif_string(
      entry.to_ldif(:canonical)
    )
    assert_equal value, reread['cn;phonetic;lang-en'].first
    assert_equal 'cn;lang-en;phonetic',
                 reread.attribute_provenance('CN;phonetic;LANG-en').first.first
  end
end
