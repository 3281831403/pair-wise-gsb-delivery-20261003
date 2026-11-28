# frozen_string_literal: true

class CatalogEntry < ActiveRecord::Base
  belongs_to :catalog, inverse_of: :catalog_entries
  validates :label, presence: true
end
