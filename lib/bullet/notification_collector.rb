# frozen_string_literal: true

require 'set'

module Bullet
  ProfileEntry = Struct.new(:notification, :scope_path, keyword_init: true) do
    delegate :title, :body, :short_notice, :notification_data, to: :notification
  end

  class NotificationCollector
    attr_reader :collection

    def initialize(scope_path = [])
      @scope_path = scope_path
      reset
    end

    def reset
      @collection = Set.new
      @entries = []
    end

    def add(value, scope_path = @scope_path)
      @entries << ProfileEntry.new(notification: value, scope_path: scope_path.dup)
      @collection << value
    end

    def entries
      @entries.dup
    end

    # Fold the evidence gathered in a nested profile into this collector.
    # Every entry keeps the nested scope path so the report can still tell
    # which layer produced it. Notifications are de-duplicated, entries are not.
    def absorb(other)
      other.entries.each do |entry|
        @entries << entry
        @collection << entry.notification
      end
    end

    def notifications_present?
      !@collection.empty?
    end
  end
end
