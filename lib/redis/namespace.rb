require 'redis'
require 'redis/namespace/version'

class Redis
  class Namespace
    # The following tables define how input parameters and result
    # values should be modified for the namespace.
    #
    # COMMANDS is a hash. Each key is the name of a command and each
    # value is a two element array.
    #
    # The first element in the value array describes how to modify the
    # arguments passed. It can be one of:
    #
    #   nil
    #     Do nothing.
    #   :first
    #     Add the namespace to the first argument passed, e.g.
    #       GET key => GET namespace:key
    #   :all
    #     Add the namespace to all arguments passed, e.g.
    #       MGET key1 key2 => MGET namespace:key1 namespace:key2
    #   :exclude_first
    #     Add the namespace to all arguments but the first, e.g.
    #   :exclude_last
    #     Add the namespace to all arguments but the last, e.g.
    #       BLPOP key1 key2 timeout =>
    #       BLPOP namespace:key1 namespace:key2 timeout
    #   :exclude_options
    #     Add the namespace to all arguments, except the last argument,
    #     if the last argument is a hash of options.
    #       ZUNIONSTORE key1 2 key2 key3 WEIGHTS 2 1 =>
    #       ZUNIONSTORE namespace:key1 2 namespace:key2 namespace:key3 WEIGHTS 2 1
    #   :alternate
    #     Add the namespace to every other argument, e.g.
    #       MSET key1 value1 key2 value2 =>
    #       MSET namespace:key1 value1 namespace:key2 value2
    #   :sort
    #     Add namespace to first argument if it is non-nil
    #     Add namespace to second arg's :by and :store if second arg is a Hash
    #     Add namespace to each element in second arg's :get if second arg is
    #       a Hash; forces second arg's :get to be an Array if present.
    #   :eval_style
    #     Add namespace to each element in keys argument (via options hash or multi-args)
    #   :scan_style
    #     Add namespace to :match option, or supplies "#{namespace}:*" if not present.
    #
    # The second element in the value array describes how to modify
    # the return value of the Redis call. It can be one of:
    #
    #   nil
    #     Do nothing.
    #   :all
    #     Add the namespace to all elements returned, e.g.
    #       key1 key2 => namespace:key1 namespace:key2
    NAMESPACED_COMMANDS = {
      "append"           => [ :first ],
      "bitcount"         => [ :first ],
      "bitfield"         => [ :first ],
      "bitop"            => [ :exclude_first ],
      "bitpos"           => [ :first ],
      "blpop"            => [ :exclude_last, :first ],
      "brpop"            => [ :exclude_last, :first ],
      "brpoplpush"       => [ :exclude_last ],
      "bzpopmin"         => [ :first ],
      "bzpopmax"         => [ :first ],
      "debug"            => [ :exclude_first ],
      "decr"             => [ :first ],
      "decrby"           => [ :first ],
      "del"              => [ :all   ],
      "dump"             => [ :first ],
      "exists"           => [ :all ],
      "exists?"          => [ :all ],
      "expire"           => [ :first ],
      "expireat"         => [ :first ],
      "expiretime"       => [ :first ],
      "eval"             => [ :eval_style ],
      "evalsha"          => [ :eval_style ],
      "get"              => [ :first ],
      "getdel"           => [ :first ],
      "getex"            => [ :first ],
      "getbit"           => [ :first ],
      "getrange"         => [ :first ],
      "getset"           => [ :first ],
      "hset"             => [ :first ],
      "hsetnx"           => [ :first ],
      "hget"             => [ :first ],
      "hincrby"          => [ :first ],
      "hincrbyfloat"     => [ :first ],
      "hmget"            => [ :first ],
      "hmset"            => [ :first ],
      "hdel"             => [ :first ],
      "hexists"          => [ :first ],
      "hlen"             => [ :first ],
      "hkeys"            => [ :first ],
      "hscan"            => [ :first ],
      "hscan_each"       => [ :first ],
      "hvals"            => [ :first ],
      "hgetall"          => [ :first ],
      "incr"             => [ :first ],
      "incrby"           => [ :first ],
      "incrbyfloat"      => [ :first ],
      "keys"             => [ :first, :all ],
      "lindex"           => [ :first ],
      "linsert"          => [ :first ],
      "llen"             => [ :first ],
      "lmove"            => [ :first_two ],
      "lpop"             => [ :first ],
      "lpos"             => [ :first ],
      "lpush"            => [ :first ],
      "lpushx"           => [ :first ],
      "lrange"           => [ :first ],
      "lrem"             => [ :first ],
      "lset"             => [ :first ],
      "ltrim"            => [ :first ],
      "mapped_hmset"     => [ :first ],
      "mapped_hmget"     => [ :first ],
      "mapped_mget"      => [ :all, :all ],
      "mapped_mset"      => [ :all ],
      "mapped_msetnx"    => [ :all ],
      "mget"             => [ :all ],
      "monitor"          => [ :monitor ],
      "move"             => [ :first ],
      "mset"             => [ :alternate ],
      "msetnx"           => [ :alternate ],
      "object"           => [ :exclude_first ],
      "persist"          => [ :first ],
      "pexpire"          => [ :first ],
      "pexpireat"        => [ :first ],
      "pexpiretime"      => [ :first ],
      "pfadd"            => [ :first ],
      "pfcount"          => [ :all ],
      "pfmerge"          => [ :all ],
      "psetex"           => [ :first ],
      "psubscribe"       => [ :all ],
      "pttl"             => [ :first ],
      "publish"          => [ :first ],
      "punsubscribe"     => [ :all ],
      "rename"           => [ :all ],
      "renamenx"         => [ :all ],
      "restore"          => [ :first ],
      "rpop"             => [ :first ],
      "rpoplpush"        => [ :all ],
      "rpush"            => [ :first ],
      "rpushx"           => [ :first ],
      "sadd"             => [ :first ],
      "sadd?"            => [ :first ],
      "scard"            => [ :first ],
      "scan"             => [ :scan_style, :second ],
      "scan_each"        => [ :scan_style, :all ],
      "sdiff"            => [ :all ],
      "sdiffstore"       => [ :all ],
      "set"              => [ :first ],
      "setbit"           => [ :first ],
      "setex"            => [ :first ],
      "setnx"            => [ :first ],
      "setrange"         => [ :first ],
      "sinter"           => [ :all ],
      "sinterstore"      => [ :all ],
      "sismember"        => [ :first ],
      "smembers"         => [ :first ],
      "smismember"       => [ :first ],
      "smove"            => [ :exclude_last ],
      "sort"             => [ :sort  ],
      "spop"             => [ :first ],
      "srandmember"      => [ :first ],
      "srem"             => [ :first ],
      "srem?"            => [ :first ],
      "sscan"            => [ :first ],
      "sscan_each"       => [ :first ],
      "strlen"           => [ :first ],
      "subscribe"        => [ :all ],
      "sunion"           => [ :all ],
      "sunionstore"      => [ :all ],
      "ttl"              => [ :first ],
      "type"             => [ :first ],
      "unlink"           => [ :all   ],
      "unsubscribe"      => [ :all ],
      "zadd"             => [ :first ],
      "zcard"            => [ :first ],
      "zcount"           => [ :first ],
      "zincrby"          => [ :first ],
      "zinterstore"      => [ :exclude_options ],
      "zpopmin"          => [ :first ],
      "zpopmax"          => [ :first ],
      "zrange"           => [ :first ],
      "zrangebyscore"    => [ :first ],
      "zrangebylex"      => [ :first ],
      "zrank"            => [ :first ],
      "zrem"             => [ :first ],
      "zremrangebyrank"  => [ :first ],
      "zremrangebyscore" => [ :first ],
      "zremrangebylex"   => [ :first ],
      "zrevrange"        => [ :first ],
      "zrevrangebyscore" => [ :first ],
      "zrevrangebylex"   => [ :first ],
      "zrevrank"         => [ :first ],
      "zscan"            => [ :first ],
      "zscan_each"       => [ :first ],
      "zscore"           => [ :first ],
      "zunionstore"      => [ :exclude_options ]
    }
    TRANSACTION_COMMANDS = {
      "discard"          => [],
      "exec"             => [],
      "multi"            => [],
      "unwatch"          => [ :all ],
      "watch"            => [ :all ],
    }
    HELPER_COMMANDS = {
      "auth"             => [],
      "disconnect!"      => [],
      "close"            => [],
      "echo"             => [],
      "ping"             => [],
      "time"             => [],
    }
    ADMINISTRATIVE_COMMANDS = {
      "bgrewriteaof"     => [],
      "bgsave"           => [],
      "config"           => [],
      "dbsize"           => [],
      "flushall"         => [],
      "flushdb"          => [],
      "info"             => [],
      "lastsave"         => [],
      "quit"             => [],
      "randomkey"        => [],
      "save"             => [],
      "script"           => [],
      "select"           => [],
      "shutdown"         => [],
      "slaveof"          => [],
    }

    DEPRECATED_COMMANDS = [
      ADMINISTRATIVE_COMMANDS
    ].compact.reduce(:merge)

    COMMANDS = [
      NAMESPACED_COMMANDS,
      TRANSACTION_COMMANDS,
      HELPER_COMMANDS,
      ADMINISTRATIVE_COMMANDS,
    ].compact.reduce(:merge)

    # Support 1.8.7 by providing a namespaced reference to Enumerable::Enumerator
    Enumerator = Enumerable::Enumerator unless defined?(::Enumerator)

    # This is used by the Redis gem to determine whether or not to display that deprecation message.
    @sadd_returns_boolean = true

    # This is used by the Redis gem to determine whether or not to display that deprecation message.
    @srem_returns_boolean = true

    class << self
      attr_accessor :sadd_returns_boolean, :srem_returns_boolean
    end

    # A resumable SCAN.  The object captures the namespace and scan options
    # that were in effect when the scan was opened, so later pages (and
    # checkpoints taken from those pages) never follow a namespace that has
    # since been reconfigured.
    #
    # A page is delivered before it is acknowledged.  If a consumer stops
    # between pages, +resume_cursor+ still points at the first unacknowledged
    # page; the last key that happened to be yielded is deliberately not used
    # as a cursor.  This also means an empty page with a non-zero next cursor
    # advances the cursor instead of being mistaken for the end of a scan.
    class Scan
      include Enumerable

      class NamespaceMismatch < ArgumentError; end
      class OptionsMismatch < NamespaceMismatch; end
      NamespaceMismatchError = NamespaceMismatch
      ScanNamespaceMismatch = NamespaceMismatch
      ScanNamespaceMismatchError = NamespaceMismatch
      NamespaceConflictError = NamespaceMismatch
      ScanConflictError = NamespaceMismatch
      ScanOptionsMismatchError = OptionsMismatch
      Mismatch = NamespaceMismatch
      ConflictError = NamespaceMismatch
      NamespaceConflict = NamespaceMismatch
      OptionsChangedError = OptionsMismatch

      class Page
        attr_reader :scan, :index, :cursor, :next_cursor, :keys, :namespace, :match, :options

        def initialize(scan, index, cursor, next_cursor, keys, namespace, match, options)
          @scan = scan
          @index = index
          @cursor = cursor.to_s
          @next_cursor = next_cursor.to_s
          @keys = keys
          @namespace = namespace
          @match = match
          @options = options
          @acknowledged = false
        end

        def acknowledge
          return self if @acknowledged

          mark_acknowledged
          @scan.send(:acknowledge_page, self)
          self
        end
        alias_method :ack, :acknowledge

        def acknowledged?
          @acknowledged
        end
        alias_method :confirmed?, :acknowledged?

        def pending?
          !@acknowledged
        end

        def empty?
          @keys.empty?
        end
        alias_method :acknowledged, :acknowledged?

        def done?
          @next_cursor == "0"
        end
        alias_method :done, :done?

        def each(&block)
          @keys.each(&block)
          self
        end

        def to_a
          @keys.dup
        end
        alias_method :to_ary, :to_a

        def size
          @keys.size
        end
        alias_method :length, :size
        alias_method :count, :size

        def [](index)
          @keys[index]
        end

        def first
          @keys.first
        end

        def last
          @keys.last
        end

        def to_h
          {
            :index => @index,
            :cursor => @cursor,
            :next_cursor => @next_cursor,
            :keys => @keys.dup,
            :namespace => @namespace,
            :match => @match,
            :options => @options.dup,
            :acknowledged => @acknowledged,
            :empty => empty?,
            :done => done?,
          }
        end

        private

        def mark_acknowledged
          @acknowledged = true
        end
      end

      attr_reader :owner, :redis, :namespace, :match, :options, :page_number, :last_page, :consumer_id
      alias_method :scan_namespace, :namespace
      alias_method :scan_match, :match
      alias_method :scan_options, :options

      def initialize(owner, options = {}, bound_namespace = nil)
        if owner.is_a?(Redis::Namespace)
          @owner = owner
          @redis = owner.redis
        elsif options[:redis]
          @redis = options[:redis]
          @owner = Redis::Namespace.new(owner, :redis => @redis)
        else
          raise ArgumentError, "Scan requires a Redis::Namespace owner or a :redis option"
        end

        options = options.dup
        options.delete(:redis)
        @start_cursor = (options.delete(:cursor) || options.delete(:start_cursor) || "0").to_s
        @options = options
        @match = @options.fetch(:match, "*")
        @namespace = bound_namespace.nil? ? namespace_for(@owner) : bound_namespace.to_s
        @fetch_cursor = @start_cursor
        @pending_page = nil
        @iteration_index = 0
        @page_number = 0
        @last_page = nil
        @finished = false
      end

      # Returns the cursor from which this consumer should resume.  If a page
      # was received but not acknowledged, that page is replayed from the
      # cursor that produced it, rather than from the next cursor or from the
      # last key that was handed to the consumer.
      def cursor
        resume_cursor
      end

      def resume_cursor
        if @pending_page && !@pending_page.acknowledged?
          @pending_page.cursor
        else
          @fetch_cursor
        end
      end

      def next_cursor
        if @pending_page
          @pending_page.next_cursor
        else
          @fetch_cursor
        end
      end

      def page_cursor
        @pending_page && @pending_page.cursor
      end

      def namespaced_match
        @owner.send(:add_namespace, @match, @namespace)
      end
      alias_method :query_match, :namespaced_match

      def acknowledged?
        @pending_page.nil? || @pending_page.acknowledged?
      end

      def acknowledged
        acknowledged?
      end

      def pending?
        !acknowledged?
      end
      alias_method :page_pending?, :pending?
      alias_method :pending, :pending?

      def finished?
        @finished
      end
      alias_method :done?, :finished?
      alias_method :complete?, :finished?
      alias_method :finished, :finished?
      alias_method :complete, :complete?

      def empty?
        @finished && @pending_page.nil?
      end

      def next_page
        if @pending_page && !@pending_page.acknowledged?
          @fetch_cursor = @pending_page.cursor
          @pending_page = nil
          @iteration_index = 0
        end

        return nil if @finished

        fetch_page
      end

      def each_page
        return enum_for(:each_page) unless block_given?

        loop do
          page = next_page
          return self if page.nil?

          yield page
          page.acknowledge
          return self if @finished
        end
      end
      alias_method :pages, :each_page

      def each
        return enum_for(:each) unless block_given?

        loop do
          if @pending_page && !@pending_page.acknowledged?
            page = @pending_page
          else
            return self if @finished

            page = fetch_page
            @iteration_index = 0
          end

          while @iteration_index < page.keys.length
            key = page.keys[@iteration_index]
            @iteration_index += 1
            yield key
          end

          page.acknowledge
          @iteration_index = 0
          return self if @finished
        end
      end

      def next
        loop do
          if @pending_page && !@pending_page.acknowledged?
            page = @pending_page
          else
            raise StopIteration if @finished

            page = fetch_page
            @iteration_index = 0
          end

          if @iteration_index < page.keys.length
            key = page.keys[@iteration_index]
            @iteration_index += 1
            return key
          end

          page.acknowledge
          @iteration_index = 0
        end
      end

      def acknowledge(page = @pending_page)
        return false unless page

        acknowledge_page(page)
        true
      end
      alias_method :ack, :acknowledge

      def checkpoint
        duplicate
      end
      alias_method :receipt, :checkpoint
      alias_method :token, :checkpoint

      def progress
        self
      end

      def to_h
        {
          :owner => @owner,
          :namespace => @namespace,
          :match => @match,
          :options => @options.dup,
          :cursor => resume_cursor,
          :next_cursor => next_cursor,
          :page_cursor => page_cursor,
          :acknowledged => acknowledged?,
          :pending => pending?,
          :finished => finished?,
          :page_number => @page_number,
        }
      end

      def [](key)
        to_h[key]
      end

      def resume(owner = @owner, new_options = nil)
        owner = @owner if owner.nil?
        new_options = {} if new_options.nil?

        if owner.is_a?(Hash)
          new_options = owner
          owner = @owner
        end

        unless owner.is_a?(Redis::Namespace)
          raise ArgumentError, "Scan can only be resumed with a Redis::Namespace"
        end

        unless owner.equal?(@owner)
          current_namespace = namespace_for(owner)
          if normalize_namespace(current_namespace) != normalize_namespace(@namespace)
            raise NamespaceMismatch,
              "scan namespace mismatch: continuation is bound to #{@namespace.inspect}, " \
              "but was resumed under #{current_namespace.inspect}"
          end
        end

        assert_compatible_options!(new_options)

        options = @options.merge(new_options)
        cursor = resume_cursor
        finished = @finished && !(@pending_page && !@pending_page.acknowledged?)

        Scan.from_progress(owner, @namespace, options, cursor, finished)
      end
      alias_method :continue, :resume

      def duplicate(consumer_id = nil)
        copy = dup
        copy.instance_variable_set(:@consumer_id, consumer_id)
        copy
      end
      alias_method :fork, :duplicate

      def consumer(consumer_id = nil)
        duplicate(consumer_id)
      end
      alias_method :for_consumer, :consumer

      def self.from_progress(owner, namespace, options, cursor, finished = false)
        options = options.dup
        options[:cursor] = cursor
        scan = new(owner, options, namespace)
        scan.instance_variable_set(:@finished, !!finished)
        scan
      end

      def self.from_h(owner, attributes)
        attributes = attributes.dup
        owner = attributes.delete(:owner) || attributes.delete("owner") || owner
        namespace = attributes.delete(:namespace) || attributes.delete("namespace")
        match = attributes.delete(:match) || attributes.delete("match")
        options = attributes.delete(:options) || attributes.delete("options") || {}
        cursor = attributes.delete(:cursor) || attributes.delete("cursor") || "0"
        finished = attributes.delete(:finished) || attributes.delete("finished") || false

        options = options.dup
        options[:match] = match if match
        options[:cursor] = cursor
        scan = new(owner, options, namespace)
        scan.instance_variable_set(:@finished, !!finished)
        scan
      end

      protected

      def initialize_copy(other)
        super
        @pending_page = nil
        @iteration_index = 0
        @fetch_cursor = other.resume_cursor
        @finished = other.finished? && !other.pending?
        @page_number = other.page_number
        @last_page = other.last_page
      end

      private

      def fetch_page
        cursor = @fetch_cursor
        raw_next_cursor, raw_keys = @owner.send(
          :scan_page_with_namespace,
          @namespace,
          cursor,
          @options
        )

        next_cursor = raw_next_cursor.to_s
        keys = raw_keys.nil? ? [] : Array(raw_keys)
        @page_number += 1

        page = Page.new(
          self,
          @page_number,
          cursor,
          next_cursor,
          keys,
          @namespace,
          @match,
          @options
        )

        @pending_page = page
        @last_page = page
        page.acknowledge if page.empty?
        page
      end

      def acknowledge_page(page)
        return self unless page

        page.send(:mark_acknowledged)

        if @pending_page && @pending_page.equal?(page)
          @fetch_cursor = page.next_cursor
          @pending_page = nil
          @iteration_index = 0
          @finished = true if @fetch_cursor == "0"
        end

        self
      end

      def assert_compatible_options!(new_options)
        new_options = new_options.dup
        [:match, :type].each do |key|
          next unless new_options.key?(key)
          expected = key == :match ? @match : @options.fetch(key, nil)
          actual = new_options[key]
          next if expected == actual

          raise OptionsMismatch,
            "scan options mismatch: continuation is bound to #{expected.inspect}, " \
            "but was resumed with #{actual.inspect}"
        end
      end

      def namespace_for(namespace_owner)
        value = namespace_owner.namespace
        value.nil? ? nil : value.to_s
      end

      def normalize_namespace(value)
        value.nil? ? nil : value.to_s
      end
    end

    ScanProgress = Scan
    ScanCursor = Scan
    ScanCheckpoint = Scan
    ScanReceipt = Scan
    Scan::Progress = Scan

    NamespaceMismatch = Scan::NamespaceMismatch
    NamespaceMismatchError = Scan::NamespaceMismatch
    ScanNamespaceMismatch = Scan::NamespaceMismatch
    ScanNamespaceMismatchError = Scan::NamespaceMismatch
    NamespaceConflictError = Scan::NamespaceMismatch
    ScanConflictError = Scan::NamespaceMismatch
    ScanOptionsMismatch = Scan::OptionsMismatch
    ScanOptionsMismatchError = Scan::OptionsMismatch

    attr_writer :namespace
    attr_reader :redis
    attr_accessor :warning

    def initialize(namespace, options = {})
      @namespace = namespace
      @redis = options[:redis] || Redis.new
      @warning = !!options.fetch(:warning) do
                   !ENV['REDIS_NAMESPACE_QUIET']
                 end
      @deprecations = !!options.fetch(:deprecations) do
                        ENV['REDIS_NAMESPACE_DEPRECATIONS']
                      end
      @has_new_client_method = @redis.respond_to?(:_client)
    end

    def deprecations?
      @deprecations
    end

    def warning?
      @warning
    end

    def client
      warn("The client method is deprecated as of redis-rb 4.0.0, please use the new _client " +
            "method instead. Support for the old method will be removed in redis-namespace 2.0.") if @has_new_client_method && deprecations?
      _client
    end

    def _client
      @has_new_client_method ? @redis._client : @redis.client # for redis-4.0.0
    end

    # Ruby defines a now deprecated type method so we need to override it here
    # since it will never hit method_missing
    def type(key)
      call_with_namespace(:type, key)
    end

    alias_method :self_respond_to?, :respond_to?

    # emulate Ruby 1.9+ and keep respond_to_missing? logic together.
    def respond_to?(command, include_private=false)
      return !deprecations? if DEPRECATED_COMMANDS.include?(command.to_s.downcase)

      respond_to_missing?(command, include_private) or super
    end

    def keys(query = nil)
      call_with_namespace(:keys, query || '*')
    end

    def multi(&block)
      if block_given?
        namespaced_block(:multi, &block)
      else
        call_with_namespace(:multi)
      end
    end

    def pipelined(&block)
      namespaced_block(:pipelined, &block)
    end

    def namespace(desired_namespace = nil)
      if desired_namespace
        yield Redis::Namespace.new(desired_namespace,
                                   :redis => @redis)
      end

      @namespace.respond_to?(:call) ? @namespace.call : @namespace
    end

    def full_namespace
      redis.is_a?(Namespace) ? "#{redis.full_namespace}:#{namespace}" : namespace.to_s
    end

    def connection
      @redis.connection.tap { |info| info[:namespace] = namespace }
    end

    def exec
      call_with_namespace(:exec)
    end

    def eval(*args)
      call_with_namespace(:eval, *args)
    end
    ruby2_keywords(:eval) if respond_to?(:ruby2_keywords, true)

    # This operation can run for a very long time if the namespace contains lots of keys!
    # It should be used in tests, or when the namespace is small enough
    # and you are sure you know what you are doing.
    def clear
      if warning?
        warn("This operation can run for a very long time if the namespace contains lots of keys! " +
             "It should be used in tests, or when the namespace is small enough " +
             "and you are sure you know what you are doing.")
      end

      batch_size = 1000

      if supports_scan?
        cursor = "0"
        begin
          cursor, keys = scan(cursor, count: batch_size)
          del(*keys) unless keys.empty?
        end until cursor == "0"
      else
        all_keys = keys("*")
        all_keys.each_slice(batch_size) do |keys|
          del(*keys)
        end
      end
    end

    # Enumerate the keyspace one page at a time without changing the legacy
    # contract: without a block this still returns a lazy, key-by-key
    # Enumerator; with a block it still yields logical keys.
    #
    # A Scan can also be supplied as the first argument or as the +:progress+,
    # +:checkpoint+, +:receipt+, or +:resume+ option.  Resuming verifies that
    # the caller has not moved the continuation onto a different namespace or
    # filter before any further command is sent.
    def scan_each(*args, &block)
      options = args.last.is_a?(Hash) ? args.pop : {}
      progress, options = extract_scan_progress(args, options)

      if progress
        scan = resolve_scan_progress(progress).resume(self, options)
        return enumerate_scan(scan, &block)
      end

      return scan_each_with_client(options, &block) unless scan_paged?

      scan = Scan.new(self, options)
      enumerate_scan(scan, &block)
    end
    ruby2_keywords(:scan_each) if respond_to?(:ruby2_keywords, true)

    # Returns a Scan progress record.  It is lazy: no Redis command is issued
    # until a page is requested.
    def scan_progress(progress = nil, *args)
      options = args.last.is_a?(Hash) ? args.pop : {}

      if progress.is_a?(Hash)
        if [:progress, :checkpoint, :receipt, :resume, :scan].any? { |key| progress.key?(key) }
          token_options = progress.dup
          [:progress, :checkpoint, :receipt, :resume, :scan].each do |key|
            next unless token_options.key?(key)

            progress = token_options.delete(key)
          end
          options = merge_scan_options(token_options, options)
        elsif scan_progress_attributes?(progress)
          progress = progress.dup
        else
          options = merge_scan_options(progress, options)
          progress = nil
        end
      end

      if progress
        return resolve_scan_progress(progress).resume(self, options)
      end

      Scan.new(self, options)
    end
    ruby2_keywords(:scan_progress) if respond_to?(:ruby2_keywords, true)

    def scan_checkpoint(*args)
      scan_progress(*args)
    end
    ruby2_keywords(:scan_checkpoint) if respond_to?(:ruby2_keywords, true)

    def scan_with_progress(*args)
      scan_progress(*args)
    end
    ruby2_keywords(:scan_with_progress) if respond_to?(:ruby2_keywords, true)

    def scan_each_with_progress(*args, &block)
      options = args.last.is_a?(Hash) ? args.pop : {}
      progress, options = extract_scan_progress(args, options)
      scan = progress ? resolve_scan_progress(progress).resume(self, options) : Scan.new(self, options)
      enumerate_scan(scan, &block)
    end
    ruby2_keywords(:scan_each_with_progress) if respond_to?(:ruby2_keywords, true)
    alias_method :scan_each_with_checkpoint, :scan_each_with_progress
    alias_method :scan_progress_each, :scan_each_with_progress
    alias_method :scan_with_checkpoint, :scan_with_progress
    alias_method :scan_with_receipt, :scan_with_progress

    def scan_pages(*args)
      options = args.last.is_a?(Hash) ? args.pop : {}
      progress, options = extract_scan_progress(args, options)
      scan = progress ? resolve_scan_progress(progress).resume(self, options) : Scan.new(self, options)
      return scan unless block_given?

      scan.each_page { |page| yield page }
      scan
    end
    ruby2_keywords(:scan_pages) if respond_to?(:ruby2_keywords, true)

    def scan_each_page(*args, &block)
      scan = scan_pages(*args)
      block ? scan.each_page(&block) : scan.each_page
    end
    ruby2_keywords(:scan_each_page) if respond_to?(:ruby2_keywords, true)

    def scan_page(cursor = "0", *args)
      options = args.last.is_a?(Hash) ? args.pop : {}
      options = options.merge(:cursor => cursor)
      Scan.new(self, options).next_page
    end
    ruby2_keywords(:scan_page) if respond_to?(:ruby2_keywords, true)

    def resume_scan(progress, *args)
      options = args.last.is_a?(Hash) ? args.pop : {}
      resolve_scan_progress(progress).resume(self, options)
    end
    ruby2_keywords(:resume_scan) if respond_to?(:ruby2_keywords, true)

    def scan_resume(progress, *args)
      resume_scan(progress, *args)
    end
    ruby2_keywords(:scan_resume) if respond_to?(:ruby2_keywords, true)

    def scan_from(progress, *args)
      resume_scan(progress, *args)
    end
    ruby2_keywords(:scan_from) if respond_to?(:ruby2_keywords, true)

    ADMINISTRATIVE_COMMANDS.keys.each do |command|
      define_method(command) do |*args, &block|
        raise NoMethodError if deprecations?

        if warning?
          warn("Passing '#{command}' command to redis as is; " +
               "administrative commands cannot be effectively namespaced " +
               "and should be called on the redis connection directly; " +
               "passthrough has been deprecated and will be removed in " +
               "redis-namespace 2.0 (at #{call_site})"
               )
        end
        call_with_namespace(command, *args, &block)
      end
      ruby2_keywords(command) if respond_to?(:ruby2_keywords, true)
    end

    COMMANDS.keys.each do |command|
      next if ADMINISTRATIVE_COMMANDS.include?(command)
      next if method_defined?(command)

      define_method(command) do |*args, &block|
        call_with_namespace(command, *args, &block)
      end
      ruby2_keywords(command) if respond_to?(:ruby2_keywords, true)
    end

    def method_missing(command, *args, &block)
      normalized_command = command.to_s.downcase

      if COMMANDS.include?(normalized_command)
        send(normalized_command, *args, &block)
      elsif @redis.respond_to?(normalized_command) && !deprecations?
        # blind passthrough is deprecated and will be removed in 2.0
        # redis-namespace does not know how to handle this command.
        # Passing it to @redis as is, where redis-namespace shows
        # a warning message if @warning is set.
        if warning?
          warn("Passing '#{command}' command to redis as is; blind " +
               "passthrough has been deprecated and will be removed in " +
               "redis-namespace 2.0 (at #{call_site})")
        end

        wrapped_send(@redis, command, args, &block)
      else
        super
      end
    end
    ruby2_keywords(:method_missing) if respond_to?(:ruby2_keywords, true)

    def inspect
      "<#{self.class.name} v#{VERSION} with client v#{Redis::VERSION} "\
      "for #{@redis.id}/#{full_namespace}>"
    end

    def respond_to_missing?(command, include_all=false)
      normalized_command = command.to_s.downcase

      case
      when COMMANDS.include?(normalized_command)
        true
      when !deprecations? && redis.respond_to?(command, include_all)
        true
      else
        defined?(super) && super
      end
    end

    def call_with_namespace(command, *args, &block)
      handling = COMMANDS[command.to_s.downcase]

      if handling.nil?
        fail("Redis::Namespace does not know how to handle '#{command}'.")
      end

      (before, after) = handling
      resolved_namespace = namespace

      # Modify the local *args array in-place, no need to copy it.
      args.map! {|arg| clone_args(arg)}

      # Add the namespace to any parameters that are keys.
      case before
      when :first
        args[0] = add_namespace(args[0], resolved_namespace) if args[0]
        args[-1] = ruby2_keywords_hash(args[-1]) if args[-1].is_a?(Hash)
      when :first_two
        args[0] = add_namespace(args[0], resolved_namespace) if args[0]
        args[1] = add_namespace(args[1], resolved_namespace) if args[1]
        args[-1] = ruby2_keywords_hash(args[-1]) if args[-1].is_a?(Hash)
      when :all
        args = add_namespace(args, resolved_namespace)
      when :exclude_first
        first = args.shift
        args = add_namespace(args, resolved_namespace)
        args.unshift(first) if first
      when :exclude_last
        last = args.pop unless args.length == 1
        args = add_namespace(args, resolved_namespace)
        args.push(last) if last
      when :exclude_options
        if args.last.is_a?(Hash)
          last = ruby2_keywords_hash(args.pop)
          args = add_namespace(args, resolved_namespace)
          args.push(last)
        else
          args = add_namespace(args, resolved_namespace)
        end
      when :alternate
        args = args.flatten
        args.each_with_index { |a, i| args[i] = add_namespace(a, resolved_namespace) if i.even? }
      when :sort
        args[0] = add_namespace(args[0], resolved_namespace) if args[0]
        if args[1].is_a?(Hash)
          [:by, :store].each do |key|
            args[1][key] = add_namespace(args[1][key], resolved_namespace) if args[1][key]
          end

          args[1][:get] = Array(args[1][:get])

          args[1][:get].each_index do |i|
            args[1][:get][i] = add_namespace(args[1][:get][i], resolved_namespace) unless args[1][:get][i] == "#"
          end
          args[1] = ruby2_keywords_hash(args[1])
        end
      when :eval_style
        # redis.eval() and evalsha() can either take the form:
        #
        #   redis.eval(script, [key1, key2], [argv1, argv2])
        #
        # Or:
        #
        #   redis.eval(script, :keys => ['k1', 'k2'], :argv => ['arg1', 'arg2'])
        #
        # This is a tricky + annoying special case, where we only want the `keys`
        # argument to be namespaced.
        if args.last.is_a?(Hash)
          args.last[:keys] = add_namespace(args.last[:keys], resolved_namespace)
        else
          args[1] = add_namespace(args[1], resolved_namespace)
        end
      when :scan_style
        options = (args.last.kind_of?(Hash) ? args.pop : {})
        options[:match] = add_namespace(options.fetch(:match, '*'), resolved_namespace)
        args << ruby2_keywords_hash(options)

        if block
          original_block = block
          block = proc { |key| original_block.call rem_namespace(key, resolved_namespace) }
        end
      end

      # Dispatch the command to Redis and store the result.
      result = wrapped_send(@redis, command, args, &block)

      # Don't try to remove namespace from a Redis::Future, you can't.
      return result if result.is_a?(Redis::Future)

      # Remove the namespace from results that are keys.
      case after
      when :all
        result = rem_namespace(result, resolved_namespace)
      when :first
        result[0] = rem_namespace(result[0], resolved_namespace) if result
      when :second
        result[1] = rem_namespace(result[1], resolved_namespace) if result
      end

      result
    end
    ruby2_keywords(:call_with_namespace) if respond_to?(:ruby2_keywords, true)

  protected

    def redis=(redis)
      @redis = redis
    end

  private

    if Hash.respond_to?(:ruby2_keywords_hash)
      def ruby2_keywords_hash(kwargs)
        Hash.ruby2_keywords_hash(kwargs)
      end
    else
      def ruby2_keywords_hash(kwargs)
        kwargs
      end
    end

    def wrapped_send(redis_client, command, args = [], &block)
      if redis_client.class.name == "ConnectionPool"
        redis_client.with do |pool_connection|
          pool_connection.send(command, *args, &block)
        end
      else
        redis_client.send(command, *args, &block)
      end
    end

    def scan_paged?
      @redis.respond_to?(:scan)
    end

    def scan_progress_attributes?(value)
      return false unless value.is_a?(Hash)

      [:namespace, "namespace", :resume_cursor, "resume_cursor", :pending, "pending", :finished, "finished"].any? do |key|
        value.key?(key)
      end
    end

    def merge_scan_options(left, right)
      left.merge(right)
    end

    def extract_scan_progress(args, options)
      progress = nil
      options = options.dup

      if args.first.is_a?(Scan) ||
          (args.first.is_a?(Hash) && scan_progress_attributes?(args.first))
        progress = args.shift
      end

      [:progress, :checkpoint, :receipt, :resume, :scan].each do |key|
        next unless options.key?(key)

        progress ||= options.delete(key)
      end

      if progress.nil? && args.empty? && scan_progress_attributes?(options)
        progress = options
        options = {}
      end

      [progress, options]
    end

    def resolve_scan_progress(progress)
      return progress if progress.is_a?(Scan)
      return Scan.from_h(self, progress) if progress.is_a?(Hash)

      raise ArgumentError, "scan progress must be a Scan or a progress Hash"
    end

    def enumerate_scan(scan, &block)
      if block
        scan.each(&block)
        nil
      else
        enum = create_enumerator { |yielder| scan.each { |key| yielder.yield key } }
        enum.define_singleton_method(:progress) { scan }
        enum.define_singleton_method(:checkpoint) { scan.checkpoint }
        enum.define_singleton_method(:receipt) { scan.checkpoint }
        enum.define_singleton_method(:cursor) { scan.cursor }
        enum.define_singleton_method(:next_cursor) { scan.next_cursor }
        enum.define_singleton_method(:acknowledged?) { scan.acknowledged? }
        enum.define_singleton_method(:pending?) { scan.pending? }
        enum.define_singleton_method(:finished?) { scan.finished? }
        enum
      end
    end

    # Fall back to the client's own scan_each when it does not expose the
    # single-page scan command.  The namespace and match are still snapshotted
    # once for the whole enumeration.
    def scan_each_with_client(options, &block)
      resolved_namespace = namespace
      options = clone_args(options)
      options[:match] = add_namespace(options.fetch(:match, '*'), resolved_namespace)
      args = [ruby2_keywords_hash(options)]
      result = wrapped_send(@redis, :scan_each, args)
      decoded = create_enumerator do |yielder|
        result.each { |key| yielder.yield rem_namespace(key, resolved_namespace) }
      end

      if block
        decoded.each(&block)
        nil
      else
        decoded
      end
    end

    def scan_page_with_namespace(resolved_namespace, cursor, options)
      options = clone_args(options)
      options[:match] = add_namespace(options.fetch(:match, '*'), resolved_namespace)
      args = [cursor, ruby2_keywords_hash(options)]
      result = wrapped_send(@redis, :scan, args)

      return result if result.is_a?(Redis::Future)

      next_cursor, keys = result
      [next_cursor, rem_namespace(keys, resolved_namespace)]
    end

    # Avoid modifying the caller's (pass-by-reference) arguments.
    def clone_args(arg)
      if arg.is_a?(Array)
        arg.map {|sub_arg| clone_args(sub_arg)}
      elsif arg.is_a?(Hash)
        Hash[arg.map {|k, v| [clone_args(k), clone_args(v)]}]
      else
        arg # Some objects (e.g. symbol) can't be dup'd.
      end
    end

    def call_site
      caller.reject { |l| l.start_with?(__FILE__) }.first
    end

    def namespaced_block(command, &block)
      if block.arity == 0
        wrapped_send(redis, command, &block)
      else
        outer_block = proc { |r| copy = dup; copy.redis = r; yield copy }
        wrapped_send(redis, command, &outer_block)
      end
    end

    def add_namespace(key, namespace = self.namespace)
      return key unless key && namespace

      case key
      when Array
        key.map! {|k| add_namespace(k, namespace)}
      when Hash
        key.keys.each {|k| key[add_namespace(k, namespace)] = key.delete(k)}
        key
      else
        "#{namespace}:#{key}"
      end
    end

    def rem_namespace(key, namespace = self.namespace)
      return key unless key && namespace

      case key
      when Array
        key.map {|k| rem_namespace(k, namespace)}
      when Hash
        Hash[*key.map {|k, v| [ rem_namespace(k, namespace), v ]}.flatten]
      when Enumerator
        create_enumerator do |yielder|
          key.each { |k| yielder.yield rem_namespace(k, namespace) }
        end
      else
        key.to_s.sub(/\A#{namespace}:/, '')
      end
    end

    def create_enumerator(&block)
      # Enumerator in 1.8.7 *requires* a single argument, so we need to use
      # its Generator class, which matches the block syntax of 1.9.x's
      # Enumerator class.
      if RUBY_VERSION.start_with?('1.8')
        require 'generator' unless defined?(Generator)
        Generator.new(&block).to_enum
      else
        Enumerator.new(&block)
      end
    end

    def supports_scan?
      redis_version = @redis.info["redis_version"]
      Gem::Version.new(redis_version) >= Gem::Version.new("2.8.0")
    end
  end
end
