# -*- ruby encoding: utf-8 -*-

# Objects of this class aggregate the schema (subschema) information that a
# directory may publish under several subschema subentries. RFC 4512 allows
# the root DSE's +subschemaSubentry+ attribute to carry multiple values, each
# of them naming an entry holding part of the directory schema. A single
# subschema entry therefore does not necessarily describe every attribute or
# object class in use.
#
# A Net::LDAP::Subschema keeps one Net::LDAP::SubschemaSource per discovered
# subschema subentry, in the order the names were announced by the server.
# Sources that could not be read are retained with an error record instead of
# being dropped, so one failing request never discards the results returned
# by the other sources.
class Net::LDAP::Subschema
  # A tokenizer for the attribute-type and object-class definition syntax
  # described in RFC 4512 sections 4.1.2 and 4.2.1. Definitions are strings
  # such as:
  #
  #   ( 2.5.4.3 NAME 'cn' SUP name DESC 'RFC4512: common name' )
  #
  # Parentheses and bare words are returned as individual tokens while
  # single-quoted strings are returned without their surrounding quotes.
  DEFINITION_TOKEN = /[()]|'[^']*'|[^\s()']+/

  # Represents one subschema subentry discovered in the directory.
  #
  # +dn+::    The subschema subentry DN as announced by the server.
  # +entry+:: The Net::LDAP::Entry returned for the subentry, or +nil+ when
  #           the subentry could not be read.
  # +error+:: A Net::LDAP operation result describing the read failure, or
  #           +nil+ when the subentry was read successfully.
  Source = Struct.new(:dn, :entry, :error) do
    # Returns true when the subentry was read and yielded a schema Entry.
    def available?
      !entry.nil?
    end
  end

  # A parsed attribute type or object class definition.
  #
  # +oid+::         The numeric OID or short name leading the definition.
  # +names+::       Every value of the NAME clause (aliases included).
  # +description+:: The DESC clause, if present.
  # +sup+::         The SUP clause, if present.
  # +syntax+::      The SYNTAX clause of attribute types, if present.
  # +flags+::       Boolean keywords such as SINGLE-VALUE or OBSOLETE.
  # +raw+::         The original definition string as returned by the server.
  Definition = Struct.new(:oid, :names, :description, :sup, :syntax, :flags, :raw) do
    # The primary name of the definition, falling back to its OID.
    def name
      names.first || oid
    end
  end

  # Builds an empty collection. The block given here is stored and called
  # with a subschema DN whenever a subentry has to be fetched; it must return
  # a hash with +:entry+ and +:error+ keys. Keeping the fetcher on the object
  # allows failed sources to be retried later without rediscovering the root
  # DSE.
  def initialize(&fetcher)
    @sources = []
    @fetcher = fetcher
  end

  # The subschema sources in discovery order. Failed reads are included and
  # carry an +error+ instead of an +entry+.
  attr_reader :sources

  # Adds a source record to the collection, preserving discovery order.
  def add_source(dn, entry, error)
    @sources << Source.new(dn, entry, error)
  end

  # The DNs that were announced by the server, in discovery order.
  def source_dns
    @sources.map(&:dn)
  end

  # The sources whose schema entry could not be read.
  def failed_sources
    @sources.reject(&:available?)
  end

  # The DNs of sources whose schema entry could not be read.
  def missing_source_dns
    failed_sources.map(&:dn)
  end

  # The read problems recorded for failed sources, in discovery order. Each
  # entry pairs the source DN with its Net::LDAP operation result.
  def errors
    failed_sources.map { |source| [source.dn, source.error] }
  end

  # Reads every source that previously failed again. Sources already loaded
  # are left untouched and are not requested a second time.
  #
  # Returns a hash keyed by the retried DN. Each value exposes the state
  # transition as +:before+ and +:after+, both set to either +:available+ or
  # +:missing+, so the caller can match a retry result against the statuses
  # observed beforehand. An empty hash means there was nothing to retry.
  def retry_missing_sources!
    failed_sources.each_with_object({}) do |source, transitions|
      transitions[source.dn] = {
        :before => source.available? ? :available : :missing,
        :after  => :missing,
      }

      refreshed = @fetcher.call(source.dn)
      source.entry = refreshed[:entry]
      source.error = refreshed[:error]

      transitions[source.dn][:after] =
        source.available? ? :available : :missing
    end
  end

  # Every attribute type definition published by the available sources, in
  # discovery order. Each entry pairs the source DN with the parsed
  # Definition, which makes same-name disagreements between sources visible.
  def attribute_types
    definitions(:attributetypes)
  end

  # Looks up one attribute type by name or OID.
  #
  # Without options, every matching definition is returned in discovery
  # order, one pair per providing source.
  #
  #   subschema.attribute_type("displayName")
  #   # => [["cn=schemaA,...", #<Definition ...>],
  #         ["cn=schemaC,...", #<Definition ...>]]
  #
  # +:strict+:: When true, raises Net::LDAP::SubschemaAmbiguityError if two
  #             sources publish different definitions under the same name.
  # +:priority+:: An explicit ordering of source DNs. The definition from
  #               the first source in this list that provides the name is
  #               returned as a single +[dn, definition]+ pair.
  def attribute_type(name, strict: false, priority: nil)
    resolve(definitions(:attributetypes), name, strict, priority)
  end

  # Reports names that carry different definitions across sources. Returns a
  # hash keyed by the shared name; each value lists the disagreeing
  # +[source_dn, definition]+ pairs in discovery order.
  def ambiguous_attribute_types
    conflicts(definitions(:attributetypes))
  end

  # Every object class definition published by the available sources, in
  # discovery order.
  def object_classes
    definitions(:objectclasses)
  end

  # Looks up one object class by name or OID. Accepts the same +:strict+ and
  # +:priority+ options as #attribute_type.
  def object_class(name, strict: false, priority: nil)
    resolve(definitions(:objectclasses), name, strict, priority)
  end

  # Reports object class names that carry different definitions across
  # sources.
  def ambiguous_object_classes
    conflicts(definitions(:objectclasses))
  end

  private

  def definitions(attribute)
    @sources.select(&:available?).flat_map do |source|
      Array(source.entry[attribute]).map do |raw|
        [source.dn, self.class.parse_definition(raw)]
      end
    end
  end

  def resolve(all_definitions, name, strict, priority)
    key = name.to_s.downcase
    matches = all_definitions.select do |_dn, definition|
      definition.oid == name.to_s ||
        definition.names.map(&:downcase).include?(key)
    end

    if priority
      resolve_by_priority(matches, priority)
    elsif strict
      resolve_strict(matches, name)
    else
      matches
    end
  end

  def resolve_strict(matches, name)
    distinct = matches.map { |_dn, definition| normalize(definition.raw) }.uniq

    if distinct.size > 1
      raise Net::LDAP::SubschemaAmbiguityError,
            "ambiguous schema definition for #{name.inspect} across " \
            "#{distinct.size} sources: #{matches.map(&:first).join(', ')}"
    end

    matches
  end

  def resolve_by_priority(matches, priority)
    by_source = matches.to_h

    priority.each do |dn|
      definition = by_source[dn]
      return [dn, definition] if definition
    end

    []
  end

  def conflicts(all_definitions)
    grouped = all_definitions.group_by { |_dn, definition| definition.name }

    grouped.each_with_object({}) do |(name, pairs), result|
      distinct = pairs.map { |_dn, definition| normalize(definition.raw) }.uniq
      result[name] = pairs if distinct.size > 1
    end
  end

  def normalize(raw)
    raw.to_s.gsub(/\s+/, " ").strip
  end

  class << self
    # Parses one RFC 4512 attribute-type or object-class definition string
    # into a Definition. Unknown clauses are ignored rather than rejected so
    # future schema extensions do not break local structure checks.
    def parse_definition(raw)
      tokens = tokenize(raw)
      definition = Definition.new(nil, [], nil, nil, nil, [], raw)

      tokens.each_with_index do |token, index|
        case token
        when "(" then next
        when ")" then next
        when "NAME"
          definition.names = collect_names(tokens, index)
        when "DESC"
          definition.description = tokens[index + 1]
        when "SUP"
          definition.sup = tokens[index + 1]
        when "SYNTAX"
          definition.syntax = tokens[index + 1]
        else
          definition.oid ||= token unless clause_keyword?(token)
          definition.flags << token if boolean_keyword?(token)
        end
      end

      definition
    end

    private

    def tokenize(raw)
      raw.to_s.scan(DEFINITION_TOKEN).map do |token|
        token.delete_prefix("'").delete_suffix("'")
      end
    end

    def collect_names(tokens, index)
      values = []
      cursor = index + 1

      if tokens[cursor] == "("
        cursor += 1
        while tokens[cursor] && tokens[cursor] != ")"
          values << tokens[cursor]
          cursor += 1
        end
      else
        values << tokens[cursor]
      end

      values.compact
    end

    def clause_keyword?(token)
      %w(NAME DESC SUP EQUALITY ORDERING SUBSTR SYNTAX SINGLE-VALUE
         OBSOLETE COLLECTIVE NO-USER-MODIFICATION USAGE AUXILIARY
         STRUCTURAL ABSTRACT MAY MUST KIND).include?(token)
    end

    def boolean_keyword?(token)
      %w(SINGLE-VALUE OBSOLETE COLLECTIVE NO-USER-MODIFICATION
         AUXILIARY STRUCTURAL ABSTRACT).include?(token)
    end
  end
end
