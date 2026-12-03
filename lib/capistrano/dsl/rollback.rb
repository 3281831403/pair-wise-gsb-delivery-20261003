require "capistrano/rollback_plan"
require "thread"

module Capistrano
  module DSL
    # Rollback helpers shared by the rollback tasks. Collection of each host's
    # releases happens through the standard SSHKit backends, while the decision
    # about which release to use is delegated to {RollbackPlan} so that every
    # host converges on one release before any host starts switching.
    module Rollback
      # Reads the releases actually present on each target host together with
      # the release its `current` symlink points at. Returns a hash keyed by
      # host name; it does not mutate any shared configuration.
      def collect_release_manifests
        manifests = {}
        mutex = Mutex.new
        on release_roles(:all) do |host|
          releases = capture(:ls, "-xt", releases_path).split
          current = current_release_timestamp
          mutex.synchronize do
            manifests[host.to_s] = { releases: releases, current: current }
          end
        end
        manifests
      end

      # Resolves one rollback target valid on every host and only then writes
      # the shared `release_path` / `rollback_timestamp` settings. Raises
      # {RollbackPlan::NoPlanError} without touching the shared settings when
      # no common release exists or an explicit release is missing somewhere.
      def resolve_rollback_plan(manifests, requested_release=ENV["ROLLBACK_RELEASE"])
        plan = RollbackPlan.new(manifests).resolve(requested_release)

        set_release_path(plan.target)
        set(:rollback_timestamp, plan.target)
        plan
      end

      # Turns a failed plan resolution into translated, per-host messages.
      def rollback_plan_error_messages(error)
        case error.reason
        when :release_unavailable
          release = error.details[:release]
          [t(:cannot_found_rollback_release, release: release)] +
            missing_release_messages(error.details[:missing_on])
        when :no_common_release
          [t(:no_common_rollback_release)] +
            missing_release_messages(error.details)
        else
          [t(:cannot_rollback)]
        end
      end

      private

      def current_release_timestamp
        return unless test("[ -d #{current_path} ]")

        target = capture(:readlink, current_path).to_s
        File.basename(target)
      end

      def missing_release_messages(missing_on)
        missing_on.map do |host, releases|
          t(:rollback_missing_releases, host: host, releases: releases.join(", "))
        end
      end
    end
  end
end
