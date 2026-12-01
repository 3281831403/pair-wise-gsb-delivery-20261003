# frozen_string_literal: true

require "digest"
require "json"
require "securerandom"
require "time"

class Shrine
  module Storage
    module PrefixCleanup
      REGISTRY_FILENAME = ".shrine-prefix-cleanup.json"

      def self.normalize_prefix(prefix)
        normalized = prefix.to_s.dup
        normalized.tr!("\\", "/")
        normalized.sub!(%r{\A/+}, "")
        normalized.sub!(%r{/+\z}, "")
        normalized
      end

      def self.under_prefix?(id, normalized_prefix)
        return true if normalized_prefix.empty?

        id == normalized_prefix || id.start_with?("#{normalized_prefix}/")
      end

      class Entry
        attr_reader :id, :generation, :size, :digest

        def initialize(id:, generation:, size:, digest:)
          @id = id
          @generation = generation
          @size = size
          @digest = digest
        end

        def to_h
          {
            "id" => id,
            "generation" => generation,
            "size" => size,
            "digest" => digest
          }
        end
      end

      class Plan
        attr_reader :token, :prefix, :created_at, :entries

        def initialize(prefix:, entries:, token: nil, created_at: nil)
          @prefix = PrefixCleanup.normalize_prefix(prefix)
          @entries = entries.sort_by(&:id).each { |entry| entry.freeze }.freeze
          @token = token || SecureRandom.hex(12)
          @created_at = created_at || Time.now.utc
          freeze
        end

        def self.from_h(data)
          data = JSON.parse(data) if data.is_a?(String)

          entries = data.fetch("entries").map do |entry_data|
            Entry.new(
              id: entry_data["id"],
              generation: entry_data["generation"],
              size: entry_data["size"],
              digest: entry_data["digest"]
            )
          end
          created_at = data["created_at"] ? Time.iso8601(data["created_at"]) : nil

          new(
            prefix: data.fetch("prefix"),
            entries: entries,
            token: data["token"],
            created_at: created_at
          )
        end

        def ids
          entries.map(&:id)
        end

        def count
          entries.size
        end

        def entry_for(id)
          entries.find { |entry| entry.id == id }
        end

        def to_h
          {
            "token" => token,
            "prefix" => prefix,
            "created_at" => @created_at.utc.iso8601(6),
            "count" => count,
            "entries" => entries.map(&:to_h)
          }
        end

        def to_json(*args)
          JSON.generate(to_h, *args)
        end

        def inspect
          "#<#{self.class.name} token=#{token} prefix=#{prefix.inspect} count=#{count} ids=#{ids.inspect}>"
        end
      end

      class Outcome
        attr_reader :id, :status, :reason, :planned_generation, :current_generation

        def initialize(id:, status:, reason: nil, planned_generation: nil, current_generation: nil)
          @id = id
          @status = status
          @reason = reason
          @planned_generation = planned_generation
          @current_generation = current_generation
        end

        def deleted?
          status == :deleted
        end

        def already_deleted?
          status == :already_deleted
        end

        def skipped?
          status == :skipped
        end

        def pending?
          status == :pending
        end

        def processed?
          deleted? || already_deleted?
        end

        def to_h
          {
            "id" => id,
            "status" => status.to_s,
            "reason" => reason&.to_s,
            "planned_generation" => planned_generation,
            "current_generation" => current_generation
          }
        end
      end

      class Result
        attr_reader :plan, :outcomes, :interrupted

        def initialize(plan, outcomes, interrupted: false)
          @plan = plan
          @outcomes = outcomes.freeze
          @interrupted = interrupted
        end

        def interrupted?
          interrupted
        end

        def deleted_outcomes
          outcomes.select(&:deleted?)
        end

        def already_deleted_outcomes
          outcomes.select(&:already_deleted?)
        end

        def skipped_outcomes
          outcomes.select(&:skipped?)
        end

        def pending_outcomes
          outcomes.select(&:pending?)
        end

        def deleted_ids
          deleted_outcomes.map(&:id)
        end

        def already_deleted_ids
          already_deleted_outcomes.map(&:id)
        end

        def skipped_ids
          skipped_outcomes.map(&:id)
        end

        def pending_ids
          pending_outcomes.map(&:id)
        end

        def processed_ids
          outcomes.select(&:processed?).map(&:id)
        end

        def counts
          {
            total: outcomes.size,
            deleted: deleted_outcomes.size,
            already_deleted: already_deleted_outcomes.size,
            skipped: skipped_outcomes.size,
            pending: pending_outcomes.size
          }
        end

        def complete?
          pending_outcomes.empty?
        end

        def to_h
          {
            "plan_token" => plan.token,
            "prefix" => plan.prefix,
            "complete" => complete?,
            "interrupted" => interrupted,
            "counts" => counts.transform_keys(&:to_s),
            "outcomes" => outcomes.map(&:to_h)
          }
        end

        def to_json(*args)
          JSON.generate(to_h, *args)
        end

        def inspect
          "#<#{self.class.name} plan=#{plan.token} counts=#{counts.inspect} skipped=#{skipped_ids.inspect} pending=#{pending_ids.inspect}>"
        end
      end

      def plan_prefix(prefix)
        normalized_prefix = PrefixCleanup.normalize_prefix(prefix)

        entries = list_prefix_ids(normalized_prefix).map do |id|
          generation = prefix_cleanup_generation(id) || prefix_cleanup_remember_generation(id)
          size, digest = prefix_cleanup_fingerprint(id)
          Entry.new(id: id, generation: generation, size: size, digest: digest)
        end

        Plan.new(prefix: normalized_prefix, entries: entries)
      end

      alias preview_prefix plan_prefix
      alias preview_delete_prefixed plan_prefix
      alias prefix_cleanup_plan plan_prefix
      alias cleanup_plan plan_prefix

      def execute_plan(plan, limit: nil, &block)
        unless plan.is_a?(Plan)
          raise ArgumentError, "expected Shrine::Storage::PrefixCleanup::Plan, got #{plan.class}"
        end
        unless limit.nil? || (limit.is_a?(Integer) && limit >= 0)
          raise ArgumentError, "limit must be a non-negative integer or nil"
        end

        outcomes = []
        deleted_count = 0

        plan.entries.each do |entry|
          if limit && deleted_count >= limit
            outcome = Outcome.new(
              id: entry.id,
              status: :pending,
              reason: :limit_reached,
              planned_generation: entry.generation
            )
            outcomes << outcome
            next
          end

          outcome = settle_plan_entry(entry)
          deleted_count += 1 if outcome.deleted?
          outcomes << outcome
          block&.call(outcome, entry)
        end

        interrupted = outcomes.any?(&:pending?)
        Result.new(plan, outcomes, interrupted: interrupted)
      end

      alias execute_prefix_plan execute_plan
      alias execute_cleanup_plan execute_plan

      def list_prefix_ids(prefix)
        normalized_prefix = PrefixCleanup.normalize_prefix(prefix)
        prefix_cleanup_all_ids
          .select { |id| PrefixCleanup.under_prefix?(id, normalized_prefix) }
          .sort
      end

      def generation_of(id)
        prefix_cleanup_generation(id)
      end

      private

      def settle_plan_entry(entry)
        current_generation = prefix_cleanup_generation(entry.id)

        unless exists?(entry.id)
          return Outcome.new(
            id: entry.id,
            status: :already_deleted,
            reason: :missing,
            planned_generation: entry.generation,
            current_generation: current_generation
          )
        end

        if current_generation.nil? || current_generation != entry.generation
          return Outcome.new(
            id: entry.id,
            status: :skipped,
            reason: :generation_changed,
            planned_generation: entry.generation,
            current_generation: current_generation
          )
        end

        delete(entry.id)

        Outcome.new(
          id: entry.id,
          status: :deleted,
          reason: :generation_matched,
          planned_generation: entry.generation,
          current_generation: entry.generation
        )
      end

      def prefix_cleanup_fingerprint(id)
        digest = Digest::SHA256.new
        size = 0
        io = open(id)

        begin
          while (chunk = io.read(65_536))
            digest.update(chunk.b)
            size += chunk.bytesize
          end
        ensure
          io.close if io.respond_to?(:close) && (!io.respond_to?(:closed?) || !io.closed?)
        end

        [size, digest.hexdigest]
      rescue Shrine::FileNotFound
        [nil, nil]
      end
    end
  end
end
