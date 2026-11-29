# frozen_string_literal: true

class Tenant < ActiveRecord::Base
  validates :tenant, presence: true
  validates :name, presence: true
end
