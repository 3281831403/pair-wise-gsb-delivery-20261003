# frozen_string_literal: true

module Yabeda
  # Class to merge tags
  class Tags
    def self.build(tags, group_name = nil)
      merged_tags = Yabeda.default_tags.dup.tap do |result|
        result.merge!(Yabeda.groups[group_name].default_tags) if group_name
        result.merge!(Yabeda.temporary_tags)
        result.merge!(tags)
      end

      copy(merged_tags)
    end

    # Return an independent copy of a set of tags so their values can't be
    # mutated by a caller or by another consumer.
    def self.copy(tags)
      tags.each_with_object({}) do |(name, value), result|
        result[name] = value.is_a?(String) ? value.dup : value
      end
    end
  end
end
