module Dotenv
  class Diff
    class ConflictError < StandardError
      attr_reader :result

      def initialize(result)
        @result = result
        super("Dotenv diff revert has conflict(s) for: #{result.conflict_keys.join(", ")}")
      end
    end

    class Conflict
      attr_reader :key, :change_type, :reason
      attr_reader :old_present, :applied_present, :current_present
      attr_reader :old_value, :applied_value, :current_value

      def initialize(key:, change_type:, reason:, old_present:, applied_present:, current_present:,
                     old_value:, applied_value:, current_value:)
        @key = key
        @change_type = change_type
        @reason = reason
        @old_present = old_present
        @applied_present = applied_present
        @current_present = current_present
        @old_value = old_value
        @applied_value = applied_value
        @current_value = current_value
      end

      def to_h
        {
          key: key,
          change_type: change_type,
          reason: reason,
          old_present: old_present,
          applied_present: applied_present,
          current_present: current_present,
          old_value: old_value,
          applied_value: applied_value,
          current_value: current_value
        }
      end
      alias to_hash to_h

      def message
        case reason
        when :missing
          "ENV[#{key.inspect}] is missing, but this diff left it as #{applied_value.inspect}"
        when :recreated
          "ENV[#{key.inspect}] was recreated after this diff removed it"
        when :modified
          "ENV[#{key.inspect}] changed from #{applied_value.inspect} to #{current_value.inspect}"
        else
          "ENV[#{key.inspect}] no longer matches the state after this diff"
        end
      end

      def inspect
        "#<#{self.class} key=#{key.inspect} reason=#{reason.inspect}>"
      end

      alias old old_value
      alias previous_value old_value
      alias new_value applied_value
      alias expected_value applied_value
      alias after_value applied_value
      alias actual_value current_value
    end

    class Entry
      attr_reader :key, :change_type, :status, :reason
      attr_reader :old_value, :applied_value, :current_value
      attr_reader :old_present, :applied_present, :current_present

      def initialize(key:, change_type:, status:, reason:, old_present:, applied_present:, current_present:,
                     old_value:, applied_value:, current_value:)
        @key = key
        @change_type = change_type
        @status = status
        @reason = reason
        @old_present = old_present
        @applied_present = applied_present
        @current_present = current_present
        @old_value = old_value
        @applied_value = applied_value
        @current_value = current_value
      end

      def conflict?
        status == :conflict
      end

      def revertible?
        status == :revertible
      end

      def reverted?
        status == :reverted
      end

      def deletion?
        !old_present
      end

      def restoration?
        old_present
      end

      def restored_value
        old_present ? old_value : nil
      end

      def mark_reverted!
        @status = :reverted
      end

      def conflict
        @conflict ||= Conflict.new(
          key: key,
          change_type: change_type,
          reason: reason,
          old_present: old_present,
          applied_present: applied_present,
          current_present: current_present,
          old_value: old_value,
          applied_value: applied_value,
          current_value: current_value
        )
      end

      def to_h
        {
          key: key,
          change_type: change_type,
          status: status,
          reason: reason,
          old_present: old_present,
          applied_present: applied_present,
          current_present: current_present,
          old_value: old_value,
          applied_value: applied_value,
          current_value: current_value
        }
      end
      alias to_hash to_h
    end

    class RevertResult
      attr_reader :diff, :entries, :policy, :dry_run, :applied, :rejected

      def initialize(diff:, entries:, policy:, dry_run:, applied:, rejected: false)
        @diff = diff
        @entries = entries
        @policy = policy
        @dry_run = dry_run
        @applied = applied
        @rejected = rejected
      end

      alias changes entries
      alias operations entries

      def conflicts
        entries.select(&:conflict?).map(&:conflict)
      end
      alias conflict_records conflicts

      def conflict_keys
        conflicts.map(&:key)
      end

      def touched_keys
        entries.map(&:key)
      end
      alias affected_keys touched_keys
      alias keys touched_keys
      alias changed_keys touched_keys

      def reverted_entries
        entries.select(&:reverted?)
      end

      def revertible_entries
        entries.select(&:revertible?)
      end

      def reverted_values
        reverted_entries.each_with_object({}) do |entry, hash|
          hash[entry.key] = entry.restored_value
        end
      end
      alias restored reverted_values
      alias reverted reverted_values

      def restored_keys
        reverted_values.keys
      end
      alias reverted_keys restored_keys
      alias successful_keys restored_keys
      alias applied_keys restored_keys

      def deleted_keys
        reverted_entries.select(&:deletion?).map(&:key)
      end
      alias removed deleted_keys
      alias removed_keys deleted_keys

      def revertible_keys
        revertible_entries.map(&:key)
      end

      def planned_values
        revertible_entries.select(&:restoration?).each_with_object({}) do |entry, hash|
          hash[entry.key] = entry.old_value
        end
      end

      def planned_deletions
        revertible_entries.select(&:deletion?).map(&:key)
      end

      def any_conflicts?
        conflicts.any?
      end

      def clean?
        !any_conflicts?
      end
      alias no_conflicts? clean?

      def applied?
        applied
      end

      def rejected?
        rejected
      end

      def dry_run?
        dry_run
      end

      def complete?
        applied && clean?
      end

      def partial?
        applied && restored_keys.any? && any_conflicts?
      end

      # A returned result means the requested strategy completed. A partial result
      # may still contain conflicts; inspect `conflicts` for unresolved keys.
      def success?
        applied
      end
      alias successful? success?

      def status
        return :rejected if rejected
        return :planned if dry_run || !applied

        :applied
      end

      def [](name)
        key = name.is_a?(Symbol) ? name : name.to_sym
        return public_send(key) if respond_to?(key)

        to_h.fetch(key)
      rescue KeyError
        to_h.fetch(name.to_s)
      end

      def to_h
        {
          status: status,
          changes: entries.map(&:to_h),
          touched_keys: touched_keys,
          affected_keys: touched_keys,
          restored: reverted_values,
          reverted: reverted_values,
          restored_keys: restored_keys,
          removed: deleted_keys,
          deleted_keys: deleted_keys,
          conflicts: conflicts.map(&:to_h),
          conflict_keys: conflict_keys,
          revertible_keys: revertible_keys,
          planned_restored: planned_values,
          planned_removed: planned_deletions,
          policy: policy,
          dry_run: dry_run,
          applied: applied,
          rejected: rejected
        }
      end
      alias to_hash to_h

      def inspect
        "#<#{self.class} status=#{status.inspect} touched=#{touched_keys.size} " \
          "restored=#{restored_keys.size} removed=#{deleted_keys.size} " \
          "conflicts=#{conflict_keys.size}>"
      end
    end

    # Build a checked, key-by-key revert plan without changing `ENV`.
    def plan(env = ENV)
      entries = touched_revert_keys.map { |key| build_revert_entry(env, key) }
      RevertResult.new(diff: self, entries: entries, policy: :plan, dry_run: true, applied: false)
    end
    alias revert_plan plan
    alias preview plan

    # Revert only keys whose current state still matches the state produced by this diff.
    #
    # The default `:partial` policy applies every verified key and leaves conflicting keys
    # in `RevertResult#conflicts`. Use `on_conflict: :reject` or `atomic: true` to inspect
    # the complete plan first and make no changes when any conflict exists. Use
    # `on_conflict: :raise` or `#revert!` to raise {ConflictError}.
    def revert(env = ENV, policy: nil, strategy: nil, on_conflict: nil, conflict_policy: nil,
               dry_run: false, strict: false, atomic: false, raise_on_conflict: false)
      policy_name = normalize_revert_policy(policy, strategy, on_conflict, conflict_policy,
                                             strict, atomic, raise_on_conflict)
      entries = touched_revert_keys.map { |key| build_revert_entry(env, key) }

      if dry_run
        return RevertResult.new(diff: self, entries: entries, policy: policy_name,
                                dry_run: true, applied: false)
      end

      if policy_name == :atomic && entries.any?(&:conflict?)
        return RevertResult.new(diff: self, entries: entries, policy: policy_name,
                                dry_run: false, applied: false, rejected: true)
      end

      if policy_name == :atomic_raise && entries.any?(&:conflict?)
        rejected = RevertResult.new(diff: self, entries: entries, policy: policy_name,
                                     dry_run: false, applied: false, rejected: true)
        raise ConflictError, rejected
      end

      apply_revert_entries(entries, env)
      RevertResult.new(diff: self, entries: entries, policy: policy_name,
                        dry_run: false, applied: true)
    end

    # Revert with the strict conflict policy. When a conflict exists, no key is changed
    # and {ConflictError} is raised with the inspectable result.
    def revert!(env = ENV, **options)
      options[:on_conflict] ||= :raise
      revert(env, **options)
    end
    alias undo revert
    alias rollback revert
    alias undo! revert!
    alias rollback! revert!
    alias restore revert
    alias restore! revert!

    private

    def touched_revert_keys
      (b.keys + a.keys).uniq.select { |key| revert_change_type(key) != :unchanged }
    end

    def revert_change_type(key)
      in_a = a.key?(key)
      in_b = b.key?(key)

      return :unchanged if in_a && in_b && a[key] == b[key]
      return :changed if in_a && in_b
      return :added if in_b

      :removed
    end

    def build_revert_entry(env, key)
      change_type = revert_change_type(key)
      old_present = a.key?(key)
      applied_present = b.key?(key)
      current_present = environment_key?(env, key)

      old_value = a[key]
      applied_value = b[key]
      current_value = environment_value(env, key)

      matches = current_present == applied_present && current_value == applied_value
      if matches
        status = :revertible
        reason = nil
      else
        status = :conflict
        reason = conflict_reason(applied_present, current_present, applied_value, current_value)
      end

      Entry.new(
        key: key,
        change_type: change_type,
        status: status,
        reason: reason,
        old_present: old_present,
        applied_present: applied_present,
        current_present: current_present,
        old_value: old_value,
        applied_value: applied_value,
        current_value: current_value
      )
    end

    def conflict_reason(applied_present, current_present, applied_value, current_value)
      return :missing if applied_present && !current_present
      return :recreated if !applied_present && current_present
      return :modified if applied_present && current_present && applied_value != current_value

      :presence_or_value_changed
    end

    def apply_revert_entries(entries, env)
      entries.each do |entry|
        next unless entry.revertible?

        if entry.restoration?
          env[entry.key] = entry.old_value
        else
          env.delete(entry.key)
        end
        entry.mark_reverted!
      end
    end

    def normalize_revert_policy(policy, strategy, on_conflict, conflict_policy, strict, atomic,
                                raise_on_conflict)
      requested = [policy, strategy, on_conflict, conflict_policy].find { |value| !value.nil? }
      requested ||= :atomic_raise if raise_on_conflict
      requested ||= :atomic if strict || atomic
      requested ||= :partial

      case requested
      when :partial, :continue, :apply, :default, :skip
        :partial
      when :atomic, :reject, :abort, :all_or_nothing, :"all-or-nothing", :none, :strict
        :atomic
      when :atomic_raise, :raise, :error, :fail
        :atomic_raise
      else
        raise ArgumentError, "Invalid revert conflict policy: #{requested.inspect}"
      end
    end

    def environment_key?(env, key)
      return env.key?(key) if env.respond_to?(:key?)

      env.to_h.key?(key)
    end

    def environment_value(env, key)
      return env[key] if env.respond_to?(:[])

      env.to_h[key]
    end
  end
end
