require "active_support/log_subscriber"

module Dotenv
  # Logs instrumented events
  #
  # Usage:
  #   require "active_support/notifications"
  #   require "dotenv/log_subscriber"
  #   Dotenv.instrumenter = ActiveSupport::Notifications
  #
  class LogSubscriber < ActiveSupport::LogSubscriber
    attach_to :dotenv

    def logger
      Dotenv::Rails.logger
    end

    def load(event)
      env = event.payload[:env]

      info "Loaded #{color_filename(env.filename)}"
    end

    def update(event)
      diff = event.payload[:diff]
      changed = diff.env.keys.map { |key| color_var(key) }
      debug "Set #{changed.join(", ")}" if diff.any?
    end

    def save(event)
      info "Saved a snapshot of #{color_env_constant}"
    end

    def restore(event)
      diff = event.payload[:diff]

      removed = diff.removed.keys.map { |key| color(key, :RED) }
      restored = (diff.changed.keys + diff.added.keys).map { |key| color_var(key) }

      if removed.any? || restored.any?
        info "Restored snapshot of #{color_env_constant}"
        debug "Unset #{removed.join(", ")}" if removed.any?
        debug "Restored #{restored.join(", ")}" if restored.any?
      end
    end

    def revert(event)
      result = event.payload[:result]
      return unless result

      touched = result.touched_keys.map { |key| color_var(key) }
      info "Keyed ENV revert checked #{touched.join(", ")}" if touched.any?

      restored = result.reverted_entries.select(&:restoration?).map { |entry| color_var(entry.key) }
      removed = result.removed.map { |key| color(key, :RED) }
      conflicts = result.conflict_keys.map { |key| color(key, :YELLOW) }

      debug "Restored #{restored.join(", ")}" if restored.any?
      debug "Unset #{removed.join(", ")}" if removed.any?
      info "Conflicting ENV keys left unchanged: #{conflicts.join(", ")}" if conflicts.any?
    end

    private

    def color_filename(filename)
      color(Pathname.new(filename).relative_path_from(Dotenv::Rails.root.to_s).to_s, :YELLOW)
    end

    def color_var(name)
      color(name, :CYAN)
    end

    def color_env_constant
      color("ENV", :GREEN)
    end
  end
end
