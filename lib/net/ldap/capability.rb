# -*- ruby encoding: utf-8 -*-

# Internal: Route-scoped, tri-state tracking of the RootDSE paged-results
# capability.
#
# The RFC 2696 paged-results control (OID 1.2.840.113556.1.4.319) is a
# property of the concrete directory node a connection is currently talking
# to. A single Net::LDAP object may move between a primary and standby
# nodes, or rebuild connections to the same hostname, so a verdict cached
# once on the client object can describe the wrong node. Capability evidence
# is therefore keyed by the connected path and the effective bind identity
# and carries provenance describing which probe produced the adopted verdict.
module Net
  class LDAP
    # A single capability verdict produced by (or attempted by) a RootDSE
    # probe for one connected path and identity.
    #
    # Probe outcomes are the three mutually exclusive tri-state values:
    # * +:supported+  - the RootDSE entry advertises the paged-results control.
    # * +:unsupported+ - the RootDSE was read successfully and does not
    #                    advertise the control.
    # * +:unknown+     - no trustworthy RootDSE evidence was obtained (a
    #                    timeout, read/protocol failure or empty response).
    # In addition, +:forced_off+ represents the legacy client policy
    # (+:force_no_page+), which disables paging without any RootDSE request;
    # it is a policy decision rather than a probe verdict and is never stored
    # in the route registry.
    #
    # An +:unknown+ record is retained only as last-attempt provenance. It is
    # never reused as a cached verdict and never enables paging; the next
    # search probes again according to the routing policy.
    class CapabilityRecord
      STATES = %i[unknown supported unsupported forced_off].freeze

      attr_reader :state,
                  :path,
                  :identity,
                  :attempts,
                  :probe_number,
                  :controls,
                  :probed_at,
                  :error,
                  :reason,
                  :history,
                  :connection_description,
                  :adoption_count

      def initialize(state:, path:, identity:, attempts: 1, controls: [],
                     probed_at: Time.now, error: nil, reason: nil,
                     connection: nil, history: [])
        raise ArgumentError, "invalid capability state: #{state.inspect}" unless STATES.include?(state)

        @state = state
        @path = path
        @identity = identity
        @attempts = attempts
        @probe_number = attempts
        @controls = Array(controls).map(&:to_s).freeze
        @probed_at = probed_at
        @error = error
        @reason = reason
        @history = Array(history).dup
        @connection_description = describe_connection(connection)
        @adoption_count = 0
      end

      def supported?
        @state == :supported
      end

      def unsupported?
        @state == :unsupported
      end

      def unknown?
        @state == :unknown
      end

      def forced_off?
        @state == :forced_off
      end

      # True when this record is backed by a successful RootDSE read and may
      # be reused for later queries on the same route.
      def definitive?
        @state == :supported || @state == :unsupported || @state == :forced_off
      end

      # The value passed to Net::LDAP::Connection#search as
      # +:paged_searches_supported+. Only an explicit positive verdict sends
      # the paging control; +:unsupported+ and +:unknown+ both search plain.
      def paged?
        supported?
      end

      # Record that a business query adopted this verdict without probing.
      def adopt!
        @adoption_count += 1
        self
      end

      # Human-readable provenance: which route, which probe attempt and what
      # evidence was adopted by the most recent decision.
      def explain
        route = [@path, @identity].compact.reject(&:empty?).join(" / ")
        oid = Net::LDAP::LDAPControls::PAGED_RESULTS
        case @state
        when :supported
          "Paged results supported by #{route}: RootDSE probe ##{@probe_number} " \
            "advertised #{oid}; probe attempts=#{@attempts}, adopted by " \
            "#{@adoption_count} business query(ies)."
        when :unsupported
          declared = @controls.empty? ? "no controls" : @controls.join(", ")
          "Paged results not supported by #{route}: RootDSE probe ##{@probe_number} " \
            "did not advertise #{oid} (declared #{declared}); probe attempts=" \
            "#{@attempts}, adopted by #{@adoption_count} business query(ies)."
        when :unknown
          detail = if @error
                     "#{@error.class}: #{@error.message}"
                   else
                     @reason || "no RootDSE evidence"
                   end
          "Paged results unknown for #{route}: RootDSE probe ##{@probe_number} failed " \
            "(#{detail}); this query searches without the paging control and the next " \
            "query re-probes the route."
        when :forced_off
          "Paging disabled by the legacy :force_no_page policy for #{route}; no RootDSE " \
            "probe was sent and business queries carry no paging control."
        end
      end

      def to_h
        {
          state: @state,
          path: @path,
          identity: @identity,
          attempts: @attempts,
          probe_number: @probe_number,
          controls: @controls,
          probed_at: @probed_at,
          error: @error ? "#{@error.class}: #{@error.message}" : nil,
          reason: @reason,
          connection: @connection_description,
          adoption_count: @adoption_count,
          history: @history,
        }
      end

      private

      def describe_connection(connection)
        return nil if connection.nil?
        if connection.respond_to?(:capability_path) && connection.capability_path
          connection.capability_path.to_s
        else
          "#{connection.class.name || "anonymous"}##{connection.object_id}"
        end
      end
    end

    # Stores the latest CapabilityRecord per route key
    # (<connected path>, <effective identity>). The store is scoped to one
    # Net::LDAP object; callers may inject a custom store via the
    # +:capability_registry+ constructor option to share or inspect state.
    class CapabilityRegistry
      def initialize
        @records = {}
        @mutex = Mutex.new
      end

      # Stable, secret-free identity descriptor for an auth hash. The bind
      # password is deliberately excluded.
      def self.identity_key(auth)
        auth = auth || {}
        method = auth[:method] || auth["method"] || :anonymous
        username = auth[:username] || auth["username"]
        [method.to_s, username.nil? ? nil : username.to_s]
          .compact
          .reject(&:empty?)
          .join(":")
      end

      def lookup(key)
        @mutex.synchronize { @records[key] }
      end

      def store(key, record)
        @mutex.synchronize { @records[key] = record }
        record
      end

      def records
        @mutex.synchronize { @records.values.dup }
      end

      def keys
        @mutex.synchronize { @records.keys.dup }
      end

      def reset
        @mutex.synchronize { @records.clear }
      end
    end
  end
end
