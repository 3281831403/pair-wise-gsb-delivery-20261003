# frozen_string_literal: true

class ExternalRecord < ActiveRecord::Base
  validates :name, presence: true
end
