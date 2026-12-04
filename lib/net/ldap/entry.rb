# -*- ruby encoding: utf-8 -*-
##
# Objects of this class represent individual entries in an LDAP directory.
# User code generally does not instantiate this class. Net::LDAP#search
# provides objects of this class to user code, either as block parameters or
# as return values.
#
# In LDAP-land, an "entry" is a collection of attributes that are uniquely
# and globally identified by a DN ("Distinguished Name"). Attributes are
# identified by short, descriptive words or phrases. Although a directory is
# free to implement any attribute name, most of them follow rigorous
# standards so that the range of commonly-encountered attribute names is not
# large.
#
# An attribute name is case-insensitive. Most directories also restrict the
# range of characters allowed in attribute names. To simplify handling
# attribute names, Net::LDAP::Entry internally converts them to a standard
# format. Therefore, the methods which take attribute names can take Strings
# or Symbols, and work correctly regardless of case or capitalization.
#
# An attribute consists of zero or more data items called <i>values.</i> An
# entry is the combination of a unique DN, a set of attribute names, and a
# (possibly-empty) array of values for each attribute.
#
# Class Net::LDAP::Entry provides convenience methods for dealing with LDAP
# entries. In addition to the methods documented below, you may access
# individual attributes of an entry simply by giving the attribute name as
# the name of a method call. For example:
#
#   ldap.search( ... ) do |entry|
#     puts "Common name: #{entry.cn}"
#     puts "Email addresses:"
#     entry.mail.each {|ma| puts ma}
#   end
#
# If you use this technique to access an attribute that is not present in a
# particular Entry object, a NoMethodError exception will be raised.
#
#--
# Ugly problem to fix someday: We key off the internal hash with a canonical
# form of the attribute name: convert to a string, downcase, then take the
# symbol. Unfortunately we do this in at least three places. Should do it in
# ONE place.
class Net::LDAP::Entry
  ##
  # This constructor is not generally called by user code.
  def initialize(dn = nil) #:nodoc:
    @myhash = {}
    @myhash[:dn] = [dn]
    @attribute_provenance = {}
  end

  ##
  # Use the LDIF format for Marshal serialization.
  def _dump(depth) #:nodoc:
    to_ldif
  end

  ##
  # Use the LDIF format for Marshal serialization.
  def self._load(entry) #:nodoc:
    from_single_ldif_string(entry)
  end

  class << self
    ##
    # Converts a single LDIF entry string into an Entry object. Useful for
    # Marshal serialization. If a string with multiple LDIF entries is
    # provided, an exception will be raised.
    def from_single_ldif_string(ldif)
      ds = Net::LDAP::Dataset.read_ldif(::StringIO.new(ldif))

      return nil if ds.empty?

      raise Net::LDAP::EntryOverflowError, "Too many LDIF entries" unless ds.size == 1

      entry = ds.to_entries.first

      return nil if entry.dn.nil?
      entry
    end

    ##
    # Canonicalizes an LDAP attribute name as a \Symbol. The name is
    # lowercased and, if present, a trailing equals sign is removed.
    def attribute_name(name)
      name = name.to_s.downcase
      name = name[0..-2] if name[-1] == ?=
      name.to_sym
    end

    ##
    # Returns the canonical identity of an LDAP attribute description. The
    # attribute type and every option are case-insensitive, and options are
    # unordered. For example, +cn;LANG-en;phonetic+ and
    # +CN;phonetic;lang-en+ have the same identity:
    # +cn;lang-en;phonetic+.
    def attribute_description(name)
      Net::LDAP::Dataset.attribute_description(name)
    end
  end

  ##
  # Sets or replaces the array of values for the provided attribute. The
  # attribute name is canonicalized prior to assignment.
  #
  # When an attribute is set using this, that attribute is now made
  # accessible through methods as well.
  #
  #   entry = Net::LDAP::Entry.new("dc=com")
  #   entry.foo             # => NoMethodError
  #   entry["foo"] = 12345  # => [12345]
  #   entry.foo             # => [12345]
  def []=(name, value)
    assign_attribute(name, Kernel::Array(value))
  end

  ##
  # Reads the array of values for the provided attribute. The attribute name
  # is canonicalized prior to reading. Returns an empty array if the
  # attribute does not exist.
  def [](name)
    description = self.class.attribute_description(name)
    exact = self.class.attribute_name(name)
    matches = []

    @myhash.each do |attribute, attribute_values|
      if self.class.attribute_description(attribute) == description
        matches << [attribute, attribute_values]
      end
    end

    if matches.size == 1 && matches.first[0] == exact
      return matches.first[1]
    end

    values = []
    matches.each do |_attribute, attribute_values|
      values.concat(attribute_values)
    end

    values
  end

  ##
  # Read the first value for the provided attribute. The attribute name
  # is canonicalized prior to reading. Returns nil if the attribute does
  # not exist.
  def first(name)
    self[name].first
  end

  ##
  # Returns the canonical identity for an attribute description.
  def attribute_description(name)
    self.class.attribute_description(name)
  end

  ##
  # Returns the first distinguished name (dn) of the Entry as a \String.
  def dn
    self[:dn].first.to_s
  end

  ##
  # Returns an array of the attribute names present in the Entry.
  def attribute_names
    @myhash.keys
  end

  ##
  # Returns the original spelling and source line for every value selected by
  # the provided attribute description. Values from attributes whose options
  # differ only in case or order are returned in the order in which those
  # attributes occur in the entry.
  def attribute_provenance(name)
    description = self.class.attribute_description(name)
    result = []

    @myhash.each do |attribute, values|
      next unless self.class.attribute_description(attribute) == description

      records = @attribute_provenance[attribute] || []
      values.each_with_index do |_value, index|
        record = records[index]
        result << (record ? [record[0], record[1]] : [attribute.to_s, nil])
      end
    end

    result
  end
  alias_method :provenance, :attribute_provenance

  ##
  # Returns each selected value together with its original spelling and
  # source line.
  def values_with_provenance(name)
    values = self[name]
    records = attribute_provenance(name)

    values.each_with_index.map do |value, index|
      record = records[index] || [name.to_s, nil]
      {
        :value => value,
        :attribute_name => record[0],
        :line => record[1]
      }
    end
  end
  alias_method :attribute_values_with_provenance, :values_with_provenance

  ##
  # Creates a duplicate of the internal Hash containing the attributes
  # of the entry.
  def to_h
    @myhash.dup
  end

  ##
  # Accesses each of the attributes present in the Entry.
  #
  # Calls a user-supplied block with each attribute in turn, passing two
  # arguments to the block: a Symbol giving the name of the attribute, and a
  # (possibly empty) \Array of data values.
  def each # :yields: attribute-name, data-values-array
    return unless block_given?
    attribute_names.each do|a|
      attr_name, values = a, @myhash[a]
      yield attr_name, values
    end
  end
  alias_method :each_attribute, :each

  ##
  # Converts the Entry to an LDIF-formatted String.
  #
  # With no arguments the historical output is preserved. Pass
  # <tt>:canonical</tt> (or <tt>:attribute_names => :canonical</tt>) to
  # normalize option case and order, or pass <tt>:source</tt> (or
  # <tt>:preserve_source => true</tt>) to write values under the spelling
  # that was read from the source record.
  def to_ldif(options = nil, **keyword_options)
    Net::LDAP::Dataset.from_entry(self).
      to_ldif_string(options, **keyword_options)
  end

  ##
  # Converts the Entry to LDIF using canonical attribute descriptions.
  def to_ldif_canonical
    to_ldif(:canonical)
  end

  ##
  # Converts the Entry to LDIF using the source spelling of each value.
  def to_ldif_with_source_names
    to_ldif(:source)
  end

  def respond_to?(sym, include_all = false) #:nodoc:
    return true if valid_attribute?(self.class.attribute_name(sym))
    return super
  end

  def method_missing(sym, *args, &block) #:nodoc:
    name = self.class.attribute_name(sym)

    if valid_attribute?(name )
      if setter?(sym) && args.size == 1
        value = args.first
        value = Array(value)
        self[name]= value
        return value
      elsif args.empty?
        return self[name]
      end
    end

    super
  end

  # Given a valid attribute symbol, returns true.
  def valid_attribute?(attr_name)
    attribute_names.include?(attr_name)
  end
  private :valid_attribute?

  ##
  # Assigns values and records where each value came from. Used internally by
  # Dataset when converting an LDIF record to an Entry.
  def assign_attribute(name, values, provenance = nil) #:nodoc:
    attribute = self.class.attribute_name(name)
    values = Kernel::Array(values)
    @myhash[attribute] = values
    @attribute_provenance[attribute] =
      provenance || values.map { [name.to_s, nil] }
    values
  end

  ##
  # Returns provenance for one stored attribute key, not for an equivalently
  # described group of keys.
  def provenance_for_key(attribute) #:nodoc:
    @attribute_provenance[attribute] || []
  end

  # Returns true if the symbol ends with an equal sign.
  def setter?(sym)
    sym.to_s[-1] == ?=
  end
  private :setter?

  def ==(other)
    other.instance_of?(self.class) && @myhash == other.to_h
  end
end # class Entry
