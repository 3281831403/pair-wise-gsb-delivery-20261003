autoload :OpenSSL, 'openssl'
autoload :URI, 'uri'

# Client class for talking to an MQTT server
module MQTT
  class Client
    # Hostname of the remote server
    attr_accessor :host

    # Port number of the remote server
    attr_accessor :port

    # The version number of the MQTT protocol to use (default 3.1.1)
    attr_accessor :version

    # Set to true to enable SSL/TLS encrypted communication
    #
    # Set to a symbol to use a specific variant of SSL/TLS.
    # Allowed values include:
    #
    # @example Using TLS 1.0
    #    client = Client.new('mqtt.example.com', :ssl => :TLSv1)
    # @see OpenSSL::SSL::SSLContext::METHODS
    attr_accessor :ssl

    # Set to false to skip tls hostname verification
    attr_accessor :verify_host

    # Time (in seconds) between pings to remote server (default is 15 seconds)
    attr_accessor :keep_alive

    # Set the 'Clean Session' flag when connecting? (default is true)
    attr_accessor :clean_session

    # Client Identifier
    attr_accessor :client_id

    # Number of seconds to wait for acknowledgement packets (default is 5 seconds)
    attr_accessor :ack_timeout

    # Set to true to make {#subscribe} wait for the broker to authorise every
    # subscription it sends (default is false).
    #
    # The same result can be requested for a single call by passing
    # `:wait => true` to {#subscribe}, or by using {#subscribe_and_wait};
    # the attribute only changes the default for calls that do not say.
    attr_accessor :verify_subscription

    # Number of seconds to connect to the server (default is 90 seconds)
    attr_accessor :connect_timeout

    # Username to authenticate to the server with
    attr_accessor :username

    # Password to authenticate to the server with
    attr_accessor :password

    # The topic that the Will message is published to
    attr_accessor :will_topic

    # Contents of message that is sent by server when client disconnect
    attr_accessor :will_payload

    # The QoS level of the will message sent by the server
    attr_accessor :will_qos

    # If the Will message should be retain by the server after it is sent
    attr_accessor :will_retain

    # Last ping response time
    attr_reader :last_ping_response

    # The outcome of subscribing to a single topic filter, as granted by the
    # broker in a SUBACK packet.
    #
    # One of these is returned for every requested filter, in the same order
    # that the filters were given to {#subscribe_and_wait}.
    class SubscriptionResult
      # The topic filter that this result is for
      attr_reader :topic

      # The QoS level that was requested for the topic filter
      attr_reader :requested_qos

      # The raw return code from the SUBACK packet
      attr_reader :return_code

      # Return code meaning that the subscription was refused by the broker
      FAILURE_RETURN_CODE = 0x80

      # The QoS levels that the broker is allowed to grant
      GRANTED_QOS_LEVELS = [0, 1, 2].freeze

      # Create a new subscription result
      def initialize(topic, requested_qos, return_code)
        @topic = topic
        @requested_qos = requested_qos
        @return_code = return_code
      end

      # The QoS level that the broker granted, or nil if it was rejected
      def qos
        granted? ? return_code : nil
      end

      # Returns true if the broker authorised the subscription
      def granted?
        GRANTED_QOS_LEVELS.include?(return_code)
      end

      # Returns true if the broker refused the subscription
      def rejected?
        !granted?
      end

      # A human readable reason for the broker refusing the subscription,
      # or nil if it was granted
      def reason
        return nil if granted?
        return 'rejected by broker' if return_code == FAILURE_RETURN_CODE

        format('unexpected return code 0x%2.2X', return_code)
      end

      def ==(other)
        other.is_a?(SubscriptionResult) &&
          other.topic == topic &&
          other.requested_qos == requested_qos &&
          other.return_code == return_code
      end
      alias eql? ==

      def hash
        [topic, requested_qos, return_code].hash
      end

      def to_a
        [topic, qos, reason]
      end

      def inspect
        if granted?
          "\#<#{self.class}: '#{topic}' granted QoS #{qos}>"
        else
          "\#<#{self.class}: '#{topic}' rejected (#{reason})>"
        end
      end
    end

    # Raised when a subscription request cannot be completed, either because
    # the broker did not answer, the connection went away, or the answer could
    # not be matched item by item to the request that was sent.
    class SubscriptionException < MQTT::ProtocolException
      # Packet identifier of the subscription request that failed
      attr_reader :packet_id

      # Topic filters that were requested, as [topic, qos] pairs
      attr_reader :topics

      # Return codes that the broker sent, or nil if no SUBACK was received
      attr_reader :return_codes

      def initialize(message, packet_id = nil, topics = nil, return_codes = nil)
        super(message)
        @packet_id = packet_id
        @topics = topics
        @return_codes = return_codes
      end
    end

    # Timeout between select polls (in seconds)
    SELECT_TIMEOUT = 0.5

    # Default attribute values
    ATTR_DEFAULTS = {
      :host => nil,
      :port => nil,
      :version => '3.1.1',
      :keep_alive => 15,
      :clean_session => true,
      :client_id => nil,
      :ack_timeout => 5,
      :verify_subscription => false,
      :connect_timeout => 30,
      :username => nil,
      :password => nil,
      :will_topic => nil,
      :will_payload => nil,
      :will_qos => 0,
      :will_retain => false,
      :ssl => false,
      :verify_host => true
    }

    # Create and connect a new MQTT Client
    #
    # Accepts the same arguments as creating a new client.
    # If a block is given, then it will be executed before disconnecting again.
    #
    # Example:
    #  MQTT::Client.connect('myserver.example.com') do |client|
    #    # do stuff here
    #  end
    #
    def self.connect(*args, &block)
      client = MQTT::Client.new(*args)
      client.connect(&block)
      client
    end

    # Generate a random client identifier
    # (using the characters 0-9 and a-z)
    def self.generate_client_id(prefix = 'ruby', length = 16)
      str = prefix.dup
      length.times do
        num = rand(36)
        # Adjust based on number or letter.
        num += num < 10 ? 48 : 87
        str += num.chr
      end
      str
    end

    # Create a new MQTT Client instance
    #
    # Accepts one of the following:
    # - a URI that uses the MQTT scheme
    # - a hostname and port
    # - a Hash containing attributes to be set on the new instance
    #
    # If no arguments are given then the method will look for a URI
    # in the MQTT_SERVER environment variable.
    #
    # Examples:
    #  client = MQTT::Client.new
    #  client = MQTT::Client.new('mqtt://myserver.example.com')
    #  client = MQTT::Client.new('mqtt://user:pass@myserver.example.com')
    #  client = MQTT::Client.new('myserver.example.com')
    #  client = MQTT::Client.new('myserver.example.com', 18830)
    #  client = MQTT::Client.new(:host => 'myserver.example.com')
    #  client = MQTT::Client.new(:host => 'myserver.example.com', :keep_alive => 30)
    #
    def initialize(*args)
      attributes = args.last.is_a?(Hash) ? args.pop : {}

      # Set server URI from environment if present
      attributes.merge!(parse_uri(ENV['MQTT_SERVER'])) if args.length.zero? && ENV['MQTT_SERVER']

      if args.length >= 1
        case args[0]
        when URI
          attributes.merge!(parse_uri(args[0]))
        when %r{^mqtts?://}
          attributes.merge!(parse_uri(args[0]))
        else
          attributes[:host] = args[0]
        end
      end

      if args.length >= 2
        attributes[:port] = args[1] unless args[1].nil?
      end

      raise ArgumentError, 'Unsupported number of arguments' if args.length >= 3

      # Merge arguments with default values for attributes
      ATTR_DEFAULTS.merge(attributes).each_pair do |k, v|
        send("#{k}=", v)
      end

      # Set a default port number
      if @port.nil?
        @port = @ssl ? MQTT::DEFAULT_SSL_PORT : MQTT::DEFAULT_PORT
      end

      if @ssl
        require 'openssl'
        require 'mqtt/openssl_fix'
      end

      # Initialise private instance variables
      @last_ping_request = current_time
      @last_ping_response = current_time
      @socket = nil
      @read_queue = Queue.new
      # Acknowledgements (PUBACK and SUBACK) that a caller is waiting for,
      # keyed by the packet identifier of the request that they answer
      @pending_acks = {}
      # Packet identifiers of requests whose caller gave up, which must not
      # have their late answer handed to another caller
      @forgotten_acks = {}
      @read_thread = nil
      @write_semaphore = Mutex.new
      @pending_acks_semaphore = Mutex.new
      @packet_id_semaphore = Mutex.new
    end

    # Get the OpenSSL context, that is used if SSL/TLS is enabled
    def ssl_context
      @ssl_context ||= OpenSSL::SSL::SSLContext.new
    end

    # Set a path to a file containing a PEM-format client certificate
    def cert_file=(path)
      self.cert = File.read(path)
    end

    # PEM-format client certificate
    def cert=(cert)
      ssl_context.cert = OpenSSL::X509::Certificate.new(cert)
    end

    # Set a path to a file containing a PEM-format client private key
    def key_file=(*args)
      path, passphrase = args.flatten
      ssl_context.key = OpenSSL::PKey.read(File.binread(path), passphrase)
    end

    # Set to a PEM-format client private key
    def key=(*args)
      cert, passphrase = args.flatten
      ssl_context.key = OpenSSL::PKey.read(cert, passphrase)
    end

    # Set a path to a file containing a PEM-format CA certificate and enable peer verification
    def ca_file=(path)
      ssl_context.ca_file = path
      ssl_context.verify_mode = OpenSSL::SSL::VERIFY_PEER unless path.nil?
    end

    # Set the Will for the client
    #
    # The will is a message that will be delivered by the server when the client dies.
    # The Will must be set before establishing a connection to the server
    def set_will(topic, payload, retain = false, qos = 0)
      self.will_topic = topic
      self.will_payload = payload
      self.will_retain = retain
      self.will_qos = qos
    end

    # Connect to the MQTT server
    # If a block is given, then yield to that block and then disconnect again.
    def connect(clientid = nil)
      @client_id = clientid unless clientid.nil?

      if @client_id.nil? || @client_id.empty?
        raise 'Must provide a client_id if clean_session is set to false' unless @clean_session

        # Empty client id is not allowed for version 3.1.0
        @client_id = MQTT::Client.generate_client_id if @version == '3.1.0'
      end

      raise 'No MQTT server host set when attempting to connect' if @host.nil?

      unless connected?
        # Create network socket
        tcp_socket = open_tcp_socket

        if @ssl
          # Set the protocol version
          ssl_context.ssl_version = @ssl if @ssl.is_a?(Symbol)

          @socket = OpenSSL::SSL::SSLSocket.new(tcp_socket, ssl_context)
          @socket.sync_close = true

          # Set hostname on secure socket for Server Name Indication (SNI)
          @socket.hostname = @host if @socket.respond_to?(:hostname=)

          @socket.connect

          @socket.post_connection_check(@host) if @verify_host
        else
          @socket = tcp_socket
        end

        # Construct a connect packet
        packet = MQTT::Packet::Connect.new(
          :version => @version,
          :clean_session => @clean_session,
          :keep_alive => @keep_alive,
          :client_id => @client_id,
          :username => @username,
          :password => @password,
          :will_topic => @will_topic,
          :will_payload => @will_payload,
          :will_qos => @will_qos,
          :will_retain => @will_retain
        )

        # Send packet
        send_packet(packet)

        # Receive response
        receive_connack

        # Start packet reading thread
        @read_thread = Thread.new(Thread.current) do |parent|
          Thread.current[:parent] = parent
          receive_packet while connected?
        end
      end

      return unless block_given?

      # If a block is given, then yield and disconnect
      begin
        yield(self)
      ensure
        disconnect
      end
    end

    # Disconnect from the MQTT server.
    # If you don't want to say goodbye to the server, set send_msg to false.
    def disconnect(send_msg = true)
      # Stop reading packets from the socket first
      @read_thread.kill if @read_thread && @read_thread.alive?
      @read_thread = nil

      return unless connected?

      # Close the socket if it is open
      if send_msg
        packet = MQTT::Packet::Disconnect.new
        send_packet(packet)
      end
      @socket.close unless @socket.nil?
      handle_close
      @socket = nil
    end

    # Checks whether the client is connected to the server.
    def connected?
      !@socket.nil? && !@socket.closed?
    end

    # Publish a message on a particular topic to the MQTT server.
    def publish(topic, payload = '', retain = false, qos = 0)
      raise ArgumentError, 'Topic name cannot be nil' if topic.nil?
      raise ArgumentError, 'Topic name cannot be empty' if topic.empty?

      packet = MQTT::Packet::Publish.new(
        :id => next_packet_id,
        :qos => qos,
        :retain => retain,
        :topic => topic,
        :payload => payload
      )

      if qos.zero?
        send_packet(packet)
        return
      end

      queue = wait_for_puback(packet.id)
      timed_out = false

      begin
        res = send_packet(packet)

        case await_ack(queue)
        when :timeout
          # The publication has given up, but its PUBACK may still arrive and
          # must not be mistaken for the answer to a later request
          timed_out = true
          -1
        when :close
          -1
        else
          res
        end
      ensure
        forget_ack(packet.id, :puback, timed_out)
      end
    end

    # Send a subscribe message for one or more topics on the MQTT server and
    # wait for the broker to authorise the subscriptions.
    #
    # Takes the same topic filters as {#subscribe} and returns one
    # {SubscriptionResult} per requested filter, in the order that the filters
    # were requested. Each result carries the QoS level that the broker
    # granted, or the reason that the subscription was rejected.
    #
    # For example:
    #   results = client.subscribe_and_wait( 'a/b' => 0, 'c/d' => 1 )
    #   results.each do |result|
    #     if result.granted?
    #       puts "#{result.topic} granted QoS #{result.qos}"
    #     else
    #       puts "#{result.topic} rejected: #{result.reason}"
    #     end
    #   end
    #
    # The same behaviour can be requested from {#subscribe} by passing
    # `:wait => true`, or made the default for every call by setting
    # {#verify_subscription}:
    #   client.subscribe( 'a/b', :wait => true )
    #
    # Every call owns its own request and its own acknowledgement.
    # Subscriptions started from other threads on the same connection are
    # unaffected, and replies that arrive out of order are matched to the
    # request that they answer using the packet identifier.
    #
    # Raises {SubscriptionException} if no SUBACK arrives within the
    # acknowledgement timeout, if the connection is closed while waiting, or
    # if the SUBACK does not contain exactly one return code per topic filter.
    # No partial result is returned in those cases.
    def subscribe_and_wait(*topics)
      topic_filters, = split_subscribe_arguments(topics)
      subscribe_and_await(topic_filters)
    end

    # Send a subscribe message for one or more topics on the MQTT server.
    # The topics parameter should be one of the following:
    # * String: subscribe to one topic with QoS 0
    # * Array: subscribe to multiple topics with QoS 0
    # * Hash: subscribe to multiple topics where the key is the topic and the value is the QoS level
    #
    # By default the packet is sent and the method returns without waiting for
    # the broker to acknowledge the request. Pass `:wait => true`, or set
    # {#verify_subscription} to true, to instead behave like
    # {#subscribe_and_wait} and return one {SubscriptionResult} per filter.
    #
    # For example:
    #   client.subscribe( 'a/b' )
    #   client.subscribe( 'a/b', 'c/d' )
    #   client.subscribe( ['a/b',0], ['c/d',1] )
    #   client.subscribe( 'a/b' => 0, 'c/d' => 1 )
    #   client.subscribe( 'a/b' => 0, 'c/d' => 1, :wait => true )
    #
    def subscribe(*topics)
      topic_filters, options = split_subscribe_arguments(topics)

      if options[:wait] || (options.empty? && @verify_subscription)
        return subscribe_and_await(topic_filters)
      end

      packet = MQTT::Packet::Subscribe.new(
        :id => next_packet_id,
        :topics => topic_filters
      )
      send_packet(packet)
    end

    # Return the next message received from the MQTT server.
    # An optional topic can be given to subscribe to.
    #
    # The method either returns the topic and message as an array:
    #   topic,message = client.get
    #
    # Or can be used with a block to keep processing messages:
    #   client.get('test') do |topic,payload|
    #     # Do stuff here
    #   end
    #
    def get(topic = nil, options = {})
      if block_given?
        get_packet(topic) do |packet|
          yield(packet.topic, packet.payload) unless packet.retain && options[:omit_retained]
        end
      else
        loop do
          # Wait for one packet to be available
          packet = get_packet(topic)
          return packet.topic, packet.payload unless packet.retain && options[:omit_retained]
        end
      end
    end

    # Return the next packet object received from the MQTT server.
    # An optional topic can be given to subscribe to.
    #
    # The method either returns a single packet:
    #   packet = client.get_packet
    #   puts packet.topic
    #
    # Or can be used with a block to keep processing messages:
    #   client.get_packet('test') do |packet|
    #     # Do stuff here
    #     puts packet.topic
    #   end
    #
    def get_packet(topic = nil)
      # Subscribe to a topic, if an argument is given
      subscribe(topic) unless topic.nil?

      if block_given?
        # Loop forever!
        loop do
          packet = @read_queue.pop
          yield(packet)
          puback_packet(packet) if packet.qos > 0
        end
      else
        # Wait for one packet to be available
        packet = @read_queue.pop
        puback_packet(packet) if packet.qos > 0
        return packet
      end
    end

    # Returns true if the incoming message queue is empty.
    def queue_empty?
      @read_queue.empty?
    end

    # Returns the length of the incoming message queue.
    def queue_length
      @read_queue.length
    end

    # Clear the incoming message queue.
    def clear_queue
      @read_queue.clear
    end

    # Send a unsubscribe message for one or more topics on the MQTT server
    def unsubscribe(*topics)
      topics = topics.first if topics.is_a?(Enumerable) && topics.count == 1

      packet = MQTT::Packet::Unsubscribe.new(
        :topics => topics,
        :id => next_packet_id
      )
      send_packet(packet)
    end

    private

    # A request that a caller is blocked on, waiting for the broker to
    # acknowledge it. Acknowledgements are matched to the request by packet
    # identifier and by packet type, so that the answer to one request can
    # never complete a different one.
    class PendingAck
      # Type of acknowledgment packet that is expected (:puback or :suback)
      attr_reader :kind

      # Queue that the acknowledgment packet is pushed onto
      attr_reader :queue

      def initialize(kind)
        @kind = kind
        @queue = Queue.new
      end
    end
    private_constant :PendingAck

    # Options that may be given as the final argument of #subscribe
    SUBSCRIBE_OPTIONS = [:wait].freeze
    private_constant :SUBSCRIBE_OPTIONS

    # Packet types that answer a request sent by this client
    ACK_PACKET_TYPES = [MQTT::Packet::Puback, MQTT::Packet::Suback].freeze
    private_constant :ACK_PACKET_TYPES

    # Separate the topic filters from the options in the arguments of
    # #subscribe. Options are recognised inside a Hash, so both
    # `subscribe('a/b', :wait => true)` and
    # `subscribe('a/b' => 0, :wait => true)` work.
    def split_subscribe_arguments(arguments)
      options = {}
      filters = []

      arguments.each do |argument|
        if argument.is_a?(Hash)
          remaining = argument.dup
          SUBSCRIBE_OPTIONS.each do |key|
            options[key] = remaining.delete(key) if remaining.key?(key)
          end
          filters << remaining unless remaining.empty?
        else
          filters << argument
        end
      end

      [filters, options]
    end

    # Send a SUBSCRIBE packet and block until the broker answers it, returning
    # one SubscriptionResult per topic filter that was requested.
    def subscribe_and_await(topic_filters)
      packet = MQTT::Packet::Subscribe.new(
        :id => next_packet_id,
        :topics => topic_filters
      )
      requested = packet.topics.map { |topic, qos| [topic, qos] }

      ack = wait_for_ack(packet.id, :suback)
      timed_out = false

      begin
        send_packet(packet)

        case (response = await_ack(ack))
        when :timeout
          # The broker may still answer this request later; that answer must
          # not be handed to any other caller
          timed_out = true
          raise SubscriptionException.new(
            "Timed out waiting for SUBACK for subscription request ##{packet.id}",
            packet.id, requested, nil
          )
        when :close
          raise SubscriptionException.new(
            "Connection closed while waiting for SUBACK for subscription request ##{packet.id}",
            packet.id, requested, nil
          )
        else
          build_subscription_results(packet, response)
        end
      ensure
        forget_ack(packet.id, :suback, timed_out)
      end
    end

    # Convert a SUBACK packet into one SubscriptionResult per requested filter.
    #
    # The return codes in a SUBACK are in the same order as the topic filters
    # in the SUBSCRIBE packet, so anything else (too few, too many or none) is
    # a protocol error and no results are returned at all.
    def build_subscription_results(request, suback)
      return_codes = suback.return_codes

      if return_codes.nil? || return_codes.length != request.topics.length
        raise SubscriptionException.new(
          "SUBACK for subscription request ##{request.id} contains " \
          "#{return_codes.nil? ? 'no' : return_codes.length} return code(s) " \
          "but #{request.topics.length} topic filter(s) were requested",
          request.id, request.topics, return_codes
        )
      end

      request.topics.zip(return_codes).map do |(topic, qos), return_code|
        SubscriptionResult.new(topic, qos, return_code)
      end
    end

    # Try to read a packet from the server
    # Also sends keep-alive ping packets.
    def receive_packet
      # Poll socket - is there data waiting?
      result = IO.select([@socket], [], [], SELECT_TIMEOUT)
      handle_timeouts
      unless result.nil?
        # Yes - read in the packet
        packet = MQTT::Packet.read(@socket)
        handle_packet packet
      end
      keep_alive!
    # Pass exceptions up to parent thread
    rescue ::Exception => exp
      unless @socket.nil?
        @socket.close
        @socket = nil
        handle_close
      end
      Thread.current[:parent].raise(exp)
    end

    # Register interest in the PUBACK for a publish request
    def wait_for_puback(id)
      wait_for_ack(id, :puback)
    end

    # Register interest in the acknowledgement packet for a request and return
    # the queue that the answer will be pushed onto
    def wait_for_ack(id, kind)
      @pending_acks_semaphore.synchronize do
        @pending_acks[id] = PendingAck.new(kind)
      end.queue
    end

    # Remove a request from the table of pending acknowledgements.
    #
    # Normally the entry is simply deleted. If the caller gave up while no
    # answer had arrived, the identifier is remembered as forgotten instead:
    # the broker may still answer that request, and that answer must be
    # discarded rather than handed to whichever caller reuses the identifier
    # next. A forgotten identifier is cleared when its late answer arrives, or
    # when the connection that could have sent it goes away.
    def forget_ack(id, kind, abandon = false)
      @pending_acks_semaphore.synchronize do
        @pending_acks.delete(id)

        if abandon
          @forgotten_acks[id] = kind
        else
          @forgotten_acks.delete(id)
        end
      end
    end

    # Block until the acknowledgement for a request arrives, the caller's
    # deadline expires or the connection closes.
    def await_ack(queue, timeout = @ack_timeout)
      deadline = current_time + timeout

      loop do
        response = queue.pop
        case response
        when :read_timeout
          return :timeout if current_time > deadline
        when :close
          return :close
        else
          return response
        end
      end
    end

    def handle_packet(packet)
      if packet.class == MQTT::Packet::Publish
        # Add to queue
        @read_queue.push(packet)
      elsif packet.class == MQTT::Packet::Pingresp
        @last_ping_response = current_time
      elsif ACK_PACKET_TYPES.include?(packet.class)
        deliver_ack(packet)
      end
      # Ignore all other packets
      # FIXME: implement responses for QoS  2
    end

    # Hand an acknowledgement packet to the request that is waiting for it
    def deliver_ack(packet)
      kind = ack_kind(packet)

      @pending_acks_semaphore.synchronize do
        # The first answer for an abandoned request is dropped, because the
        # caller has already gone and it must not be handed to a newer request
        # that happens to reuse the identifier. The next answer for that
        # identifier belongs to whoever is waiting for it now.
        if @forgotten_acks[packet.id] == kind
          @forgotten_acks.delete(packet.id)
          next
        end

        ack = @pending_acks[packet.id]
        ack.queue << packet if ack && ack.kind == kind
      end
    end

    def ack_kind(packet)
      packet.class == MQTT::Packet::Suback ? :suback : :puback
    end

    def handle_timeouts
      @pending_acks_semaphore.synchronize do
        @pending_acks.each_value { |ack| ack.queue << :read_timeout }
      end
    end

    def handle_close
      @pending_acks_semaphore.synchronize do
        @pending_acks.each_value { |ack| ack.queue << :close }
        # Nothing that was waiting on this connection can be completed by it
        @pending_acks.clear
        @forgotten_acks.clear
      end
    end

    if Process.const_defined? :CLOCK_MONOTONIC
      def current_time
        Process.clock_gettime(Process::CLOCK_MONOTONIC)
      end
    else
      # Support older Ruby
      def current_time
        Time.now.to_f
      end
    end

    def keep_alive!
      return unless @keep_alive > 0 && connected?

      response_timeout = (@keep_alive * 1.5).ceil
      if current_time >= @last_ping_request + @keep_alive
        packet = MQTT::Packet::Pingreq.new
        send_packet(packet)
        @last_ping_request = current_time
      elsif current_time > @last_ping_response + response_timeout
        raise MQTT::ProtocolException, "No Ping Response received for #{response_timeout} seconds"
      end
    end

    def puback_packet(packet)
      send_packet(MQTT::Packet::Puback.new(:id => packet.id))
    end

    # Read and check a connection acknowledgement packet
    def receive_connack
      Timeout.timeout(@ack_timeout) do
        packet = MQTT::Packet.read(@socket)
        if packet.class != MQTT::Packet::Connack
          raise MQTT::ProtocolException, "Response wasn't a connection acknowledgement: #{packet.class}"
        end

        # Check the return code
        if packet.return_code != 0x00
          # 3.2.2.3 If a server sends a CONNACK packet containing a non-zero
          # return code it MUST then close the Network Connection
          @socket.close
          raise MQTT::ProtocolException, packet.return_msg
        end
      end
    end

    # Send a packet to server
    def send_packet(data)
      # Raise exception if we aren't connected
      raise MQTT::NotConnectedException unless connected?

      # Only allow one thread to write to socket at a time
      @write_semaphore.synchronize do
        @socket.write(data.to_s)
      end
    end

    def parse_uri(uri)
      uri = URI.parse(uri) unless uri.is_a?(URI)
      if uri.scheme == 'mqtt'
        ssl = false
      elsif uri.scheme == 'mqtts'
        ssl = true
      else
        raise 'Only the mqtt:// and mqtts:// schemes are supported'
      end

      {
        :host => uri.host,
        :port => uri.port || nil,
        :username => uri.user ? URI::DEFAULT_PARSER.unescape(uri.user) : nil,
        :password => uri.password ? URI::DEFAULT_PARSER.unescape(uri.password) : nil,
        :ssl => ssl
      }
    end

    def next_packet_id
      # Requests can be started from several threads on the same connection,
      # so the counter must not hand the same identifier out twice
      @packet_id_semaphore.synchronize do
        @last_packet_id = (@last_packet_id || 0).next
        @last_packet_id = 1 if @last_packet_id > 0xffff
        @last_packet_id
      end
    end

    def open_tcp_socket
      return TCPSocket.new @host, @port, connect_timeout: @connect_timeout if RUBY_VERSION.to_f >= 3.0

      begin
        Timeout.timeout(@connect_timeout) do
          return TCPSocket.new(@host, @port)
        end
      rescue Timeout::Error
        raise IO::TimeoutError, "Connection timed out for \"#{@host}\" port #{@port}" if defined? IO::TimeoutError
        raise Errno::ETIMEDOUT, "Connection timed out for \"#{@host}\" port #{@port}"
      end
    end

    # ---- Deprecated attributes and methods  ---- #
    public

    # @deprecated Please use {#host} instead
    def remote_host
      host
    end

    # @deprecated Please use {#host=} instead
    def remote_host=(args)
      self.host = args
    end

    # @deprecated Please use {#port} instead
    def remote_port
      port
    end

    # @deprecated Please use {#port=} instead
    def remote_port=(args)
      self.port = args
    end
  end
end
