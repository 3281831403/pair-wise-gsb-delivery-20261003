# frozen_string_literal: true

module Bullet
  # Read-only view of the evidence gathered by a single Bullet.profile block.
  # Nested profiles that are folded into their parent keep their own scope
  # path on every entry, so a report can always point at the originating layer.
  class ProfileReport
    attr_reader :name, :entries, :result

    def initialize(name, entries, result)
      @name = name
      @entries = entries
      @result = result
    end

    def notifications
      entries.map(&:notification)
    end

    def collection
      entries.each_with_object(Set.new) { |entry, set| set << entry.notification }
    end

    def notifications_present?
      !entries.empty?
    end

    # Evidence produced directly by this layer, excluding nested layers.
    def own_entries
      entries.select { |entry| entry.scope_path == [name] }
    end

    # Evidence produced inside the named nested layer (at any depth).
    def entries_for(scope_name)
      entries.select { |entry| entry.scope_path.include?(scope_name) }
    end

    # Group entries by the full scope path, in the order evidence was gathered.
    def grouped_by_scope
      entries.group_by(&:scope_path)
    end

    # Scope paths that actually produced evidence, in first-seen order.
    def scope_paths
      entries.map(&:scope_path).uniq
    end
  end
end
