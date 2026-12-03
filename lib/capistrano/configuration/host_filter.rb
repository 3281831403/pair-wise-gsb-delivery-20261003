module Capistrano
  class Configuration
    class HostFilter
      HOST_REFERENCE = /\A(?:[-A-Za-z0-9._-]+@)?[-A-Za-z0-9.]+(?::\d+)?\z/.freeze

      def initialize(values)
        av = Array(values).dup
        av = av.flat_map { |v| split_host_list(v) }
        @rex = regex_matcher(av)
      end

      def filter(servers)
        Array(servers).select { |server| matches?(server) }
      end

      private

      def split_host_list(value)
        return value unless value.is_a?(String)
        if value =~ /^(?<name>[-A-Za-z0-9.]+)(,\g<name>)*$/
          value.split(",")
        elsif identity_list?(value)
          value.split(",")
        else
          value
        end
      end

      # Comma-separated literal host references, optionally carrying a
      # `user@` identity and/or `:port`. Regex strings that happen to contain
      # commas (e.g. `server\d{1,3}`) do not match this grammar and stay
      # intact for the regular-expression matcher below.
      def identity_list?(value)
        value.split(",").all? { |part| HOST_REFERENCE.match?(part) }
      end

      def matches?(server)
        identity_candidates(server).any? { |candidate| @rex.match(candidate) }
      end

      # The legacy filter matches the hostname that SSHKit exposes via
      # `Server#to_s`. Identity-aware selectors may additionally name the
      # endpoint with its port and/or the login user (`user@host:port`), so
      # match against every representation of the target identity. A
      # selector without a user matches all identities bound to the endpoint.
      def identity_candidates(server)
        candidates = [server.to_s]
        return candidates unless server.respond_to?(:identity)

        identity = server.identity
        candidates << identity.to_s
        candidates << identity.endpoint_string
        candidates
      end

      def regex_matcher(values)
        values.map! do |v|
          case v
          when Regexp then v
          else
            vs = v.to_s
            vs =~ /^[-A-Za-z0-9.]+$/ ? /^#{Regexp.quote(vs)}$/ : Regexp.new(vs)
          end
        end
        Regexp.union values
      end
    end
  end
end
