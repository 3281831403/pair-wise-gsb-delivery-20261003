# -*- ruby encoding: utf-8 -*-
require 'test/unit'
require_relative '../lib/net/ldap'

class TestSubschema < Test::Unit::TestCase
  ROOT_DN = ""
  DN_A = "cn=subschemaA,cn=schema"
  DN_B = "cn=subschemaB,cn=schema"
  DN_C = "cn=subschemaC,cn=schema"

  DISPLAY_NAME_A =
    "( 2.16.840.1.113730.3.1.241 NAME 'displayName' " \
    "DESC 'RFC2798: preferred name to be called' EQUALITY caseIgnoreMatch " \
    "SYNTAX 1.3.6.1.4.1.1466.115.121.1.15{256} )"
  DISPLAY_NAME_C =
    "( 1.2.840.113556.1.2.13 NAME 'displayName' " \
    "DESC 'The display name for an object' SINGLE-VALUE " \
    "SYNTAX 1.3.6.1.4.1.1466.115.121.1.15 )"
  PERSON_A =
    "( 2.5.6.6 NAME 'person' SUP top STRUCTURAL " \
    "MUST ( sn $ cn ) MAY ( userPassword $ telephoneNumber ) )"
  PERSON_C =
    "( 1.2.3.4 NAME 'person' AUXILIARY MAY displayName )"

  # Local stand-in for a directory connection. It answers the root DSE and
  # each configured subschema subentry from in-memory entries and keeps a
  # call log so tests can verify what was requested without a live server.
  class FakeConnection
    Result = Struct.new(:result_code, :message, :success?)

    # Bases whose search must report an LDAP failure rather than raising.
    EMPTY_BASES = [].freeze

    attr_reader :calls

    def initialize(responses, failures = [])
      @responses = responses
      @failures = failures
      @empty_bases = []
      @calls = []
    end

    def search(args)
      @calls << args

      raise "connection unavailable for #{args[:base].inspect}" if
        @failures.include?(args[:base])

      entries = @responses.fetch(args[:base], [])
      entries.each { |entry| yield entry }

      return nil if @empty_bases.include?(args[:base])

      Result.new(Net::LDAP::ResultCodeSuccess, "Success", true)
    end

    def mark_empty(base)
      @empty_bases ||= []
      @empty_bases << base
    end
  end

  def setup
    root_dse = Net::LDAP::Entry.new(ROOT_DN)
    root_dse[:subschemaSubentry] = [DN_A, DN_B, DN_C]

    schema_a = Net::LDAP::Entry.new(DN_A)
    schema_a[:attributetypes] = [
      DISPLAY_NAME_A,
      "( 2.5.4.3 NAME ( 'cn' 'commonName' ) SUP name )",
    ]
    schema_a[:objectclasses] = [PERSON_A]

    schema_c = Net::LDAP::Entry.new(DN_C)
    schema_c[:attributetypes] = [DISPLAY_NAME_C]
    schema_c[:objectclasses] = [PERSON_C]

    responses = {
      ROOT_DN => [root_dse],
      DN_A    => [schema_a],
      DN_C    => [schema_c],
    }

    @connection = FakeConnection.new(responses, [DN_B])
    @ldap = Net::LDAP.new
    @ldap.connection = @connection
  end

  def test_discovers_every_announced_source_in_order
    subschema = @ldap.search_subschema

    assert_equal [DN_A, DN_B, DN_C], subschema.source_dns
    assert_equal [DN_A, DN_C],
                 subschema.sources.select(&:available?).map(&:dn)
  end

  def test_failed_source_keeps_error_without_dropping_others
    subschema = @ldap.search_subschema

    assert_equal [DN_B], subschema.missing_source_dns
    assert_equal [[DN_A, DN_C]],
                 [subschema.sources.select(&:available?).map(&:dn)]

    errors = subschema.errors
    assert_equal [DN_B], errors.map(&:first)
    assert_equal Net::LDAP::ResultCodeOperationsError, errors.first.last.code
    assert_match(/connection unavailable/, errors.first.last.message)
  end

  def test_same_name_lookup_shows_ambiguity_in_discovery_order
    subschema = @ldap.search_subschema

    matches = subschema.attribute_type("displayName")

    assert_equal [DN_A, DN_C], matches.map(&:first)
    assert_equal ["RFC2798: preferred name to be called",
                  "The display name for an object"],
                 matches.map { |_dn, definition| definition.description }
    assert_equal [DN_A, DN_C],
                 subschema.ambiguous_attribute_types.fetch("displayName")
                       .map(&:first)
  end

  def test_strict_lookup_raises_on_conflicting_definitions
    subschema = @ldap.search_subschema

    error = assert_raise(Net::LDAP::SubschemaAmbiguityError) do
      subschema.attribute_type("displayName", :strict => true)
    end
    assert_match(/displayName/, error.message)
    assert_match(Regexp.new(Regexp.escape(DN_A)), error.message)
    assert_match(Regexp.new(Regexp.escape(DN_C)), error.message)
  end

  def test_strict_lookup_accepts_matching_definitions
    schema_c = Net::LDAP::Entry.new(DN_C)
    schema_c[:attributetypes] = [DISPLAY_NAME_A]
    @connection.instance_variable_get(:@responses)[DN_C] = [schema_c]
    @connection.instance_variable_set(:@failures, [])

    subschema = @ldap.search_subschema
    matches = subschema.attribute_type("displayName", :strict => true)

    assert_equal [DN_A, DN_C], matches.map(&:first)
    assert_empty subschema.ambiguous_attribute_types
  end

  def test_priority_lookup_reads_explicit_order
    subschema = @ldap.search_subschema

    dn, definition =
      subschema.attribute_type("displayName", :priority => [DN_C, DN_A])

    assert_equal DN_C, dn
    assert_equal "The display name for an object", definition.description

    dn, = subschema.attribute_type("displayName", :priority => [DN_A, DN_C])
    assert_equal DN_A, dn
  end

  def test_priority_falls_through_sources_missing_the_name
    subschema = @ldap.search_subschema

    dn, definition =
      subschema.attribute_type("cn", :priority => [DN_C, DN_A])

    assert_equal DN_A, dn
    assert_equal %w(cn commonName), definition.names
  end

  def test_retry_only_requests_missing_sources
    subschema = @ldap.search_subschema
    calls_before_retry = @connection.calls.size

    schema_b = Net::LDAP::Entry.new(DN_B)
    schema_b[:attributetypes] = [DISPLAY_NAME_C]
    @connection.instance_variable_get(:@responses)[DN_B] = [schema_b]
    @connection.instance_variable_set(:@failures, [])

    transitions = subschema.retry_missing_sources!

    assert_equal(
      { DN_B => { :before => :missing, :after => :available } },
      transitions,
    )
    assert_empty subschema.missing_source_dns
    assert_equal [DN_A, DN_B, DN_C], subschema.source_dns

    retried_bases =
      @connection.calls[calls_before_retry..].map { |call| call[:base] }
    assert_equal [DN_B], retried_bases
  end

  def test_retry_reports_still_missing_sources
    subschema = @ldap.search_subschema

    transitions = subschema.retry_missing_sources!

    assert_equal(
      { DN_B => { :before => :missing, :after => :missing } },
      transitions,
    )
    assert_equal [DN_B], subschema.missing_source_dns
  end

  def test_retry_without_missing_sources_makes_no_requests
    schema_b = Net::LDAP::Entry.new(DN_B)
    schema_b[:attributetypes] = [DISPLAY_NAME_A]
    @connection.instance_variable_get(:@responses)[DN_B] = [schema_b]
    @connection.instance_variable_set(:@failures, [])

    subschema = @ldap.search_subschema
    calls_before = @connection.calls.size

    assert_empty subschema.retry_missing_sources!
    assert_equal calls_before, @connection.calls.size
  end

  def test_legacy_entry_method_returns_first_available_source
    entry = @ldap.search_subschema_entry

    assert_equal DN_A, entry.dn
    assert_include entry.attributetypes, DISPLAY_NAME_A
  end

  def test_legacy_entry_method_returns_empty_entry_without_sources
    connection = FakeConnection.new({ ROOT_DN => [] }, [])
    ldap = Net::LDAP.new
    ldap.connection = connection

    entry = ldap.search_subschema_entry

    assert_kind_of Net::LDAP::Entry, entry
    assert_empty entry.attribute_names - [:dn]
    assert_equal "", entry.dn
  end

  def test_definition_parser_extracts_rfc4512_clauses
    definition =
      Net::LDAP::Subschema.parse_definition(
        "( 2.5.4.3 NAME ( 'cn' 'commonName' ) DESC 'common name' " \
        "SUP name EQUALITY caseIgnoreMatch SINGLE-VALUE )",
      )

    assert_equal "2.5.4.3", definition.oid
    assert_equal %w(cn commonName), definition.names
    assert_equal "common name", definition.description
    assert_equal "name", definition.sup
    assert_equal %w(SINGLE-VALUE), definition.flags
  end

  def test_search_calls_use_base_object_scope_and_ignore_caps
    @ldap.search_subschema

    @connection.calls.each do |call|
      assert_equal true, call[:ignore_server_caps]
      assert_equal Net::LDAP::SearchScope_BaseObject, call[:scope]
    end

    assert_equal [ROOT_DN, DN_A, DN_B, DN_C],
                 @connection.calls.map { |call| call[:base] }
  end

  def test_lookup_by_oid
    subschema = @ldap.search_subschema

    dn, definition = subschema.attribute_type("1.2.840.113556.1.2.13").first

    assert_equal DN_C, dn
    assert_equal "displayName", definition.name
  end

  def test_unknown_name_returns_empty_result
    subschema = @ldap.search_subschema

    assert_empty subschema.attribute_type("doesNotExist")
    assert_empty subschema.attribute_type("doesNotExist",
                                          :priority => [DN_A])
  end

  def test_object_classes_track_sources_and_ambiguity
    subschema = @ldap.search_subschema

    matches = subschema.object_class("person")

    assert_equal [DN_A, DN_C], matches.map(&:first)
    assert_equal [%w(STRUCTURAL), %w(AUXILIARY)],
                 matches.map { |_dn, definition| definition.flags }
    assert_equal [DN_A, DN_C],
                 subschema.ambiguous_object_classes.fetch("person")
                       .map(&:first)

    assert_raise(Net::LDAP::SubschemaAmbiguityError) do
      subschema.object_class("person", :strict => true)
    end
  end

  def test_empty_root_dse_returns_empty_subschema
    connection = FakeConnection.new({ ROOT_DN => [] }, [])
    ldap = Net::LDAP.new
    ldap.connection = connection

    subschema = ldap.search_subschema

    assert_empty subschema.sources
    assert_empty subschema.source_dns
    assert_empty subschema.errors
    assert_empty subschema.attribute_types
    assert_empty subschema.retry_missing_sources!
  end

  def test_exception_in_one_source_is_recorded_not_raised
    root_dse = Net::LDAP::Entry.new(ROOT_DN)
    root_dse[:subschemaSubentry] = [DN_A, DN_B]

    schema_a = Net::LDAP::Entry.new(DN_A)
    schema_a[:attributetypes] = [DISPLAY_NAME_A]

    connection = FakeConnection.new(
      { ROOT_DN => [root_dse], DN_A => [schema_a] },
      [DN_B],
    )
    ldap = Net::LDAP.new
    ldap.connection = connection

    subschema = assert_nothing_raised { ldap.search_subschema }

    assert_equal [DN_A, DN_B], subschema.source_dns
    assert_equal [DN_A],
                 subschema.sources.select(&:available?).map(&:dn)
    assert_equal Net::LDAP::ResultCodeOperationsError,
                 subschema.errors.first.last.code
  end

  def test_failed_search_result_is_recorded_and_retryable
    @connection.mark_empty(DN_B)
    @connection.instance_variable_set(:@failures, [])

    subschema = @ldap.search_subschema

    assert_equal [DN_B], subschema.missing_source_dns
    assert_equal [DN_A, DN_C],
                 subschema.sources.select(&:available?).map(&:dn)

    schema_b = Net::LDAP::Entry.new(DN_B)
    schema_b[:attributetypes] = [DISPLAY_NAME_A]
    @connection.instance_variable_get(:@responses)[DN_B] = [schema_b]
    @connection.instance_variable_set(:@empty_bases, [])

    transitions = subschema.retry_missing_sources!

    assert_equal(
      { DN_B => { :before => :missing, :after => :available } },
      transitions,
    )
    assert_empty subschema.missing_source_dns
  end
end
