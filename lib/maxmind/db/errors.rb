# frozen_string_literal: true

module MaxMind
  class DB
    # An InvalidDatabaseError means the {MaxMind
    # DB}[https://maxmind.github.io/MaxMind-DB/] file is corrupt or invalid.
    class InvalidDatabaseError < RuntimeError
    end

    # Shared diagnostics for errors raised while processing a batch. Each
    # failure records the original request index and address, not just the
    # search-tree node or data pointer that failed.
    module BatchFailure
      # One failed item from a batch lookup.
      Request = Struct.new(:index, :ip_address, :error, :pointer, keyword_init: true)

      attr_reader :failures

      alias requests failures
      alias affected_requests failures

      def index
        failures.first.index
      end

      alias request_index index

      def indices
        failures.map(&:index)
      end

      alias request_indices indices

      def ip_address
        failures.first.ip_address
      end

      alias address ip_address

      def ip_addresses
        failures.map(&:ip_address)
      end

      alias addresses ip_addresses

      def errors
        failures.map(&:error)
      end
    end

    # Raised when a batch lookup fails while reading the search tree or a
    # record in the data section. The original InvalidDatabaseError is
    # available through +cause+.
    class BatchLookupError < InvalidDatabaseError
      include BatchFailure

      def initialize(failures)
        @failures = failures.freeze
        super(batch_message(@failures))
      end

      private

      def batch_message(failures)
        first = failures.first
        if failures.one?
          "#{first.error.message} (batch request index #{first.index}, " \
            "address #{first.ip_address})"
        else
          items = failures.map do |failure|
            "index #{failure.index} (#{failure.ip_address})"
          end
          "#{first.error.message} (batch requests: #{items.join(', ')})"
        end
      end
    end

    # Raised when a batch contains an address that cannot be looked up, such
    # as an invalid address or an IPv6 address in an IPv4-only database.
    class BatchAddressError < ArgumentError
      include BatchFailure

      def initialize(failures)
        @failures = failures.freeze
        first = failures.first
        super("#{first.error.message} (batch request index #{first.index}, " \
              "address #{first.ip_address})")
      end
    end
  end
end
