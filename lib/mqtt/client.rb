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

    # Timeout between select polls (in seconds)
    SELECT_TIMEOUT = 0.5

    # An ordered queue of received messages.
    #
    # This behaves like a Queue for the common case, but a waiting reader can
    # choose which message to take by giving a matching block. Messages that
    # are not selected are left in the queue, keeping their original order.
    # A message is removed from the queue by one reader only, so it is also
    # that reader that becomes responsible for acknowledging it.
    class MessageQueue
      # Create a new, empty, open queue
      def initialize
        @mutex = Mutex.new
        @condition = ConditionVariable.new
        @messages = []
        @closed = false
      end

      # Add a message to the end of the queue.
      #
      # @return [Boolean] false if the queue has been closed
      def push(message)
        @mutex.synchronize do
          return false if @closed

          @messages.push(message)
          @condition.broadcast
          true
        end
      end
      alias << push

      # Remove and return the oldest message that the matching block selects.
      #
      # Without a block the oldest message is taken. Messages that are not
      # selected are not moved, so the relative order of the remaining
      # messages is unchanged.
      #
      # @param timeout [Numeric, nil] seconds to wait for a matching message
      # @return [Array] the selected message (or nil) and a status of nil,
      #   :timeout or :closed
      def fetch(timeout = nil, &matcher)
        deadline = timeout.nil? ? nil : monotonic_time + timeout.to_f

        @mutex.synchronize do
          loop do
            index = if matcher.nil?
                      @messages.empty? ? nil : 0
                    else
                      @messages.index { |message| matcher.call(message) }
                    end
            return [@messages.delete_at(index), nil] unless index.nil?
            return [nil, :closed] if @closed
            return [nil, :timeout] if deadline && deadline <= monotonic_time

            if deadline
              @condition.wait(@mutex, deadline - monotonic_time)
            else
              @condition.wait(@mutex)
            end
          end
        end
      end

      # Remove and return the oldest message that the matching block selects.
      #
      # Returns nil if no message was available before the timeout expired,
      # or if the queue was closed.
      def pop(timeout = nil, &block)
        fetch(timeout, &block).first
      end

      # Remove all messages from the queue.
      def clear
        @mutex.synchronize do
          @messages.clear
          @condition.broadcast
          self
        end
      end

      # @return [Boolean] true if there are no messages waiting
      def empty?
        @mutex.synchronize { @messages.empty? }
      end

      # @return [Integer] the number of messages waiting
      def length
        @mutex.synchronize { @messages.length }
      end
      alias size length

      # @return [Boolean] true once the queue has been closed
      def closed?
        @mutex.synchronize { @closed }
      end

      # Stop accepting new messages and wake up all waiting readers.
      #
      # Messages that are already waiting remain readable; a reader is told
      # that the queue is closed only once there is nothing left for it.
      def close
        @mutex.synchronize do
          @closed = true
          @condition.broadcast
          self
        end
      end

      # Accept messages again, for example after reconnecting.
      def reopen
        @mutex.synchronize do
          @closed = false
          self
        end
      end

      private

      if Process.const_defined? :CLOCK_MONOTONIC
        def monotonic_time
          Process.clock_gettime(Process::CLOCK_MONOTONIC)
        end
      else
        # Support older Ruby
        def monotonic_time
          Time.now.to_f
        end
      end
    end

    # Default attribute values
    ATTR_DEFAULTS = {
      :host => nil,
      :port => nil,
      :version => '3.1.1',
      :keep_alive => 15,
      :clean_session => true,
      :client_id => nil,
      :ack_timeout => 5,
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
      @read_queue = MessageQueue.new
      @pubacks = {}
      @read_thread = nil
      @write_semaphore = Mutex.new
      @pubacks_semaphore = Mutex.new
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

        # Allow messages to be read again
        @read_queue.reopen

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

      # Wake up anyone waiting for a message, so that they don't block
      # forever on a connection that is going away
      @read_queue.close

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

      queue = qos.zero? ? nil : wait_for_puback(packet.id)

      res = send_packet(packet)

      return unless queue

      deadline = current_time + @ack_timeout

      loop do
        response = queue.pop
        case response
        when :read_timeout
          return -1 if current_time > deadline
        when :close
          return -1
        else
          @pubacks_semaphore.synchronize do
            @pubacks.delete packet.id
          end
          break
        end
      end

      res
    end

    # Send a subscribe message for one or more topics on the MQTT server.
    # The topics parameter should be one of the following:
    # * String: subscribe to one topic with QoS 0
    # * Array: subscribe to multiple topics with QoS 0
    # * Hash: subscribe to multiple topics where the key is the topic and the value is the QoS level
    #
    # For example:
    #   client.subscribe( 'a/b' )
    #   client.subscribe( 'a/b', 'c/d' )
    #   client.subscribe( ['a/b',0], ['c/d',1] )
    #   client.subscribe( 'a/b' => 0, 'c/d' => 1 )
    #
    def subscribe(*topics)
      packet = MQTT::Packet::Subscribe.new(
        :id => next_packet_id,
        :topics => topics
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
    # If the connection is closed while waiting for a packet, a
    # {MQTT::NotConnectedException} is raised.
    #
    def get_packet(topic = nil)
      # Subscribe to a topic, if an argument is given
      subscribe(topic) unless topic.nil?

      if block_given?
        # Loop forever!
        loop do
          packet = take_packet
          yield(packet)
          puback_packet(packet) if packet.qos > 0
        end
      else
        # Wait for one packet to be available
        packet = take_packet
        puback_packet(packet) if packet.qos > 0
        return packet
      end
    end

    # Return the next message, from those already received, whose topic
    # matches a topic filter.
    #
    # This is intended for several handlers to share a single connection:
    # each one can wait for the messages it is interested in, without
    # subscribing again or affecting anybody else's messages.
    #
    # Unlike {#get}, this method does not send a SUBSCRIBE packet to the
    # MQTT server. The filter is only used to choose from messages that the
    # client has already received. Messages that don't match are left in
    # the queue, in their original order, for other readers.
    #
    # The filter follows the MQTT topic filter rules, so it may contain the
    # '+' and '#' wildcards:
    #
    #   topic,payload = client.get_filtered('sensors/+/temperature')
    #
    # If a timeout (in seconds) is given and no matching message arrives in
    # time, nil is returned. If the connection is closed while waiting, a
    # {MQTT::NotConnectedException} is raised, so that the caller can tell
    # the two cases apart.
    #
    # A matching QoS 1 or QoS 2 message is only acknowledged once it has
    # actually been taken by this method.
    #
    # The timeout may also be given as a :timeout option, and a
    # :omit_retained option is accepted in the same way as for {#get}:
    #
    #   client.get_filtered('sensors/#', :timeout => 5)
    #
    def get_filtered(topic_filter, timeout = nil, options = {})
      timeout, options = split_timeout_options(timeout, options)
      deadline = timeout.nil? ? nil : current_time + timeout.to_f

      loop do
        remaining = deadline.nil? ? nil : [deadline - current_time, 0].max
        packet = get_packet_filtered(topic_filter, remaining)
        return nil if packet.nil?

        return packet.topic, packet.payload unless packet.retain && options[:omit_retained]
        return nil if remaining && remaining.zero?
      end
    end

    # Return the next packet object, from those already received, whose
    # topic matches a topic filter.
    #
    # This is the packet-level equivalent of {#get_filtered}; it does not
    # subscribe to anything on the MQTT server. If a timeout (in seconds)
    # is given and no matching message arrives in time, nil is returned.
    # If the connection is closed while waiting, a
    # {MQTT::NotConnectedException} is raised.
    #
    #   packet = client.get_packet_filtered('sensors/#')
    #   puts packet.topic
    #
    def get_packet_filtered(topic_filter, timeout = nil, options = {})
      timeout, = split_timeout_options(timeout, options)
      self.class.validate_topic_filter!(topic_filter)
      matcher = proc { |packet| self.class.topic_matches_filter?(topic_filter, packet.topic) }
      packet = take_packet(timeout, &matcher)
      return nil if packet.nil?

      puback_packet(packet) if packet.qos > 0
      packet
    end

    # Does a topic name match a topic filter, using the MQTT rules?
    #
    # A '+' matches exactly one topic level (which may be empty), while a
    # '#' matches the parent level and any number of levels below it, and
    # is only allowed as the last level of the filter.
    #
    #   MQTT::Client.topic_matches_filter?('a/+/c', 'a/b/c') # => true
    #   MQTT::Client.topic_matches_filter?('a/#', 'a')       # => true
    #
    def self.topic_matches_filter?(topic_filter, topic)
      filter_levels = topic_filter.to_s.split('/', -1)
      topic_levels = topic.to_s.split('/', -1)

      filter_levels.each_with_index do |level, index|
        # A '#' matches the parent level and everything below it
        return index == filter_levels.length - 1 if level == '#'
        return false if index >= topic_levels.length
        # A '+' matches any single level, including an empty one
        next if level == '+'
        return false unless level == topic_levels[index]
      end

      filter_levels.length == topic_levels.length
    end

    # Instance-level convenience wrapper for
    # {MQTT::Client.topic_matches_filter?}.
    def topic_matches_filter?(topic_filter, topic)
      self.class.topic_matches_filter?(topic_filter, topic)
    end

    # Raise an ArgumentError if a topic filter is not valid.
    #
    # A topic filter may be empty of wildcards, or use '+' as a whole level
    # and '#' as the whole of its last level.
    def self.validate_topic_filter!(topic_filter)
      if topic_filter.nil? || topic_filter.to_s.empty?
        raise ArgumentError, 'Topic filter cannot be nil or empty'
      end

      levels = topic_filter.to_s.split('/', -1)
      levels.each_with_index do |level, index|
        if level.include?('#') && level != '#'
          raise ArgumentError, "Invalid topic filter: '#' must occupy an entire level"
        elsif level.include?('+') && level != '+'
          raise ArgumentError, "Invalid topic filter: '+' must occupy an entire level"
        elsif level == '#' && index != levels.length - 1
          raise ArgumentError, "Invalid topic filter: '#' must be the last level"
        end
      end

      true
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

    # Allow a timeout to be passed either positionally or as an option
    def split_timeout_options(timeout, options)
      if timeout.is_a?(Hash)
        options = timeout
        timeout = options[:timeout]
      elsif timeout
        options = { :timeout => timeout }.merge(options)
      end
      [timeout, options || {}]
    end

    # Take a message from the read queue, optionally waiting for one that
    # the block accepts.
    #
    # Returns nil if the timeout expired before a suitable message arrived.
    # Raises {MQTT::NotConnectedException} if the queue was closed instead,
    # so that callers can distinguish "nothing arrived" from "the
    # connection went away".
    def take_packet(timeout = nil, &matcher)
      packet, status = @read_queue.fetch(timeout, &matcher)
      return packet unless packet.nil?

      raise MQTT::NotConnectedException if status == :closed

      nil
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

    def wait_for_puback(id)
      @pubacks_semaphore.synchronize do
        @pubacks[id] = Queue.new
      end
    end

    def handle_packet(packet)
      if packet.class == MQTT::Packet::Publish
        # Add to queue
        @read_queue.push(packet)
      elsif packet.class == MQTT::Packet::Pingresp
        @last_ping_response = current_time
      elsif packet.class == MQTT::Packet::Puback
        @pubacks_semaphore.synchronize do
          @pubacks[packet.id] << packet if @pubacks[packet.id]
        end
      end
      # Ignore all other packets
      # FIXME: implement responses for QoS  2
    end

    def handle_timeouts
      @pubacks_semaphore.synchronize do
        @pubacks.each_value { |q| q << :read_timeout }
      end
    end

    def handle_close
      @pubacks_semaphore.synchronize do
        @pubacks.each_value { |q| q << :close }
      end

      # Wake up readers waiting for a message
      @read_queue.close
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
      @last_packet_id = (@last_packet_id || 0).next
      @last_packet_id = 1 if @last_packet_id > 0xffff
      @last_packet_id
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
