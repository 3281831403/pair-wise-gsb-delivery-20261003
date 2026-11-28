# frozen_string_literal: true

# A catalog whose entries are validated together with it, so a model validation can
# reject one of its entries while the catalog itself is fine.
class Catalog < ActiveRecord::Base
  has_many :catalog_entries, inverse_of: :catalog
  validates :name, presence: true
end
