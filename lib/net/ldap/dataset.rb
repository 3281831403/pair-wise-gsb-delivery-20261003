# -*- ruby encoding: utf-8 -*-
##
# An LDAP Dataset. Used primarily as an intermediate format for converting
# to and from LDIF strings and Net::LDAP::Entry objects.
class Net::LDAP::Dataset < Hash
  ##
  # Dataset object version, comments.
  attr_accessor :version
  attr_reader   :comments
  ##
  # Original attribute spelling and source line for every value, keyed by
  # DN and stored attribute name.
  attr_accessor :attribute_provenance

  def initialize(*args, &block) # :nodoc:
    super
    @version  = nil
    @comments = []
    @attribute_provenance = {}
  end

  ##
  # Outputs an LDAP Dataset as an array of strings representing LDIF
  # entries.
  def to_ldif(options = nil, **keyword_options)
    name_mode = self.class.ldif_name_mode(options, keyword_options)
    ary = []

    if version
      ary << "version: #{version}"
      ary << ""
    end

    ary += @comments unless @comments.empty?
    keys.sort.each do |dn|
      ary << "dn: #{dn}"

      case name_mode
      when :canonical
        attributes = canonical_attributes(dn)
        attributes.each do |attr, values|
          values.each do |value|
            ary << ldif_line(attr, value)
          end
        end
      when :source
        attributes = self[dn].keys.map(&:to_s).sort
        attributes.each do |attr|
          self[dn][attr.to_sym].each_with_index do |value, index|
            records = (@attribute_provenance[dn] || {})[attr.to_sym] || []
            source_name = records[index] && records[index][0]
            ary << ldif_line(source_name || attr, value)
          end
        end
      else
        attributes = self[dn].keys.map(&:to_s).sort
        attributes.each do |attr|
          self[dn][attr.to_sym].each do |value|
            ary << ldif_line(attr, value, true)
          end
        end
      end

      ary << ""
    end
    block_given? and ary.each { |line| yield line}

    ary
  end

  ##
  # Outputs an LDAP Dataset as an LDIF string.
  def to_ldif_string(options = nil, **keyword_options)
    to_ldif(options, **keyword_options).join("\n")
  end

  ##
  # Outputs the dataset with canonical attribute descriptions.
  def to_ldif_canonical
    to_ldif(:canonical)
  end

  ##
  # Outputs the dataset using the source spelling of each value.
  def to_ldif_with_source_names
    to_ldif(:source)
  end

  ##
  # Convert the parsed LDIF objects to Net::LDAP::Entry objects.
  def to_entries
    ary = []
    keys.each do |dn|
      entry = Net::LDAP::Entry.new(dn)
      self[dn].each do |attr, value|
        records = (@attribute_provenance[dn] || {})[attr]
        entry.assign_attribute(attr, value, records)
      end
      ary << entry
    end
    ary
  end

  ##
  # This is an internal convenience method to determine if a value requires
  # base64-encoding before conversion to LDIF output. The standard approach
  # in most LDAP tools is to check whether the value is a password, or if
  # the first or last bytes are non-printable. Microsoft Active Directory,
  # on the other hand, sometimes sends values that are binary in the middle.
  #
  # In the worst cases, this could be a nasty performance killer, which is
  # why we handle the simplest cases first. Ideally, we would also test the
  # first/last byte, but it's a bit harder to do this in a way that's
  # compatible with both 1.8.6 and 1.8.7.
  def value_is_binary?(value) # :nodoc:
    value = value.to_s
    return true if value[0] == ?: or value[0] == ?<
    value.each_byte { |byte| return true if (byte < 32) || (byte > 126) }
    false
  end
  private :value_is_binary?

  def canonical_attributes(dn) # :nodoc:
    attributes = {}

    self[dn].each do |attribute, values|
      description = self.class.attribute_description(attribute)
      (attributes[description] ||= []).concat(values)
    end

    attributes.keys.sort.map do |description|
      [description, attributes[description]]
    end
  end
  private :canonical_attributes

  def ldif_line(attribute, value, legacy = false) # :nodoc:
    is_password =
      if legacy
        attribute.to_s == "userpassword"
      else
        attribute.to_s.split(";").first.downcase == "userpassword"
      end

    if is_password or value_is_binary?(value)
      value = [value].pack("m").chomp.gsub(/\n/m, "\n ")
      "#{attribute}:: #{value}"
    else
      "#{attribute}: #{value}"
    end
  end
  private :ldif_line

  class << self
    ##
    # Returns the canonical identity of an LDAP attribute description. The
    # attribute type and every option are case-insensitive, and options are
    # unordered. For example, +cn;LANG-en;phonetic+ and
    # +CN;phonetic;lang-en+ have the same identity:
    # +cn;lang-en;phonetic+.
    def attribute_description(name)
      name = name.to_s
      name = name[0..-2] if name[-1] == ?=
      attribute, *options = name.split(";")
      options = options.reject { |option| option.empty? }.map(&:downcase).sort
      ([attribute.downcase] + options).join(";")
    end

    ##
    # Normalizes the LDIF output naming options. The default mode is +nil+,
    # which preserves the historical output.
    def ldif_name_mode(options = nil, keyword_options = {}) #:nodoc:
      options = {} if options.nil?
      options = { :attribute_names => options } unless options.is_a?(Hash)
      options = options.merge(keyword_options)

      mode = options[:attribute_names] || options[:attribute_name_mode] ||
             options[:name_mode] || options[:names]

      if options[:canonical] || options[:canonicalize] ||
         options[:canonical_names]
        mode = :canonical
      elsif options[:preserve_source] || options[:preserve] ||
            options[:source] || options[:preserve_original] ||
            options[:preserve_source_names] || options[:strict]
        mode = :source
      end

      mode = mode.to_s.downcase.to_sym if mode

      case mode
      when nil, :legacy, :default
        nil
      when :canonical, :canon, :canonicalized, :canonicalized_names,
           :normalized, :normalised, :normalize, :normalise
        :canonical
      when :source, :original, :preserve, :preserved, :as_source,
           :source_names, :source_spelling, :original_names, :strict,
           :strict_source
        :source
      else
        raise ArgumentError, "unknown LDIF attribute name mode: #{mode}"
      end
    end

    class ChompedIO # :nodoc:
      def initialize(io)
        @io = io
      end
      def gets
        s = @io.gets
        s.chomp if s
      end
    end

    ##
    # Creates a Dataset object from an Entry object. Used mostly to assist
    # with the conversion of
    def from_entry(entry)
      dataset = Net::LDAP::Dataset.new
      hash = {}
      provenance = {}
      entry.each_attribute do |attribute, value|
        next if attribute == :dn
        hash[attribute] = value
        records = entry.provenance_for_key(attribute)
        provenance[attribute] = records unless records.empty?
      end
      dataset[entry.dn] = hash
      dataset.attribute_provenance[entry.dn] = provenance
      dataset
    end

    ##
    # Reads an object that returns data line-wise (using #gets) and parses
    # LDIF data into a Dataset object.
    def read_ldif(io, &block)
      ds = Net::LDAP::Dataset.new
      io = ChompedIO.new(io)

      line = nil
      line_number = nil
      physical_line_number = 0
      dn = nil

      while raw_line = io.gets
        physical_line_number += 1

        if line && raw_line =~ /^ /
          line << $'
        else
          dn = read_ldif_line(ds, line, line_number, dn, &block) if line
          line = raw_line
          line_number = physical_line_number
        end
      end

      read_ldif_line(ds, line, line_number, dn, &block) if line

      ds
    end

    def read_ldif_line(ds, line, line_number, dn, &block) #:nodoc:
      if line =~ /^#/
        ds.comments << line
        block.call(:comment, line) if block
      elsif line =~ /^version:[\s]*([0-9]+)$/i
        ds.version = $1
        block.call(:version, line) if block
      elsif line =~ /^dn:([\:]?)[\s]*/i
        # $1 is a colon if the dn-value is base-64 encoded
        # $' is the dn-value
        # Avoid the Base64 class because not all Ruby versions have it.
        dn = ($1 == ":") ? $'.unpack('m').shift : $'
        ds[dn] = Hash.new { |k, v| k[v] = [] }
        ds.attribute_provenance[dn] = {}
        block.call(:dn, dn) if block
      elsif line.empty?
        dn = nil
        block.call(:end, nil) if block
      elsif line =~ /^([^:]+):([\:]?)[\s]*/
        # $1 is the attribute name
        # $2 is a colon iff the attr-value is base-64 encoded
        # $' is the attr-value
        # Avoid the Base64 class because not all Ruby versions have it.
        attribute = $1
        attrvalue = ($2 == ":") ? $'.unpack('m').shift : $'
        key = attribute.downcase.to_sym
        ds[dn][key] << attrvalue
        (ds.attribute_provenance[dn][key] ||= []) <<
          [attribute, line_number]
        block.call(:attr, [key, attrvalue]) if block
      end

      dn
    end
    private :read_ldif_line
  end
end
