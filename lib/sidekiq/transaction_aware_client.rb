# frozen_string_literal: true

require "securerandom"
require "sidekiq/client"
require "sidekiq/transactional_bulk"

module Sidekiq
  class TransactionAwareClient
    def initialize(pool: nil, config: nil)
      @redis_client = Client.new(pool: pool, config: config)
      @transaction_backend = default_transaction_backend
    end

    def batching?
      Thread.current[:sidekiq_batch]
    end

    def push(item)
      # 6160 we can't support both Sidekiq::Batch and transactions.
      return @redis_client.push(item) if batching?

      # pre-allocate the JID so we can return it immediately and
      # save it to the database as part of the transaction.
      item["jid"] ||= SecureRandom.hex(12)
      @transaction_backend.call { @redis_client.push(item) }
      item["jid"]
    end

    ##
    # Transaction-aware bulk push for callers that need the batch to share the
    # fate of the application transaction.
    #
    # The batch is prepared in bounded segments with stable, pre-allocated
    # JIDs that are returned immediately, so callers can persist the job
    # identifiers in the same business record inside the transaction.  Actual
    # publishing is bound to the outer transaction commit:
    #
    # * when a {Sidekiq::TransactionalBulk::Coordinator} frame is active
    #   (typically driven by a local-commit harness or an explicit frame
    #   ledger), the batch is registered with the current frame and delivered
    # when the outer frame commits; a rolled-back outer transaction or inner
    # savepoint discards its batches;
    # * otherwise the prepared batch is handed to the configured after-commit
    #   backend (ActiveRecord `after_all_transactions_commit` or
    #   AfterCommitEverywhere), matching the single-job {#push} behavior.
    #
    # Segment delivery acknowledges each bounded slice independently and
    # retries only an unacknowledged segment, reusing its original JIDs.  The
    # plain {Sidekiq::Client#push_bulk} remains the immediate high-throughput
    # entry and is used unchanged while a Sidekiq::Batch is active (Batch and
    # transactions cannot be combined, see {#push}).
    #
    # The segment cap can be given as the +segment_size:+ keyword or as the
    # +"segment_size"+/+:segment_size+ (or legacy +"batch_size"+) item key;
    # +max_retries:+ / +"max_retries"+ controls retries per unacknowledged
    # segment (default 1).
    #
    # @return [Array<String, nil>] the pre-allocated JIDs in input order,
    #   with +nil+ for jobs removed by client middleware
    def push_bulk(items, segment_size: nil, max_retries: nil, **_options)
      return @redis_client.push_bulk(items) if batching?

      segment_size = resolve_option(items, "segment_size", :segment_size, segment_size)
      max_retries = resolve_option(items, "max_retries", :max_retries, max_retries)
      if segment_size.nil?
        legacy_batch_size = resolve_option(items, "batch_size", :batch_size, nil)
        segment_size = legacy_batch_size
      end

      batch = TransactionalBulk::Batch.prepare(
        items,
        publisher: @redis_client,
        segment_size: segment_size,
        max_retries: max_retries
      )

      coordinator = TransactionalBulk::Coordinator.current
      if coordinator&.active?
        coordinator.register(batch)
      else
        @transaction_backend.call { batch.deliver! }
      end

      batch.jids
    end

    private

    def resolve_option(items, string_key, symbol_key, keyword_value)
      hash_value = items.delete(string_key) || items.delete(symbol_key) if items.is_a?(Hash)
      keyword_value.nil? ? hash_value : keyword_value
    end

    def default_transaction_backend
      if defined?(ActiveRecord) && ActiveRecord.respond_to?(:version) &&
         Gem::Version.new(ActiveRecord.version.to_s) >= Gem::Version.new("7.2")
        ActiveRecord.method(:after_all_transactions_commit)
      elsif defined?(AfterCommitEverywhere)
        AfterCommitEverywhere.method(:after_commit)
      else
        # No transaction integration is loaded (e.g. a dependency-free
        # reproduction with doubles): deliver immediately rather than dropping
        # the batch.  Test doubles normally inject their own capturing backend
        # via the @transaction_backend instance variable.
        ->(&block) { block.call }
      end
    end
  end
end

##
# Use `Sidekiq.transactional_push!` in your sidekiq.rb initializer
module Sidekiq
  def self.transactional_push!
    if ActiveRecord.version < Gem::Version.new("7.2")
      begin
        require "after_commit_everywhere"
      rescue LoadError
        raise %q(You need ActiveRecord >= 7.2 or to add `gem "after_commit_everywhere"` to your Gemfile to use Sidekiq's transactional client)
      end
    end

    Sidekiq.default_job_options["client_class"] = Sidekiq::TransactionAwareClient
    Sidekiq::JobUtil::TRANSIENT_ATTRIBUTES << "client_class"
    true
  end
end
