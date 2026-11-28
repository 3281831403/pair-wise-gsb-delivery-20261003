# frozen_string_literal: true

# Converts a region to the form stored in the database, stripping surrounding
# whitespace and downcasing it, so differently written values can still be equal
# once the model's conversion is applied.
class RegionType < ActiveModel::Type::String
  def serialize(value)
    value.nil? ? nil : value.to_s.strip.downcase
  end
end

# zone is an alias of the physical column region, whose values RegionType converts.
class ZoneModel < ActiveRecord::Base
  alias_attribute :zone, :region
  attribute :region, RegionType.new
end
