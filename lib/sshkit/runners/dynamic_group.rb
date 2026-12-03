module SSHKit

  module Runner

    class Result
      attr_accessor :host, :domain, :alias_name, :sequence, :status, :slot
      attr_accessor :value, :error, :reason, :not_started_reason
      attr_accessor :started_at, :finished_at, :callback_error

      def initialize(host, domain, alias_name, sequence)
        @host = host
        @domain = domain
        @alias_name = alias_name
        @sequence = sequence
        @status = :pending
      end

      def pending?
        status == :pending
      end

      def running?
        status == :running
      end

      def completed?
        status == :completed
      end

      def failed?
        status == :failed
      end

      alias :failure? :failed?

      def not_started?
        status == :not_started
      end

      alias :skipped? :not_started?

      def started?
        running? || completed? || failed?
      end

      def success?
        completed?
      end

      def slot_index
        slot.nil? ? nil : slot - 1
      end

      def exception
        error
      end

      def slot_id
        slot
      end

      alias :state :status
      alias :skip_reason :not_started_reason
      alias :failure_reason :reason

      def outcome
        case status
        when :completed then :success
        when :failed then :failure
        when :not_started then :not_started
        else status
        end
      end

      def actual_result
        failed? ? error : value
      end

      def duration
        return nil if started_at.nil? || finished_at.nil?
        finished_at - started_at
      end

      def label
        alias_name || host.to_s
      end

      alias :name :label

      def to_h
        {
          host: host.to_s,
          domain: domain,
          alias: alias_name,
          status: status,
          outcome: outcome,
          slot: slot,
          reason: reason,
          started_at: started_at,
          finished_at: finished_at,
          duration: duration,
          error: error
        }
      end
    end

    Target = Struct.new(:host, :domain, :alias_name, :sequence, :result)

    class DynamicGroup < Abstract
      FAIL_FAST_POLICIES = [:fail_fast, :stop, :abort, :halt, :raise, :raise_on_error, :raise_on_failure, :stop_on_error, :stop_immediately].freeze
      CONTINUE_POLICIES = [:continue, :keep_going, :continue_on_error, :ignore, :best_effort].freeze
      CONTINUE_AND_RAISE_POLICIES = [:continue_and_raise, :keep_going_and_raise].freeze
      DOMAIN_PROPERTIES = [:domain, :datacenter, :data_center, :site, :region, :location, :zone, :rack, :machine_room, :idc].freeze

      attr_reader :limit, :domain_limit, :failure_policy, :wait_interval

      def group_size
        limit
      end

      def initialize(hosts, options = nil, &block)
        super
        @options = options || {}
        @limit = positive_integer(option_value(:limit, :max_concurrency, :max_in_flight, :max_parallel, :max_active, :concurrency, :parallelism, :total_limit, :pool_size, :workers, :group_size) || 2, "limit")
        raw_domain_limit = option_value(:domain_limit, :per_domain_limit, :max_per_domain, :max_concurrency_per_domain, :domain_concurrency_limit, :domain_concurrency, :concurrency_per_domain, :max_active_per_domain, :max_in_flight_per_domain, :limit_per_domain, :per_domain, :per_host_limit, :per_group_limit, :limit_per_group, :max_per_group, :zone_limit, :per_zone_limit, :max_per_zone)
        if raw_domain_limit.is_a?(Hash)
          @domain_limit = @limit
          @domain_limits = normalize_domain_limits(raw_domain_limit)
        else
          @domain_limit = positive_integer(raw_domain_limit || @limit, "domain_limit")
          @domain_limits = normalize_domain_limits(option_value(:domain_limits, :per_domain_limits))
        end
        @failure_policy, @raise_on_failure = normalize_failure_policy
        @wait_interval = numeric_option(:wait, 0)
        @domain_resolver = option_value(:domain, :domain_of, :domain_for, :host_domain, :group_by, :datacenter, :site, :region, :location, :zone, :zone_of, :rack, :machine_room, :idc)
        @domain_property = option_value(:domain_property, :domain_attribute)
        @domain_map = option_value(:domains, :domain_map, :groups, :group_map, :zones, :zone_map)
        @domain_aliases = option_value(:domain_aliases, :domain_alias_map, :group_aliases, :zone_aliases)
        @aliases = option_value(:aliases, :host_aliases, :labels) || {}
        @default_domain = option_value(:default_domain)
        @on_complete = option_value(:on_complete, :after_complete)
        @input_warnings = []
        @input_errors = {}
        @duplicate_aliases = Hash.new { |hash, key| hash[key] = [] }
        @mutex = Mutex.new
        @condition = ConditionVariable.new
        @available_slots = (1..@limit).to_a
        @active_by_domain = Hash.new(0)
        @peak_by_domain = Hash.new(0)
        @pending_by_domain = Hash.new { |hash, key| hash[key] = [] }
        @failures = []
        @threads = []
        @active_count = 0
        @peak_concurrency = 0
        @stopping = false
        @stop_reason = nil
        prepare_targets
      end

      def execute
        @mutex.synchronize do
          unless @targets.empty?
            loop do
              start_ready_targets
              break if all_targets_terminal? && @active_count.zero?

              if @active_count.zero?
                mark_remaining_not_started(:no_admissible_target)
                break
              end

              @condition.wait(@mutex)
            end
          end

          mark_remaining_not_started
        end

        @threads.each(&:join)

        raise_first_failure if @raise_on_failure && @failures.any?
        mutex_results
      end

      def dynamic?
        true
      end

      def fixed?
        false
      end

      def results
        mutex_results
      end

      def diagnostics
        @mutex.synchronize do
          {
            strategy: :dynamic,
            limit: @limit,
            domain_limit: @domain_limit,
            domain_limits: @domain_limits.dup,
            requested_concurrency: @limit,
            peak_concurrency: @peak_concurrency,
            max_concurrency: @peak_concurrency,
            reached_concurrency: @peak_concurrency >= @limit,
            idle_capacity: [@limit - @peak_concurrency, 0].max,
            idle_reason: idle_reasons.first,
            idle_reasons: idle_reasons,
            failures: @failures.map { |result| result_summary(result) },
            not_started: @results.select(&:not_started?).map { |result| result_summary(result) },
            input_warnings: @input_warnings.dup,
            duplicate_aliases: duplicate_alias_summaries
          }
        end
      end

      alias :stats :diagnostics

      def explain
        data = diagnostics
        lines = []
        lines << "dynamic group: peak #{data[:peak_concurrency]}/#{data[:limit]}, domain limit #{data[:domain_limit]}"

        if data[:idle_reasons].empty?
          lines << "requested concurrency was reached"
        else
          data[:idle_reasons].each { |reason| lines << "idle capacity: #{describe_reason(reason)}" }
        end

        data[:failures].each { |failure| lines << "failed: #{failure[:label]} (#{failure[:reason]})" }
        data[:not_started].each { |result| lines << "not started: #{result[:label]} (#{result[:reason]})" }
        lines.join("\n")
      end

      def result_for(host)
        mutex_results.find { |result| result.host.equal?(host) || result.host == host }
      end

      alias :result :result_for

      def result_for_alias(alias_name)
        mutex_results.find { |result| result.alias_name.to_s == alias_name.to_s }
      end

      def slot_for(host)
        result = result_for(host)
        result && result.slot
      end

      def slot_for_alias(alias_name)
        result = result_for_alias(alias_name)
        result && result.slot
      end

      def acquired_slots
        @mutex.synchronize do
          @results.each_with_object({}) do |result, slots|
            slots[result.host] = result.slot unless result.slot.nil?
          end
        end
      end

      alias :slot_assignments :acquired_slots
      alias :slots :acquired_slots

      def slot_map
        @mutex.synchronize do
          @results.each_with_object({}) do |result, slots|
            slots[result.label] = result.slot unless result.slot.nil?
          end
        end
      end

      def failures
        results.select(&:failed?)
      end

      def completed
        results.select(&:completed?)
      end

      def unstarted
        results.select(&:not_started?)
      end

      alias :not_started :unstarted
      alias :report :explain

      private

      def prepare_targets
        @targets = hosts.each_with_index.map do |host, index|
          domain = resolve_domain(host, index)
          alias_name = resolve_alias(host, index)
          result = Result.new(host, domain, alias_name, index)
          target = Target.new(host, domain, alias_name, index, result)
          if @input_errors.key?(index)
            result.domain = :unresolved
            reason = "domain resolution failed: #{@input_errors[index]}"
            result.status = :not_started
            result.reason = reason
            result.not_started_reason = reason
          else
            @pending_by_domain[domain] << target
          end
          @duplicate_aliases[alias_name.to_s] << index
          target
        end
        @results = @targets.map(&:result)
      end

      def start_ready_targets
        return if @stopping

        while @available_slots.any?
          target = next_ready_target
          break if target.nil?

          slot = @available_slots.shift
          admit_target(target, slot)
        end
      end

      def next_ready_target
        eligible = @pending_by_domain.each_with_object([]) do |(domain, targets), domains|
          next if targets.empty?
          next if @active_by_domain[domain] >= effective_domain_limit(domain)
          domains << domain
        end

        return nil if eligible.empty?

        domain = eligible.min_by { |candidate| @pending_by_domain[candidate].first.sequence }
        @pending_by_domain[domain].shift
      end

      def admit_target(target, slot)
        result = target.result
        result.status = :running
        result.slot = slot
        result.started_at = Time.now

        @active_by_domain[target.domain] += 1
        @active_count += 1
        @peak_concurrency = [@peak_concurrency, @active_count].max
        @peak_by_domain[target.domain] = [@peak_by_domain[target.domain], @active_by_domain[target.domain]].max

        @threads << Thread.new do
          run_target(target, slot)
        end
      end

      def run_target(target, slot)
        result = target.result
        value = nil
        error = nil

        begin
          value = backend(target.host, &block).run
        rescue ::StandardError => e
          error = e
        ensure
          finished_at = Time.now
          @mutex.synchronize do
            result.finished_at = finished_at
            if error
              result.status = :failed
              result.error = error
              result.reason = "failed: #{error.message}"
              @failures << result
              stop_admissions(result) if @failure_policy == :fail_fast && !@stopping
            else
              result.status = :completed
              result.value = value
            end
          end

          invoke_completion_callback(result)
          sleep @wait_interval if wait_before_release?
          release_slot(target, slot)
        end
      end

      def invoke_completion_callback(result)
        return unless @on_complete
        @on_complete.call(result)
      rescue ::StandardError => e
        @mutex.synchronize { result.callback_error = e }
      end

      def wait_before_release?
        return false if @wait_interval <= 0
        return false if @failure_policy == :fail_fast && @stopping
        true
      end

      def release_slot(target, slot)
        @mutex.synchronize do
          @active_by_domain[target.domain] -= 1
          @active_count -= 1
          @available_slots << slot
          @condition.broadcast
        end
      end

      def stop_admissions(failed_result)
        @stopping = true
        @stop_reason = "fail-fast policy after #{failed_result.label} failed"
        @targets.each do |target|
          result = target.result
          next unless result.pending?
          result.status = :not_started
          result.reason = @stop_reason
          result.not_started_reason = @stop_reason
        end
      end

      def mark_remaining_not_started(default_reason = nil)
        reason = if @stopping
                   @stop_reason
                 elsif @targets.empty?
                   "no targets were provided"
                 elsif default_reason == :no_admissible_target
                   "no target could be admitted without exceeding the domain limit"
                 else
                   "target was not started"
                 end

        @targets.each do |target|
          result = target.result
          next unless result.pending?
          result.status = :not_started
          result.reason = reason
          result.not_started_reason = reason
        end
      end

      def all_targets_terminal?
        @results.none? { |result| result.pending? || result.running? }
      end

      def raise_first_failure
        failure = @failures.first
        host = failure.host
        message = "Exception while executing #{host.user ? "as #{host.user}@" : "on host "}#{host}: #{failure.error.message}"
        skipped = @results.select(&:not_started?)
        unless skipped.empty?
          details = skipped.map { |result| "#{result.label} (#{result.reason})" }.join("; ")
          message = "#{message}\nNot started: #{details}"
        end
        raise ExecuteError.new(failure.error), message
      end

      def mutex_results
        @mutex.synchronize { @results.dup }
      end

      def result_summary(result)
        {
          label: result.label,
          host: result.host.to_s,
          domain: result.domain,
          status: result.status,
          slot: result.slot,
          reason: result.reason,
          error: result.error && result.error.message
        }
      end

      def duplicate_alias_summaries
        @duplicate_aliases.select { |_alias_name, indexes| indexes.length > 1 }.map do |alias_name, indexes|
          { alias: alias_name, indexes: indexes.dup }
        end
      end

      def idle_reasons
        return [] if @peak_concurrency >= @limit

        reasons = []
        if @targets.length < @limit
          reasons << {
            reason: :not_enough_targets,
            targets: @targets.length,
            requested_concurrency: @limit
          }
        end

        if @stopping
          reasons << {
            reason: :failure_policy,
            detail: @stop_reason,
            requested_concurrency: @limit,
            peak_concurrency: @peak_concurrency
          }
        end

        unless @input_errors.empty?
          reasons << {
            reason: :input_errors,
            count: @input_errors.length,
            details: @input_errors.dup,
            requested_concurrency: @limit,
            peak_concurrency: @peak_concurrency
          }
        end

        domains_at_limit = @peak_by_domain.select do |domain, peak|
          peak >= effective_domain_limit(domain)
        end
        domains_at_limit.each do |domain, peak|
          reasons << {
            reason: :domain_limit,
            domain: domain,
            peak_concurrency: peak,
            domain_limit: effective_domain_limit(domain),
            requested_concurrency: @limit,
            overall_peak_concurrency: @peak_concurrency
          }
        end

        reasons << {
          reason: :no_admissible_targets,
          requested_concurrency: @limit,
          peak_concurrency: @peak_concurrency
        } if reasons.empty?

        reasons
      end

      def describe_reason(reason)
        case reason[:reason]
        when :not_enough_targets
          "only #{reason[:targets]} target(s) for #{reason[:requested_concurrency]} slot(s)"
        when :failure_policy
          reason[:detail]
        when :input_errors
          "#{reason[:count]} target(s) could not be scheduled because input resolution failed"
        when :domain_limit
          "domain #{reason[:domain]} reached #{reason[:peak_concurrency]}/#{reason[:domain_limit]} target(s)"
        else
          "peak concurrency was #{reason[:peak_concurrency]}/#{reason[:requested_concurrency]}"
        end
      end

      def effective_domain_limit(domain)
        [domain_limit_for(domain), @limit].min
      end

      def domain_limit_for(domain)
        return @domain_limits[domain] if @domain_limits.key?(domain)
        return @domain_limits[domain.to_s] if @domain_limits.key?(domain.to_s)
        return @domain_limits[domain.to_sym] if domain.respond_to?(:to_sym) && @domain_limits.key?(domain.to_sym)
        @domain_limit
      end

      def normalize_domain_limits(raw_limits)
        return {} if raw_limits.nil?
        unless raw_limits.is_a?(Hash)
          raise ArgumentError, "domain_limits must be a hash of domain => limit"
        end

        raw_limits.each_with_object({}) do |(domain, value), limits|
          limits[domain] = positive_integer(value, "domain_limits[#{domain.inspect}]")
        end
      end

      def normalize_failure_policy
        raw_policy = option_value(:failure_policy, :on_error, :on_failure, :error_policy, :failure_strategy, :error_handling)
        raw_policy = :continue if option_value(:continue_on_error, :continue_on_failure)
        raw_policy = :fail_fast if option_value(:stop_on_error, :stop_on_failure)
        raw_policy ||= :fail_fast

        policy = raw_policy.respond_to?(:to_sym) ? raw_policy.to_sym : raw_policy
        if FAIL_FAST_POLICIES.include?(policy)
          [:fail_fast, option_value(:raise_on_failure, :raise_errors) == false ? false : true]
        elsif CONTINUE_POLICIES.include?(policy)
          [:continue, option_value(:raise_on_failure, :raise_errors) == true]
        elsif CONTINUE_AND_RAISE_POLICIES.include?(policy)
          [:continue, true]
        else
          raise ArgumentError, "Unknown failure policy #{raw_policy.inspect}"
        end
      end

      def positive_integer(value, name)
        integer = Integer(value)
        raise ArgumentError, "#{name} must be a positive integer, got #{value.inspect}" unless integer > 0
        integer
      rescue ArgumentError, TypeError
        raise ArgumentError, "#{name} must be a positive integer, got #{value.inspect}"
      end

      def numeric_option(name, default)
        value = @options.key?(name) ? @options[name] : default
        Float(value).tap do |number|
          raise ArgumentError, "#{name} must be zero or greater, got #{value.inspect}" if number < 0
        end
      rescue ArgumentError, TypeError
        raise ArgumentError, "#{name} must be zero or greater, got #{value.inspect}"
      end

      def option_value(*names)
        names.each do |name|
          return @options[name] if @options.key?(name)
        end
        nil
      end

      def resolve_domain(host, index)
        resolver = @domain_map
        resolver = @domain_resolver if resolver.nil?

        domain = resolve_domain_value(resolver, host, index)
        domain = host_property_domain(host) if domain.nil?
        domain = host.domain if domain.nil? && host.respond_to?(:domain)
        domain = @default_domain if domain.nil? && !@default_domain.nil?
        domain = host.hostname if domain.nil?
        canonical_domain(domain)
      rescue ::StandardError => e
        @input_warnings << "domain for #{host}: #{e.message}"
        @input_errors[index] = e.message
        nil
      end

      def resolve_domain_value(resolver, host, index)
        return nil if resolver.nil?

        if resolver.respond_to?(:call)
          resolver.call(host)
        elsif resolver.is_a?(Hash)
          domain_from_map(resolver, host, index)
        elsif resolver.is_a?(Array)
          resolver[index]
        elsif resolver.is_a?(Symbol)
          host_property(host, resolver.to_sym)
        elsif resolver.is_a?(String)
          host_property(host, resolver.to_sym) || resolver
        else
          resolver
        end
      end

      def domain_from_map(map, host, index)
        [host, host.hostname, host.hostname.to_sym, host.to_s, index, index.to_s].each do |key|
          return map[key] if map.key?(key)
        end
        nil
      end

      def canonical_domain(domain)
        return domain unless @domain_aliases.is_a?(Hash)

        [domain, domain.to_s].each do |key|
          return @domain_aliases[key] if @domain_aliases.key?(key)
        end
        return @domain_aliases.fetch(domain.to_sym, domain) if domain.respond_to?(:to_sym)
        domain
      end

      def host_property_domain(host)
        keys = []
        keys << @domain_property.to_sym if @domain_property
        keys.concat(DOMAIN_PROPERTIES)

        keys.each do |key|
          value = host_property(host, key)
          return value unless value.nil?
        end
        nil
      end

      def host_property(host, key)
        if host.respond_to?(key)
          value = host.send(key)
          return value unless value.nil?
        end

        properties = host.respond_to?(:properties) ? host.properties : nil
        if properties && properties.respond_to?(:to_h)
          properties.to_h[key]
        elsif properties && properties.respond_to?(key)
          properties.send(key)
        end
      rescue ::StandardError
        nil
      end

      def resolve_alias(host, index)
        alias_name = if @aliases.respond_to?(:call)
                       @aliases.call(host)
                     elsif @aliases.is_a?(Hash)
                       @aliases[host] || @aliases[host.hostname] || @aliases[host.to_s] ||
                         @aliases[index] || @aliases[index.to_s]
                     end
        alias_name || host_property(host, :alias) || host_property(host, :name) || host.to_s
      rescue ::StandardError => e
        @input_warnings << "alias for #{host}: #{e.message}"
        host.to_s
      end
    end

    Dynamic = DynamicGroup
    Rolling = DynamicGroup
    RollingGroup = DynamicGroup
    AdaptiveGroup = DynamicGroup

  end

end
