require "set"
module Capistrano
  class Configuration
    # Identity of a logical backend target.
    #
    # A single endpoint (hostname + port) can back more than one release
    # target when the roles bound to it use different login configurations
    # (for example `alice@fixture:2222` and `bob@fixture:2222`). The login
    # user is therefore part of the identity. This is the same tuple SSHKit
    # uses to deduplicate the hosts handed to a coordinator, so the Capistrano
    # registry, the host filter and the execution batch all agree on what a
    # target is.
    class ServerIdentity
      attr_reader :user, :hostname, :port

      def initialize(user:, hostname:, port:)
        @user = user
        @hostname = hostname
        @port = port
      end

      def self.for(server)
        new(user: server.user, hostname: server.hostname, port: server.port)
      end

      def key
        [user, hostname, port]
      end

      def ==(other)
        other.is_a?(ServerIdentity) && key == other.key
      end
      alias eql? ==

      def hash
        key.hash
      end

      # `user@hostname:port`, omitting the parts that were not declared.
      def to_s
        [("#{user}@" if user), hostname.to_s, (":#{port}" if port)].compact.join
      end

      # The endpoint without the login identity (`hostname:port`). A host
      # selector that only names the endpoint matches every identity bound
      # to that endpoint.
      def endpoint_string
        "#{hostname}#{":#{port}" if port}"
      end
    end

    class Server < SSHKit::Host
      extend Forwardable
      def_delegators :properties, :roles, :fetch, :set

      def self.[](host)
        host.is_a?(Server) ? host : new(host)
      end

      def add_roles(roles)
        Array(roles).each { |role| add_role(role) }
        self
      end
      alias roles= add_roles

      def add_role(role)
        roles.add role.to_sym
        self
      end

      def has_role?(role)
        roles.include? role.to_sym
      end

      def select?(options)
        options.each do |k, v|
          callable = v.respond_to?(:call) ? v : ->(server) { server.fetch(v) }
          result = \
            case k
            when :filter, :select
              callable.call(self)
            when :exclude
              !callable.call(self)
            else
              fetch(k) == v
            end
          return false unless result
        end

        true
      end

      def primary
        self if fetch(:primary)
      end

      def with(properties)
        properties.each { |key, value| add_property(key, value) }
        self
      end

      def properties
        @properties ||= Properties.new
      end

      def netssh_options
        @netssh_options ||= super.merge(fetch(:ssh_options) || {})
      end

      def roles_array
        roles.to_a
      end

      def identity
        ServerIdentity.for(self)
      end

      def matches?(other)
        # This matching logic must stay in sync with `Servers#add_host` and
        # with the `ServerIdentity` tuple used by the host filter.
        identity == ServerIdentity.for(other)
      end

      private

      def add_property(key, value)
        if respond_to?("#{key}=")
          send("#{key}=", value)
        else
          set(key, value)
        end
      end

      class Properties
        def initialize
          @properties = {}
        end

        def set(key, value)
          pval = @properties[key]
          if pval.is_a?(Hash) && value.is_a?(Hash)
            pval.merge!(value)
          elsif pval.is_a?(Set) && value.is_a?(Set)
            pval.merge(value)
          elsif pval.is_a?(Array) && value.is_a?(Array)
            pval.concat value
          else
            @properties[key] = value
          end
        end

        def fetch(key)
          @properties[key]
        end

        def respond_to_missing?(method, _include_all=false)
          @properties.key?(method) || super
        end

        def roles
          @roles ||= Set.new
        end

        def keys
          @properties.keys
        end

        def method_missing(key, value=nil)
          if value
            set(lvalue(key), value)
          else
            fetch(key)
          end
        end

        def to_h
          @properties
        end

        private

        def lvalue(key)
          key.to_s.chomp("=").to_sym
        end
      end
    end
  end
end
