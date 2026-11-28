# frozen_string_literal: true

class SynchronizationTarget < ActiveRecord::Base
  # Used to verify that synchronize keeps a caller-provided scope and ignores
  # the model's default scope only when called directly on the class.
  default_scope { where(in_scope: true) }
end
