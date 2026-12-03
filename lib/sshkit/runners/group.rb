module SSHKit

  module Runner

    class Group < Sequential
      attr_accessor :group_size
      attr_reader :dynamic_runner

      def initialize(hosts, options = nil, &block)
        super(hosts, options, &block)
        @group_size = @options[:group_size] || @options[:limit] || 2
      end

      def execute
        if dynamic?
          @dynamic_runner = DynamicGroup.new(hosts, options, &block)
          return @dynamic_runner.execute
        end

        hosts.each_slice(group_size).collect do |group_hosts|
          Parallel.new(group_hosts, &block).execute
          sleep wait_interval
        end.flatten
      end

      def dynamic?
        return false if fixed?
        return false if options.key?(:dynamic) && !option_enabled?(:dynamic)
        return true if [:dynamic, :rolling, :fill, :refill].any? { |option| option_enabled?(option) }
        return true if [:dynamic, :dynamic_groups, :rolling, :rolling_group, :rolling_groups, :adaptive].include?(strategy)
        return true if domain_options?
        return true if hosts_have_domain_properties?
        false
      end

      def fixed?
        return true if option_enabled?(:fixed)

        [:fixed, :batch, :batched, :groups, :fixed_group, :fixed_groups].include?(strategy)
      end

      def strategy
        raw = options[:strategy] || options[:mode] || options[:runner]
        raw && raw.to_sym
      end

      def results
        @dynamic_runner ? @dynamic_runner.results : []
      end

      def limit
        @dynamic_runner ? @dynamic_runner.limit : group_size
      end

      def domain_limit
        @dynamic_runner && @dynamic_runner.domain_limit
      end

      def diagnostics
        return @dynamic_runner.diagnostics if @dynamic_runner

        {
          strategy: :fixed,
          group_size: group_size,
          wait: wait_interval,
          results: results
        }
      end

      def explain
        @dynamic_runner ? @dynamic_runner.explain : "fixed groups of #{group_size} with #{wait_interval}s wait"
      end

      alias :report :explain

      def failures
        @dynamic_runner ? @dynamic_runner.failures : []
      end

      def completed
        @dynamic_runner ? @dynamic_runner.completed : []
      end

      def unstarted
        @dynamic_runner ? @dynamic_runner.unstarted : []
      end

      def result_for(host)
        @dynamic_runner && @dynamic_runner.result_for(host)
      end

      alias :result :result_for

      def result_for_alias(alias_name)
        @dynamic_runner && @dynamic_runner.result_for_alias(alias_name)
      end

      def slot_for(host)
        @dynamic_runner && @dynamic_runner.slot_for(host)
      end

      def slot_for_alias(alias_name)
        @dynamic_runner && @dynamic_runner.slot_for_alias(alias_name)
      end

      def acquired_slots
        @dynamic_runner ? @dynamic_runner.acquired_slots : {}
      end

      alias :slot_assignments :acquired_slots
      alias :slots :acquired_slots

      def slot_map
        @dynamic_runner ? @dynamic_runner.slot_map : {}
      end

      private

      def option_enabled?(name)
        return false unless options.key?(name)
        value = options[name]
        return false if value.nil? || value == false
        value.to_s != "false"
      end

      def domain_options?
        [:domain, :domain_of, :domain_for, :host_domain, :domain_property, :domain_attribute,
         :group_by, :zone, :zone_of,
         :domain_limit, :per_domain_limit, :max_per_domain, :max_concurrency_per_domain,
         :domain_concurrency_limit, :domain_concurrency, :concurrency_per_domain,
         :max_active_per_domain, :max_in_flight_per_domain, :limit_per_domain, :per_domain,
         :per_host_limit, :per_group_limit, :limit_per_group, :max_per_group, :zone_limit,
         :per_zone_limit, :max_per_zone, :domain_limits, :per_domain_limits, :domains,
         :domain_map, :groups, :group_map, :zones, :zone_map, :domain_aliases,
         :domain_alias_map, :group_aliases, :zone_aliases].any? do |key|
          options.key?(key)
        end
      end

      def hosts_have_domain_properties?
        hosts.any? do |host|
          next true if host.respond_to?(:domain) && !host.domain.nil?
          next false unless host.respond_to?(:properties)

          properties = host.properties
          next false unless properties.respond_to?(:to_h)

          DynamicGroup::DOMAIN_PROPERTIES.any? { |key| !properties.to_h[key].nil? }
        end
      end

    end

    class FixedGroup < Group
      def fixed?
        true
      end
    end

  end

end
