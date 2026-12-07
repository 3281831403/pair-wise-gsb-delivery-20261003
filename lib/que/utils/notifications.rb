# frozen_string_literal: true

# Helpers to scope the `que.skip_notify` setting to a block of work, without
# disturbing whatever notification state the surrounding code established.
#
# The setting is read before the block and restored afterwards, so nesting a
# muted section inside a transaction that already muted notifications leaves
# notifications muted when the section ends. When a block runs inside a
# transaction and fails, a savepoint is used to contain the failure so that the
# surrounding transaction (and its connection) stays usable.

module Que
  module Utils
    module Notifications
      SKIP_NOTIFY_SETTING = 'que.skip_notify'.freeze

      # Run a block with the notify triggers muted, regardless of what the
      # surrounding notification state was.
      def without_notifications(&block)
        with_notifications(enabled: false, &block)
      end

      # Run a block with the notify triggers enabled, regardless of what the
      # surrounding notification state was.
      def with_notifications_enabled(&block)
        with_notifications(enabled: true, &block)
      end

      # Run a block with the notify triggers forced to a specific state,
      # restoring the previous state on exit.
      def with_notifications(enabled:)
        previously_enabled = notifications_enabled?

        pool.checkout do |connection|
          Thread.current[:que_notification_scopes] ||= []
          Thread.current[:que_notification_scopes].push(
            previously_enabled: previously_enabled,
            enabled: enabled,
          )

          if connection.in_transaction?
            within_savepoint(connection) do
              begin
                apply_notification_setting(connection, enabled)
                yield
              ensure
                apply_notification_setting(connection, previously_enabled)
              end
            end
          else
            begin
              apply_notification_setting(connection, enabled)
              yield
            ensure
              apply_notification_setting(connection, previously_enabled)
            end
          end
        ensure
          Thread.current[:que_notification_scopes]&.pop
        end
      end

      # Whether the notify triggers would currently fire. When no scope is
      # active this reflects the live session setting, so callers outside a
      # transaction can tell what actually takes effect.
      def notifications_enabled?
        scopes = Thread.current[:que_notification_scopes]
        return read_notification_setting if scopes.nil? || scopes.empty?
        scopes.last[:enabled]
      end

      private

      def read_notification_setting
        pool.checkout do |connection|
          row =
            connection.execute(
              "SELECT current_setting($1, true) AS skip_notify",
              [SKIP_NOTIFY_SETTING],
            ).first

          row.nil? || row[:skip_notify] != 'true'
        end
      end

      def apply_notification_setting(connection, enabled)
        connection.execute(
          # Use a session-level setting rather than a transaction-local one:
          # when a block fails inside an existing transaction we roll back to
          # a savepoint, which would not undo a transaction-local setting, so
          # we restore the previous value explicitly. Session settings are
          # still discarded if the whole transaction is rolled back.
          "SELECT set_config($1, $2, false)",
          [SKIP_NOTIFY_SETTING, enabled ? 'false' : 'true'],
        )
      end

      # Contain a failure inside an existing transaction so the outer work can
      # continue on the same connection.
      def within_savepoint(connection)
        savepoint = "que_notifications_#{Thread.current.object_id.abs}_#{Thread.current[:que_notification_scopes].length}"
        connection.execute("SAVEPOINT #{savepoint}")
        failed = false
        begin
          yield
        rescue
          failed = true
          connection.execute("ROLLBACK TO SAVEPOINT #{savepoint}")
          raise
        ensure
          connection.execute("RELEASE SAVEPOINT #{savepoint}") unless failed
        end
      end
    end
  end
end
