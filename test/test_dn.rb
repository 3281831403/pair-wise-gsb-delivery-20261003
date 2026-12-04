require_relative 'test_helper'
require_relative '../lib/net/ldap/dn'

class TestDN < Test::Unit::TestCase
  def test_escape
    assert_equal '\\,\\+\\"\\\\\\<\\>\\;', Net::LDAP::DN.escape(',+"\\<>;')
  end

  def test_escape_pound_sign
    assert_equal '\\#test', Net::LDAP::DN.escape('#test')
  end

  def test_escape_space
    assert_equal '\\ before_after\\ ', Net::LDAP::DN.escape(' before_after ')
  end

  def test_retain_spaces
    dn = Net::LDAP::DN.new('CN=Foo.bar.baz, OU=Foo   \ ,OU=\  Bar, O=Baz')
    assert_equal "CN=Foo.bar.baz, OU=Foo   \\ ,OU=\\  Bar, O=Baz", dn.to_s
    assert_equal ["CN", "Foo.bar.baz", "OU", "Foo    ", "OU", "  Bar", "O", "Baz"], dn.to_a
  end

  def test_escape_on_initialize
    dn = Net::LDAP::DN.new('cn', ',+"\\<>;', 'ou=company')
    assert_equal 'cn=\\,\\+\\"\\\\\\<\\>\\;,ou=company', dn.to_s
  end

  def test_to_a
    dn = Net::LDAP::DN.new('cn=James, ou=Company\\,\\20LLC')
    assert_equal ['cn', 'James', 'ou', 'Company, LLC'], dn.to_a
  end

  def test_to_a_parenthesis
    dn = Net::LDAP::DN.new('cn =  \ James , ou  =  "Comp\28ny"  ')
    assert_equal ['cn', ' James ', 'ou', 'Comp(ny'], dn.to_a
  end

  def test_to_a_hash_symbol
    dn = Net::LDAP::DN.new('1.23.4=  #A3B4D5  ,ou=Company')
    assert_equal ['1.23.4', '#A3B4D5', 'ou', 'Company'], dn.to_a
  end

  def test_bad_input_raises_error
    [
      'cn=James,',
      'cn=#aa aa',
      'cn="James',
      'cn=J\ames',
      'cn=\\',
      '1.2.d=Value',
      'd1.2=Value',
    ].each do |input|
      dn = Net::LDAP::DN.new(input)
      assert_raises(Net::LDAP::InvalidDNError) { dn.to_a }
    end
  end

  def test_each_rdn_keeps_multi_valued_rdn_together
    dn = Net::LDAP::DN.new('cn=foo\\+bar+uid=u1,ou=org')
    assert_equal(
      [[['cn', 'foo+bar'], ['uid', 'u1']], [['ou', 'org']]],
      dn.each_rdn.to_a
    )
    assert_equal(dn.each_rdn.to_a, dn.to_rdn_a)
  end

  def test_each_rdn_distinguishes_escaped_plus_from_real_plus
    dn = Net::LDAP::DN.new('cn=foo\\+bar+uid=u1,ou=org')
    assert_equal 'cn=foo\\+bar+uid=u1,ou=org', dn.to_s

    adjacent = Net::LDAP::DN.new('cn=foo\\+bar,uid=u1,ou=org')
    assert_equal(
      [[['cn', 'foo+bar']], [['uid', 'u1']], [['ou', 'org']]],
      adjacent.each_rdn.to_a
    )
  end

  def test_equality_ignores_pair_order_inside_an_rdn
    dn = Net::LDAP::DN.new('cn=foo\\+bar+uid=u1,ou=org')
    swapped = Net::LDAP::DN.new('uid=u1+cn=foo\\+bar,ou=org')

    assert_equal dn, swapped
    assert dn.eql?(swapped)
  end

  def test_equality_separates_attributes_in_adjacent_rdns
    dn = Net::LDAP::DN.new('cn=foo\\+bar+uid=u1,ou=org')
    adjacent = Net::LDAP::DN.new('cn=foo\\+bar,uid=u1,ou=org')

    refute_equal dn, adjacent
  end

  def test_equality_type_case_insensitive_but_value_case_exact
    dn = Net::LDAP::DN.new('cn=foo+uid=u1,ou=org')
    upper_types = Net::LDAP::DN.new('CN=foo+UID=u1,OU=org')
    different_value = Net::LDAP::DN.new('cn=FOO+uid=u1,ou=org')

    assert_equal dn, upper_types
    refute_equal dn, different_value
  end

  def test_equality_returns_a_boolean_for_other_objects
    dn = Net::LDAP::DN.new('cn=foo,ou=org')

    refute dn == 'cn=foo,ou=org'
    refute dn == nil
    refute dn == Net::LDAP::DN.new('cn=bar,ou=org')
  end

  def test_duplicate_attribute_type_keeps_every_value
    dn = Net::LDAP::DN.new('cn=a+cn=b,ou=org')
    assert_equal(
      [[['cn', 'a'], ['cn', 'b']], [['ou', 'org']]],
      dn.each_rdn.to_a
    )

    assert_equal dn, Net::LDAP::DN.new('cn=b+cn=a,ou=org')
    refute_equal dn, Net::LDAP::DN.new('cn=a,ou=org')
  end

  def test_ancestor_and_parent
    node = Net::LDAP::DN.new('cn=foo+uid=u1,ou=org')
    org = Net::LDAP::DN.new('ou=org')

    assert org.ancestor?(node)
    refute node.ancestor?(node)
    refute org.ancestor?(Net::LDAP::DN.new('ou=other'))
    assert_equal 'ou=org', node.parent.to_s
    assert_nil org.parent
    assert org.root?
    refute node.root?
  end

  def test_ancestor_uses_full_suffix
    base = Net::LDAP::DN.new('dc=example,dc=com')
    deep = Net::LDAP::DN.new('cn=leaf,uid=u1,ou=org,dc=example,dc=com')

    assert base.ancestor?(deep)
    refute Net::LDAP::DN.new('ou=org').ancestor?(base)
    assert_equal 'uid=u1,ou=org,dc=example,dc=com', deep.parent.to_s
  end

  def test_hex_escape_decodes_but_original_string_is_retained
    dn = Net::LDAP::DN.new('cn=foo\\2cbar,ou=org')

    assert_equal 'cn=foo\\2cbar,ou=org', dn.to_s
    assert_equal [['cn', 'foo,bar'], ['ou', 'org']], dn.each_pair.to_a
    assert_equal(
      [[['cn', 'foo,bar']], [['ou', 'org']]],
      dn.each_rdn.to_a
    )
  end

  def test_legacy_constructor_round_trip
    dn = Net::LDAP::DN.new('cn', 'James', 'ou=Company')

    assert_equal 'cn=James,ou=Company', dn.to_s
    assert_equal ['cn', 'James', 'ou', 'Company'], dn.to_a
    assert_equal(
      [[['cn', 'James']], [['ou', 'Company']]],
      dn.each_rdn.to_a
    )
  end

  def test_each_pair_and_each_rdn_without_block_return_enumerators
    dn = Net::LDAP::DN.new('cn=foo+uid=u1,ou=org')

    assert_kind_of Enumerator, dn.each_pair
    assert_kind_of Enumerator, dn.each_rdn
    assert_equal [['cn', 'foo'], ['uid', 'u1'], ['ou', 'org']], dn.each_pair.to_a
  end
end
