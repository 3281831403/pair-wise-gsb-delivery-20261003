module Capistrano
  # Builds a single rollback target that is valid on every target host.
  #
  # Each host keeps a different set of releases, so picking the previous
  # directory independently on every host and writing it to the shared
  # configuration is unsafe. Instead the per-host manifests are collected
  # first and resolved together here, using only the local data supplied by
  # the caller. No remote command is ever executed by this class.
  class RollbackPlan
    # Raised when no single release can be rolled back to on every host.
    # `reason` is a machine readable symbol, `details` carries structured
    # information (per-host missing releases, ...) for building messages.
    class NoPlanError < RuntimeError
      attr_reader :reason, :details

      def initialize(reason, details={})
        @reason = reason
        @details = details
        super(reason.to_s)
      end
    end

    # A resolved plan. `target` is the release timestamp every host will use.
    # `already_current` lists hosts whose current symlink already points at
    # the target and therefore does not need to switch.
    class Result
      attr_reader :target, :already_current

      def initialize(target:, already_current: [])
        @target = target
        @already_current = already_current
      end

      def hosts_already_current
        already_current
      end
    end

    # `manifests` is a hash keyed by host. Each value is a hash with:
    #   releases: array of release timestamps present on the host
    #   current:  timestamp the `current` symlink points at, or nil
    def initialize(manifests)
      @manifests = manifests.each_with_object({}) do |(host, manifest), normalized|
        normalized[host.to_s] = {
          releases: Array(manifest[:releases]).map(&:to_s),
          current: manifest[:current].nil? ? nil : manifest[:current].to_s
        }
      end
    end

    # Resolve an explicit, user requested release. The release must exist on
    # every host before any host starts switching.
    def resolve(release=nil)
      raise NoPlanError.new(:no_hosts) if manifests.empty?

      if release.nil?
        resolve_common
      else
        resolve_explicit(release.to_s)
      end
    end

    private

    attr_reader :manifests

    def resolve_common
      available = available_releases
      blocked = available.select { |_, releases| releases.empty? }
      unless blocked.empty?
        raise NoPlanError.new(:no_candidate, blocked)
      end

      common = common_release(available)
      if common.nil?
        raise NoPlanError.new(:no_common_release, missing_details(available))
      end

      build_result(common)
    end

    def resolve_explicit(release)
      missing_on = hosts_without_release(release)
      unless missing_on.empty?
        raise NoPlanError.new(:release_unavailable, release: release, missing_on: missing_on)
      end

      build_result(release)
    end

    # Releases a host may end up on after the rollback.
    #
    # A host that still runs an older release does not need to switch: its
    # current release is an acceptable plan target and is reported separately
    # through {Result#hosts_already_current} instead of being filtered out.
    # Everything newer than the current release is excluded, since rollback
    # must never roll forward. The current release comes from the symlink,
    # never from the position of a directory in the listing.
    def available_releases
      manifests.each_with_object({}) do |(host, manifest), candidates|
        releases = manifest[:releases].sort
        current = manifest[:current]
        usable = if current.nil?
                   releases[0...-1]
                 elsif current == releases.max
                   # The host runs the newest release it holds, so it must
                   # move to an older one: exclude the current release itself.
                   releases.take_while { |release| release < current }
                 else
                   # The host is already behind. Its current release is a
                   # valid plan target and gets reported as already-current.
                   releases.take_while { |release| release <= current }
                 end
        candidates[host] = usable
      end
    end

    # The newest release available as a rollback candidate on every host.
    # Sorting the releases keeps the answer independent of host iteration
    # order and of the order directories happen to be listed in.
    def common_release(available)
      available.values.reduce(:&).max
    end

    def hosts_without_release(release)
      manifests.each_with_object({}) do |(host, manifest), missing|
        missing[host] = [release] unless manifest[:releases].include?(release)
      end
    end

    def build_result(target)
      already_current = manifests.select { |_, manifest| manifest[:current] == target }.keys
      Result.new(target: target, already_current: already_current)
    end

    def missing_details(available)
      inventory = available.values.flatten.uniq.sort
      available.each_with_object({}) do |(host, host_available), details|
        missing = inventory - host_available
        details[host] = missing unless missing.empty?
      end
    end
  end
end
