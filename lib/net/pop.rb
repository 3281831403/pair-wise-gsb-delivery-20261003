# frozen_string_literal: true
# = net/pop.rb
#
# Copyright (c) 1999-2007 Yukihiro Matsumoto.
#
# Copyright (c) 1999-2007 Minero Aoki.
#
# Written & maintained by Minero Aoki <aamine@loveruby.net>.
#
# Documented by William Webber and Minero Aoki.
#
# This program is free software. You can re-distribute and/or
# modify this program under the same terms as Ruby itself,
# Ruby Distribute License.
#
# NOTE: You can find Japanese version of this document at:
# http://docs.ruby-lang.org/ja/latest/library/net=2fpop.html
#
#   $Id$
#
# See Net::POP3 for documentation.
#

require 'net/protocol'
require 'digest/md5'
require 'timeout'

begin
  require "openssl"
rescue LoadError
end

module Net

  # Non-authentication POP3 protocol error
  # (reply code "-ERR", except authentication).
  class POPError < ProtocolError; end

  # POP3 authentication error.
  class POPAuthenticationError < ProtoAuthError; end

  # Unexpected response from the server.
  class POPBadResponse < POPError; end

  #
  # Metadata attached to the String returned by POPMail#header.
  #
  # The header itself is still a plain String, so existing callers can keep
  # treating the return value as the raw header bytes.  When a header limit is
  # used, the metadata tells callers how much of the header was read, how much
  # was retained, and whether the server response was drained to its end.
  #
  module POPHeaderInfo
    # Number of header bytes read from the server, including the blank line
    # that separates the header from the body.
    def header_bytes_read
      @pop_header_bytes_read
    end
    alias bytes_read header_bytes_read
    alias offset header_bytes_read
    alias stopped_at header_bytes_read
    alias read_to header_bytes_read

    # Number of header bytes retained in this String.
    def header_bytes_retained
      @pop_header_bytes_retained
    end
    alias bytes_retained header_bytes_retained

    # The configured header byte limit, or nil when unlimited.
    def header_limit
      @pop_header_limit
    end
    alias max_bytes header_limit
    alias limit header_limit

    # :top or :retr.
    def header_command
      @pop_header_command
    end
    alias command header_command

    # True when the blank line ending the header was observed.
    def header_complete?
      @pop_header_complete
    end
    alias complete? header_complete?
    alias complete header_complete?
    alias header_complete header_complete?

    # True when part of the header was not retained because of the limit.
    def header_truncated?
      @pop_header_truncated
    end
    alias truncated? header_truncated?
    alias truncated header_truncated?
    alias header_truncated header_truncated?
    alias partial? header_truncated?
    alias partial header_truncated?
    alias limited? header_truncated?

    # True when the response was consumed through its terminating "." line.
    def connection_usable?
      @pop_header_connection_usable
    end
    alias usable? connection_usable?
    alias usable connection_usable?
    alias connection_usable connection_usable?
    alias connection_ok? connection_usable?

    # True when RETR was used after TOP reported that it was not implemented.
    def fallback?
      @pop_header_fallback
    end
    alias fallback fallback?
    alias used_retr_fallback? fallback?
    alias used_retr? fallback?

    # Bytes of body discarded after the header, if any.
    def body_bytes_discarded
      @pop_body_bytes_discarded
    end
    alias discarded_bytes body_bytes_discarded
    alias body_bytes body_bytes_discarded

    # Header bytes plus body bytes read from the server.
    def total_bytes_read
      @pop_header_bytes_read.to_i + @pop_body_bytes_discarded.to_i
    end
    alias total_bytes total_bytes_read
    alias consumed_bytes total_bytes_read

    def data
      self
    end

    def header
      self
    end

    def header_info
      {
        bytes_read: header_bytes_read,
        bytes_retained: header_bytes_retained,
        limit: header_limit,
        command: header_command,
        complete: header_complete?,
        truncated: header_truncated?,
        connection_usable: connection_usable?,
        fallback: fallback?,
        body_bytes_discarded: body_bytes_discarded,
        total_bytes_read: total_bytes_read
      }
    end
    alias to_h header_info
    alias metadata header_info
  end

  #
  # == What is This Library?
  #
  # This library provides functionality for retrieving
  # email via POP3, the Post Office Protocol version 3. For details
  # of POP3, see [RFC1939] (http://www.ietf.org/rfc/rfc1939.txt).
  #
  # == Examples
  #
  # === Retrieving Messages
  #
  # This example retrieves messages from the server and deletes them
  # on the server.
  #
  # Messages are written to files named 'inbox/1', 'inbox/2', ....
  # Replace 'pop.example.com' with your POP3 server address, and
  # 'YourAccount' and 'YourPassword' with the appropriate account
  # details.
  #
  #     require 'net/pop'
  #
  #     pop = Net::POP3.new('pop.example.com')
  #     pop.start('YourAccount', 'YourPassword')             # (1)
  #     if pop.mails.empty?
  #       puts 'No mail.'
  #     else
  #       i = 0
  #       pop.each_mail do |m|   # or "pop.mails.each ..."   # (2)
  #         File.open("inbox/#{i}", 'w') do |f|
  #           f.write m.pop
  #         end
  #         m.delete
  #         i += 1
  #       end
  #       puts "#{pop.mails.size} mails popped."
  #     end
  #     pop.finish                                           # (3)
  #
  # 1. Call Net::POP3#start and start POP session.
  # 2. Access messages by using POP3#each_mail and/or POP3#mails.
  # 3. Close POP session by calling POP3#finish or use the block form of #start.
  #
  # === Shortened Code
  #
  # The example above is very verbose. You can shorten the code by using
  # some utility methods. First, the block form of Net::POP3.start can
  # be used instead of POP3.new, POP3#start and POP3#finish.
  #
  #     require 'net/pop'
  #
  #     Net::POP3.start('pop.example.com', 110,
  #                     'YourAccount', 'YourPassword') do |pop|
  #       if pop.mails.empty?
  #         puts 'No mail.'
  #       else
  #         i = 0
  #         pop.each_mail do |m|   # or "pop.mails.each ..."
  #           File.open("inbox/#{i}", 'w') do |f|
  #             f.write m.pop
  #           end
  #           m.delete
  #           i += 1
  #         end
  #         puts "#{pop.mails.size} mails popped."
  #       end
  #     end
  #
  # POP3#delete_all is an alternative for #each_mail and #delete.
  #
  #     require 'net/pop'
  #
  #     Net::POP3.start('pop.example.com', 110,
  #                     'YourAccount', 'YourPassword') do |pop|
  #       if pop.mails.empty?
  #         puts 'No mail.'
  #       else
  #         i = 1
  #         pop.delete_all do |m|
  #           File.open("inbox/#{i}", 'w') do |f|
  #             f.write m.pop
  #           end
  #           i += 1
  #         end
  #       end
  #     end
  #
  # And here is an even shorter example.
  #
  #     require 'net/pop'
  #
  #     i = 0
  #     Net::POP3.delete_all('pop.example.com', 110,
  #                          'YourAccount', 'YourPassword') do |m|
  #       File.open("inbox/#{i}", 'w') do |f|
  #         f.write m.pop
  #       end
  #       i += 1
  #     end
  #
  # === Memory Space Issues
  #
  # All the examples above get each message as one big string.
  # This example avoids this.
  #
  #     require 'net/pop'
  #
  #     i = 1
  #     Net::POP3.delete_all('pop.example.com', 110,
  #                          'YourAccount', 'YourPassword') do |m|
  #       File.open("inbox/#{i}", 'w') do |f|
  #         m.pop do |chunk|    # get a message little by little.
  #           f.write chunk
  #         end
  #         i += 1
  #       end
  #     end
  #
  # === Using APOP
  #
  # The net/pop library supports APOP authentication.
  # To use APOP, use the Net::APOP class instead of the Net::POP3 class.
  # You can use the utility method, Net::POP3.APOP(). For example:
  #
  #     require 'net/pop'
  #
  #     # Use APOP authentication if $isapop == true
  #     pop = Net::POP3.APOP($isapop).new('apop.example.com', 110)
  #     pop.start('YourAccount', 'YourPassword') do |pop|
  #       # Rest of the code is the same.
  #     end
  #
  # === Fetch Only Selected Mail Using 'UIDL' POP Command
  #
  # If your POP server provides UIDL functionality,
  # you can grab only selected mails from the POP server.
  # e.g.
  #
  #     def need_pop?( id )
  #       # determine if we need pop this mail...
  #     end
  #
  #     Net::POP3.start('pop.example.com', 110,
  #                     'Your account', 'Your password') do |pop|
  #       pop.mails.select { |m| need_pop?(m.unique_id) }.each do |m|
  #         do_something(m.pop)
  #       end
  #     end
  #
  # The POPMail#unique_id() method returns the unique-id of the message as a
  # String. Normally the unique-id is a hash of the message.
  #
  class POP3 < Protocol
    # version of this library
    VERSION = "0.1.2"

    #
    # Class Parameters
    #

    # returns the port for POP3
    def POP3.default_port
      default_pop3_port()
    end

    # The default port for POP3 connections, port 110
    def POP3.default_pop3_port
      110
    end

    # The default port for POP3S connections, port 995
    def POP3.default_pop3s_port
      995
    end

    def POP3.socket_type   #:nodoc: obsolete
      Net::InternetMessageIO
    end

    #
    # Utilities
    #

    # Returns the APOP class if +isapop+ is true; otherwise, returns
    # the POP class.  For example:
    #
    #     # Example 1
    #     pop = Net::POP3::APOP($is_apop).new(addr, port)
    #
    #     # Example 2
    #     Net::POP3::APOP($is_apop).start(addr, port) do |pop|
    #       ....
    #     end
    #
    def POP3.APOP(isapop)
      isapop ? APOP : POP3
    end

    # Starts a POP3 session and iterates over each POPMail object,
    # yielding it to the +block+.
    # This method is equivalent to:
    #
    #     Net::POP3.start(address, port, account, password) do |pop|
    #       pop.each_mail do |m|
    #         yield m
    #       end
    #     end
    #
    # This method raises a POPAuthenticationError if authentication fails.
    #
    # === Example
    #
    #     Net::POP3.foreach('pop.example.com', 110,
    #                       'YourAccount', 'YourPassword') do |m|
    #       file.write m.pop
    #       m.delete if $DELETE
    #     end
    #
    def POP3.foreach(address, port = nil,
                     account = nil, password = nil,
                     isapop = false, &block)  # :yields: message
      start(address, port, account, password, isapop) {|pop|
        pop.each_mail(&block)
      }
    end

    # Starts a POP3 session and deletes all messages on the server.
    # If a block is given, each POPMail object is yielded to it before
    # being deleted.
    #
    # This method raises a POPAuthenticationError if authentication fails.
    #
    # === Example
    #
    #     Net::POP3.delete_all('pop.example.com', 110,
    #                          'YourAccount', 'YourPassword') do |m|
    #       file.write m.pop
    #     end
    #
    def POP3.delete_all(address, port = nil,
                        account = nil, password = nil,
                        isapop = false, &block)
      start(address, port, account, password, isapop) {|pop|
        pop.delete_all(&block)
      }
    end

    # Opens a POP3 session, attempts authentication, and quits.
    #
    # This method raises POPAuthenticationError if authentication fails.
    #
    # === Example: normal POP3
    #
    #     Net::POP3.auth_only('pop.example.com', 110,
    #                         'YourAccount', 'YourPassword')
    #
    # === Example: APOP
    #
    #     Net::POP3.auth_only('pop.example.com', 110,
    #                         'YourAccount', 'YourPassword', true)
    #
    def POP3.auth_only(address, port = nil,
                       account = nil, password = nil,
                       isapop = false)
      new(address, port, isapop).auth_only account, password
    end

    # Starts a pop3 session, attempts authentication, and quits.
    # This method must not be called while POP3 session is opened.
    # This method raises POPAuthenticationError if authentication fails.
    def auth_only(account, password)
      raise IOError, 'opening previously opened POP session' if started?
      start(account, password) {
        ;
      }
    end

    #
    # SSL
    #

    @ssl_params = nil

    # :call-seq:
    #    Net::POP.enable_ssl(params = {})
    #
    # Enable SSL for all new instances.
    # +params+ is passed to OpenSSL::SSLContext#set_params.
    def POP3.enable_ssl(*args)
      @ssl_params = create_ssl_params(*args)
    end

    # Constructs proper parameters from arguments
    def POP3.create_ssl_params(verify_or_params = {}, certs = nil)
      begin
        params = verify_or_params.to_hash
      rescue NoMethodError
        params = {}
        params[:verify_mode] = verify_or_params
        if certs
          if File.file?(certs)
            params[:ca_file] = certs
          elsif File.directory?(certs)
            params[:ca_path] = certs
          end
        end
      end
      return params
    end

    # Disable SSL for all new instances.
    def POP3.disable_ssl
      @ssl_params = nil
    end

    # returns the SSL Parameters
    #
    # see also POP3.enable_ssl
    def POP3.ssl_params
      return @ssl_params
    end

    # returns +true+ if POP3.ssl_params is set
    def POP3.use_ssl?
      return !@ssl_params.nil?
    end

    # returns whether verify_mode is enable from POP3.ssl_params
    def POP3.verify
      return @ssl_params[:verify_mode]
    end

    # returns the :ca_file or :ca_path from POP3.ssl_params
    def POP3.certs
      return @ssl_params[:ca_file] || @ssl_params[:ca_path]
    end

    #
    # Session management
    #

    # Creates a new POP3 object and open the connection.  Equivalent to
    #
    #   Net::POP3.new(address, port, isapop).start(account, password)
    #
    # If +block+ is provided, yields the newly-opened POP3 object to it,
    # and automatically closes it at the end of the session.
    #
    # === Example
    #
    #    Net::POP3.start(addr, port, account, password) do |pop|
    #      pop.each_mail do |m|
    #        file.write m.pop
    #        m.delete
    #      end
    #    end
    #
    def POP3.start(address, port = nil,
                   account = nil, password = nil,
                   isapop = false, **options, &block)   # :yield: pop
      new(address, port, isapop, **options).start(account, password, &block)
    end

    # Creates a new POP3 object.
    #
    # +address+ is the hostname or ip address of your POP3 server.
    #
    # The optional +port+ is the port to connect to.
    #
    # The optional +isapop+ specifies whether this connection is going
    # to use APOP authentication; it defaults to +false+.
    #
    # This method does *not* open the TCP connection.
    def initialize(addr, port = nil, isapop = false, **options)
      @address = addr
      @ssl_params = POP3.ssl_params
      @port = port
      @apop = isapop

      @header_fallback = !!option_value(options, :header_fallback,
                                            :retr_fallback,
                                            :retr_header_fallback,
                                            :allow_fallback,
                                            :fallback_to_retr,
                                            :fallback)
      @header_limit = option_value(options, :max_header_bytes,
                                         :header_limit,
                                         :max_header_size,
                                         :header_budget,
                                         :header_byte_limit,
                                         :max_bytes,
                                         :limit)
      @header_limit = Integer(@header_limit) unless @header_limit.nil?
      raise ArgumentError, 'header limit must not be negative' if @header_limit && @header_limit < 0

      @command = nil
      @socket = nil
      @started = false
      @open_timeout = 30
      @read_timeout = 60
      @debug_output = nil

      @mails = nil
      @n_mails = nil
      @n_bytes = nil
    end

    # Does this instance use APOP authentication?
    def apop?
      @apop
    end

    # When true, POPMail#header falls back to RETR if the server explicitly
    # reports that the TOP command is not implemented.  The default is false.
    #
    # This is deliberately opt-in: other TOP errors (authentication,
    # permission, temporary failures, or a disconnected connection) are
    # raised unchanged and are never retried with RETR.
    def header_fallback
      @header_fallback
    end

    def header_fallback=(enabled)
      @header_fallback = !!enabled
    end

    def header_fallback?
      @header_fallback
    end

    # Explicitly enable/disable the RETR header fallback.
    def enable_header_fallback
      @header_fallback = true
      self
    end

    def disable_header_fallback
      @header_fallback = false
      self
    end

    # Default maximum number of header bytes retained by POPMail#header.
    # nil means unlimited.  A per-call limit can be supplied to POPMail#header.
    def header_limit
      @header_limit
    end

    def header_limit=(bytes)
      @header_limit = bytes.nil? ? nil : Integer(bytes)
      raise ArgumentError, 'header limit must not be negative' if @header_limit && @header_limit < 0
      @header_limit
    end

    alias max_header_bytes header_limit
    alias max_header_bytes= header_limit=
    alias max_header_size header_limit
    alias max_header_size= header_limit=
    alias header_budget header_limit
    alias header_budget= header_limit=

    alias retr_fallback header_fallback
    alias retr_fallback? header_fallback?
    alias retr_fallback= header_fallback=
    alias retr_header_fallback header_fallback
    alias retr_header_fallback? header_fallback?
    alias retr_header_fallback= header_fallback=
    alias fallback_to_retr header_fallback
    alias fallback_to_retr? header_fallback?
    alias fallback_to_retr= header_fallback=
    alias allow_header_fallback header_fallback
    alias allow_header_fallback= header_fallback=
    alias enable_retr_fallback enable_header_fallback
    alias disable_retr_fallback disable_header_fallback
    alias enable_retr_header_fallback enable_header_fallback
    alias disable_retr_header_fallback disable_header_fallback

    # does this instance use SSL?
    def use_ssl?
      return !@ssl_params.nil?
    end

    # :call-seq:
    #    Net::POP#enable_ssl(params = {})
    #
    # Enables SSL for this instance.  Must be called before the connection is
    # established to have any effect.
    # +params[:port]+ is port to establish the SSL connection on; Defaults to 995.
    # +params+ (except :port) is passed to OpenSSL::SSLContext#set_params.
    def enable_ssl(verify_or_params = {}, certs = nil, port = nil)
      begin
        @ssl_params = verify_or_params.to_hash.dup
        @port = @ssl_params.delete(:port) || @port
      rescue NoMethodError
        @ssl_params = POP3.create_ssl_params(verify_or_params, certs)
        @port = port || @port
      end
    end

    # Disable SSL for all new instances.
    def disable_ssl
      @ssl_params = nil
    end

    # Provide human-readable stringification of class state.
    def inspect
      +"#<#{self.class} #{@address}:#{@port} open=#{@started}>"
    end

    # *WARNING*: This method causes a serious security hole.
    # Use this method only for debugging.
    #
    # Set an output stream for debugging.
    #
    # === Example
    #
    #   pop = Net::POP.new(addr, port)
    #   pop.set_debug_output $stderr
    #   pop.start(account, passwd) do |pop|
    #     ....
    #   end
    #
    def set_debug_output(arg)
      @debug_output = arg
    end

    # The address to connect to.
    attr_reader :address

    # The port number to connect to.
    def port
      return @port || (use_ssl? ? POP3.default_pop3s_port : POP3.default_pop3_port)
    end

    # Seconds to wait until a connection is opened.
    # If the POP3 object cannot open a connection within this time,
    # it raises a Net::OpenTimeout exception. The default value is 30 seconds.
    attr_accessor :open_timeout

    # Seconds to wait until reading one block (by one read(1) call).
    # If the POP3 object cannot complete a read() within this time,
    # it raises a Net::ReadTimeout exception. The default value is 60 seconds.
    attr_reader :read_timeout

    # Set the read timeout.
    def read_timeout=(sec)
      @command.socket.read_timeout = sec if @command
      @read_timeout = sec
    end

    # +true+ if the POP3 session has started.
    def started?
      @started
    end

    alias active? started?   #:nodoc: obsolete

    # Starts a POP3 session.
    #
    # When called with block, gives a POP3 object to the block and
    # closes the session after block call finishes.
    #
    # This method raises a POPAuthenticationError if authentication fails.
    def start(account, password) # :yield: pop
      raise IOError, 'POP session already started' if @started
      if block_given?
        begin
          do_start account, password
          return yield(self)
        ensure
          do_finish
        end
      else
        do_start account, password
        return self
      end
    end

    # internal method for Net::POP3.start
    def do_start(account, password) # :nodoc:
      s = Timeout.timeout(@open_timeout, Net::OpenTimeout) do
        TCPSocket.open(@address, port)
      end
      if use_ssl?
        raise 'openssl library not installed' unless defined?(OpenSSL)
        context = OpenSSL::SSL::SSLContext.new
        context.set_params(@ssl_params)
        s = OpenSSL::SSL::SSLSocket.new(s, context)
        s.hostname = @address
        s.sync_close = true
        ssl_socket_connect(s, @open_timeout)
        if context.verify_mode != OpenSSL::SSL::VERIFY_NONE
          s.post_connection_check(@address)
        end
      end
      @socket = InternetMessageIO.new(s,
                                      read_timeout: @read_timeout,
                                      debug_output: @debug_output)
      logging "POP session started: #{@address}:#{@port} (#{@apop ? 'APOP' : 'POP'})"
      on_connect
      @command = POP3Command.new(@socket)
      if apop?
        @command.apop account, password
      else
        @command.auth account, password
      end
      @started = true
    ensure
      # Authentication failed, clean up connection.
      unless @started
        s.close if s
        @socket = nil
        @command = nil
      end
    end
    private :do_start

    # Does nothing
    def on_connect # :nodoc:
    end
    private :on_connect

    # Finishes a POP3 session and closes TCP connection.
    def finish
      raise IOError, 'POP session not yet started' unless started?
      do_finish
    end

    # nil's out the:
    # - mails
    # - number counter for mails
    # - number counter for bytes
    # - quits the current command, if any
    def do_finish # :nodoc:
      @mails = nil
      @n_mails = nil
      @n_bytes = nil
      @command.quit if @command
    ensure
      @started = false
      @command = nil
      @socket.close if @socket
      @socket = nil
    end
    private :do_finish

    # Returns the current command.
    #
    # Raises IOError if there is no active socket
    def command # :nodoc:
      raise IOError, 'POP session not opened yet' \
                                      if not @socket or @socket.closed?
      @command
    end
    private :command

    #
    # POP protocol wrapper
    #

    # Returns the number of messages on the POP server.
    def n_mails
      return @n_mails if @n_mails
      @n_mails, @n_bytes = command().stat
      @n_mails
    end

    # Returns the total size in bytes of all the messages on the POP server.
    def n_bytes
      return @n_bytes if @n_bytes
      @n_mails, @n_bytes = command().stat
      @n_bytes
    end

    # Returns an array of Net::POPMail objects, representing all the
    # messages on the server.  This array is renewed when the session
    # restarts; otherwise, it is fetched from the server the first time
    # this method is called (directly or indirectly) and cached.
    #
    # This method raises a POPError if an error occurs.
    def mails
      return @mails.dup if @mails
      if n_mails() == 0
        # some popd raises error for LIST on the empty mailbox.
        @mails = []
        return []
      end

      @mails = command().list.map {|num, size|
        POPMail.new(num, size, self, command())
      }
      @mails.dup
    end

    # Yields each message to the passed-in block in turn.
    # Equivalent to:
    #
    #   pop3.mails.each do |popmail|
    #     ....
    #   end
    #
    # This method raises a POPError if an error occurs.
    def each_mail(&block)  # :yield: message
      mails().each(&block)
    end

    alias each each_mail

    # Deletes all messages on the server.
    #
    # If called with a block, yields each message in turn before deleting it.
    #
    # === Example
    #
    #     n = 1
    #     pop.delete_all do |m|
    #       File.open("inbox/#{n}") do |f|
    #         f.write m.pop
    #       end
    #       n += 1
    #     end
    #
    # This method raises a POPError if an error occurs.
    #
    def delete_all # :yield: message
      mails().each do |m|
        yield m if block_given?
        m.delete unless m.deleted?
      end
    end

    # Resets the session.  This clears all "deleted" marks from messages.
    #
    # This method raises a POPError if an error occurs.
    def reset
      command().rset
      mails().each do |m|
        m.instance_eval {
          @deleted = false
        }
      end
    end

    def set_all_uids   #:nodoc: internal use only (called from POPMail#uidl)
      uidl = command().uidl
      @mails.each {|m| m.uid = uidl[m.number] }
    end

    # debugging output for +msg+
    def logging(msg)
      @debug_output << msg + "\n" if @debug_output
    end

    private

    def option_value(options, *names)
      names.each do |name|
        return options[name] if options.key?(name)
      end
      nil
    end

  end   # class POP3

  # class aliases
  POP = POP3 # :nodoc:
  POPSession  = POP3 # :nodoc:
  POP3Session = POP3 # :nodoc:

  #
  # This class is equivalent to POP3, except that it uses APOP authentication.
  #
  class APOP < POP3
    # Always returns true.
    def apop?
      true
    end
  end

  # class aliases
  APOPSession = APOP

  #
  # This class represents a message which exists on the POP server.
  # Instances of this class are created by the POP3 class; they should
  # not be directly created by the user.
  #
  class POPMail

    def initialize(num, len, pop, cmd)   #:nodoc:
      @number = num
      @length = len
      @pop = pop
      @command = cmd
      @deleted = false
      @uid = nil
      @header_fallback = nil
      @header_limit = nil
    end

    # The sequence number of the message on the server.
    attr_reader :number

    # The length of the message in octets.
    attr_reader :length
    alias size length

    # Provide human-readable stringification of class state.
    def inspect
      +"#<#{self.class} #{@number}#{@deleted ? ' deleted' : ''}>"
    end

    # Per-message override for the RETR header fallback.  When unset, the
    # POP3 session's setting is used.
    def header_fallback
      return @header_fallback unless @header_fallback.nil?
      @pop.respond_to?(:header_fallback?) ? @pop.header_fallback? : false
    end

    def header_fallback=(enabled)
      @header_fallback = !!enabled
    end

    def header_fallback?
      header_fallback
    end

    def enable_header_fallback
      @header_fallback = true
      self
    end

    def disable_header_fallback
      @header_fallback = false
      self
    end

    # Per-message override for the header byte limit.  When unset, the POP3
    # session's setting is used.
    def header_limit
      return @header_limit unless @header_limit.nil?
      @pop.respond_to?(:header_limit) ? @pop.header_limit : nil
    end

    def header_limit=(bytes)
      @header_limit = bytes.nil? ? nil : Integer(bytes)
      raise ArgumentError, 'header limit must not be negative' if @header_limit && @header_limit < 0
      @header_limit
    end

    alias max_header_bytes header_limit
    alias max_header_bytes= header_limit=
    alias max_header_size header_limit
    alias max_header_size= header_limit=
    alias header_budget header_limit
    alias header_budget= header_limit=
    alias retr_fallback header_fallback
    alias retr_fallback? header_fallback?
    alias retr_fallback= header_fallback=
    alias retr_header_fallback header_fallback
    alias retr_header_fallback? header_fallback?
    alias retr_header_fallback= header_fallback=
    alias enable_retr_fallback enable_header_fallback
    alias disable_retr_fallback disable_header_fallback

    #
    # This method fetches the message.  If called with a block, the
    # message is yielded to the block one chunk at a time.  If called
    # without a block, the message is returned as a String.  The optional
    # +dest+ argument will be prepended to the returned String; this
    # argument is essentially obsolete.
    #
    # === Example without block
    #
    #     POP3.start('pop.example.com', 110,
    #                'YourAccount', 'YourPassword') do |pop|
    #       n = 1
    #       pop.mails.each do |popmail|
    #         File.open("inbox/#{n}", 'w') do |f|
    #           f.write popmail.pop
    #         end
    #         popmail.delete
    #         n += 1
    #       end
    #     end
    #
    # === Example with block
    #
    #     POP3.start('pop.example.com', 110,
    #                'YourAccount', 'YourPassword') do |pop|
    #       n = 1
    #       pop.mails.each do |popmail|
    #         File.open("inbox/#{n}", 'w') do |f|
    #           popmail.pop do |chunk|            ####
    #             f.write chunk
    #           end
    #         end
    #         n += 1
    #       end
    #     end
    #
    # This method raises a POPError if an error occurs.
    #
    def pop( dest = +'', &block ) # :yield: message_chunk
      if block_given?
        @command.retr(@number, &block)
        nil
      else
        @command.retr(@number) do |chunk|
          dest << chunk
        end
        dest
      end
    end

    alias all pop    #:nodoc: obsolete
    alias mail pop   #:nodoc: obsolete

    # Fetches the message header and +lines+ lines of body.
    #
    # The optional +dest+ argument is obsolete.
    #
    # This method raises a POPError if an error occurs.
    def top(lines, dest = +'')
      @command.top(@number, lines) do |chunk|
        dest << chunk
      end
      dest
    end

    # Fetches the message header.
    #
    # The optional +dest+ argument is obsolete.
    #
    # With +fallback: true+, a server that explicitly reports TOP as not
    # implemented is retried once with RETR.  Other errors are raised as-is.
    #
    # +max_bytes:+ (also +limit:+ / +budget:+) limits how much of the header is
    # retained.  Even when the header is larger, the complete response is
    # consumed and the body is discarded, leaving the connection usable.
    #
    # The returned String is extended with POPHeaderInfo metadata.
    #
    # This method raises a POPError if an error occurs.
    def header(dest = +'', **options)
      header_with_options(dest, **options)
    end

    # Same as #header, but accepts keyword options explicitly.
    def header_with_options(dest = +'', **options)
      dest, options = normalize_header_arguments(dest, options)
      fallback = header_fallback_option(options)
      limit = header_limit_option(options)

      if @command.respond_to?(:read_header)
        result = @command.read_header(@number, fallback: fallback, limit: limit)
        dest << result[:data]
        attach_header_metadata(dest, result)
      else
        legacy_header_with_fallback(dest, fallback, limit)
      end

      @last_header = dest
      dest
    end

    alias header_with_fallback header_with_options
    alias fetch_header header_with_options
    alias read_header header_with_options

    # The last String returned by #header, including POPHeaderInfo metadata.
    def last_header
      @last_header
    end

    # Marks a message for deletion on the server.  Deletion does not
    # actually occur until the end of the session; deletion may be
    # cancelled for _all_ marked messages by calling POP3#reset().
    #
    # This method raises a POPError if an error occurs.
    #
    # === Example
    #
    #     POP3.start('pop.example.com', 110,
    #                'YourAccount', 'YourPassword') do |pop|
    #       n = 1
    #       pop.mails.each do |popmail|
    #         File.open("inbox/#{n}", 'w') do |f|
    #           f.write popmail.pop
    #         end
    #         popmail.delete         ####
    #         n += 1
    #       end
    #     end
    #
    def delete
      @command.dele @number
      @deleted = true
    end

    alias delete! delete    #:nodoc: obsolete

    # True if the mail has been deleted.
    def deleted?
      @deleted
    end

    # Returns the unique-id of the message.
    # Normally the unique-id is a hash string of the message.
    #
    # This method raises a POPError if an error occurs.
    def unique_id
      return @uid if @uid
      @pop.set_all_uids
      @uid
    end

    alias uidl unique_id

    def uid=(uid)   #:nodoc: internal use only
      @uid = uid
    end

    private

    def normalize_header_arguments(dest, options)
      case dest
      when Hash
        options = dest.merge(options)
        dest = +''
      when nil
        dest = +''
      when true, false
        options = options.dup
        options[:fallback] = dest unless options.key?(:fallback)
        dest = +''
      when :retr, :retr_header
        options = options.dup
        options[:fallback] = true unless options.key?(:fallback)
        dest = +''
      when Integer
        options = options.dup
        unless options.key?(:max_bytes) || options.key?(:limit) ||
               options.key?(:header_limit) || options.key?(:budget) ||
               options.key?(:max_header_size) || options.key?(:header_budget) ||
               options.key?(:header_byte_limit)
          options[:max_bytes] = dest
        end
        dest = +''
      end
      [dest, options]
    end

    def header_fallback_option(options)
      value = if options.key?(:fallback)
                options[:fallback]
              elsif options.key?(:retr_fallback)
                options[:retr_fallback]
              elsif options.key?(:retr_header_fallback)
                options[:retr_header_fallback]
              elsif options.key?(:allow_fallback)
                options[:allow_fallback]
              elsif options.key?(:fallback_to_retr)
                options[:fallback_to_retr]
              elsif options.key?(:use_retr)
                options[:use_retr]
              elsif respond_to?(:header_fallback?)
                header_fallback?
              else
                false
              end
      value == :retr || value == :retr_header ? true : !!value
    end

    def header_limit_option(options)
      value = if options.key?(:max_bytes)
                options[:max_bytes]
              elsif options.key?(:limit)
                options[:limit]
              elsif options.key?(:header_limit)
                options[:header_limit]
              elsif options.key?(:max_header_size)
                options[:max_header_size]
              elsif options.key?(:header_budget)
                options[:header_budget]
              elsif options.key?(:header_byte_limit)
                options[:header_byte_limit]
              elsif options.key?(:budget)
                options[:budget]
              elsif respond_to?(:header_limit)
                header_limit
              end
      value = Integer(value) unless value.nil?
      raise ArgumentError, 'header limit must not be negative' if value && value < 0
      value
    end

    def attach_header_metadata(dest, result)
      dest.extend(POPHeaderInfo)
      dest.instance_variable_set(:@pop_header_bytes_read, result[:header_bytes_read])
      dest.instance_variable_set(:@pop_header_bytes_retained, result[:header_bytes_retained])
      dest.instance_variable_set(:@pop_header_limit, result[:header_limit])
      dest.instance_variable_set(:@pop_header_command, result[:header_command])
      dest.instance_variable_set(:@pop_header_complete, result[:header_complete])
      dest.instance_variable_set(:@pop_header_truncated, result[:header_truncated])
      dest.instance_variable_set(:@pop_header_connection_usable, result[:header_connection_usable])
      dest.instance_variable_set(:@pop_header_fallback, result[:header_fallback])
      dest.instance_variable_set(:@pop_body_bytes_discarded, result[:body_bytes_discarded])
      dest
    end

    def legacy_header_with_fallback(dest, fallback, limit)
      if @command.respond_to?(:top)
        begin
          full_header = +''.b
          top(0, full_header)
          retained = limit_header_bytes(full_header, limit)
          result = {
            data: retained,
            header_bytes_read: full_header.bytesize,
            header_bytes_retained: retained.bytesize,
            header_limit: limit,
            header_command: :top,
            header_complete: true,
            header_truncated: limit && full_header.bytesize > retained.bytesize,
            header_connection_usable: true,
            header_fallback: false,
            body_bytes_discarded: 0
          }
          dest << retained
          attach_header_metadata(dest, result)
          return dest
        rescue POPError => error
          raise unless fallback &&
                       POP3Command.top_not_implemented_response?(error.message) &&
                       @command.respond_to?(:retr)
        end
      elsif !fallback || !@command.respond_to?(:retr)
        raise POPError, 'TOP is not supported and RETR fallback is unavailable'
      end

      result = read_legacy_retr_header(limit)
      dest << result[:data]
      attach_header_metadata(dest, result)
      dest
    end

    def read_legacy_retr_header(limit)
      data = +''.b
      line = +''.b
      header_bytes = 0
      body_bytes = 0
      complete = false
      body = false
      terminated = false

      @command.retr(@number) do |chunk|
        chunk.each_byte do |byte|
          next if terminated
          line << byte.chr
          next unless byte == 10 && line.end_with?("\r\n")

          raw = line
          line = +''.b
          if raw == ".\r\n"
            terminated = true
            next
          end

          content = raw.delete_prefix('.')
          if body
            body_bytes += content.bytesize
          else
            header_bytes += content.bytesize
            if content == "\r\n"
              complete = true
              body = true
            end
            append_header_bytes(data, content, limit)
          end
        end
      end

      {
        data: data,
        header_bytes_read: header_bytes,
        header_bytes_retained: data.bytesize,
        header_limit: limit,
        header_command: :retr,
        header_complete: complete,
        header_truncated: limit && header_bytes > data.bytesize,
        header_connection_usable: terminated,
        header_fallback: true,
        body_bytes_discarded: body_bytes
      }
    end

    def limit_header_bytes(header, limit)
      return header if limit.nil? || header.bytesize <= limit
      header.byteslice(0, limit)
    end

    def append_header_bytes(data, bytes, limit)
      return data << bytes if limit.nil?
      room = limit - data.bytesize
      return data if room <= 0
      data << (bytes.bytesize <= room ? bytes : bytes.byteslice(0, room))
      data
    end

  end   # class POPMail


  class POP3Command   #:nodoc: internal use only

    def initialize(sock)
      @socket = sock
      @error_occurred = false
      res = check_response(critical { recv_response() })
      @apop_stamp = res.slice(/<[!-~]+@[!-~]+>/)
    end

    attr_reader :socket

    def inspect
      +"#<#{self.class} socket=#{@socket}>"
    end

    def auth(account, password)
      check_response_auth(critical {
        check_response_auth(get_response('USER %s', account))
        get_response('PASS %s', password)
      })
    end

    def apop(account, password)
      raise POPAuthenticationError, 'not APOP server; cannot login' \
                                                      unless @apop_stamp
      check_response_auth(critical {
        get_response('APOP %s %s',
                     account,
                     Digest::MD5.hexdigest(@apop_stamp + password))
      })
    end

    def list
      critical {
        getok 'LIST'
        list = []
        @socket.each_list_item do |line|
          m = /\A(\d+)[ \t]+(\d+)/.match(line) or
                  raise POPBadResponse, "bad response: #{line}"
          list.push  [m[1].to_i, m[2].to_i]
        end
        return list
      }
    end

    def stat
      res = check_response(critical { get_response('STAT') })
      m = /\A\+OK\s+(\d+)\s+(\d+)/.match(res) or
              raise POPBadResponse, "wrong response format: #{res}"
      [m[1].to_i, m[2].to_i]
    end

    def rset
      check_response(critical { get_response('RSET') })
    end

    def top(num, lines = 0, &block)
      critical {
        getok('TOP %d %d', num, lines)
        @socket.each_message_chunk(&block)
      }
    end

    def retr(num, &block)
      critical {
        getok('RETR %d', num)
        @socket.each_message_chunk(&block)
      }
    end

    # Reads only the header of a message and consumes the rest of the
    # multi-line response so another command can be issued afterwards.
    #
    # When +fallback+ is true and TOP returns an explicit "not implemented"
    # response, RETR is sent once instead.  Any other TOP error, and any RETR
    # error, is raised as-is.
    def read_header(num, fallback: false, limit: nil)
      limit = Integer(limit) unless limit.nil?
      raise ArgumentError, 'header limit must not be negative' if limit && limit < 0

      critical {
        @socket.writeline validate_line("TOP #{num} 0")
        res = recv_response()
        if /\A\+OK/i =~ res
          read_header_lines(:top, limit: limit, fallback: false)
        elsif fallback && self.class.top_not_implemented_response?(res)
          @socket.writeline validate_line("RETR #{num}")
          retr_res = recv_response()
          check_response(retr_res)
          read_header_lines(:retr, limit: limit, fallback: true)
        else
          raise POPError, res
        end
      }
    end

    # True only for an explicit "TOP is not implemented" style -ERR reply.
    def self.top_not_implemented_response?(response)
      return false unless /\A-ERR/i =~ response
      /not\s+implemented|unimplemented|not\s+supported|not\s+recognized|unsupported|unknown\s+command|unrecognized\s+command|command\s+not\s+recognized|command\s+unrecognized|invalid\s+command|\bTOP\b.*(?:not\s+available|disabled|no\s+support)/i.match?(response)
    end

    def dele(num)
      check_response(critical { get_response('DELE %d', num) })
    end

    def uidl(num = nil)
      if num
        res = check_response(critical { get_response('UIDL %d', num) })
        return res.split(/ /)[1]
      else
        critical {
          getok('UIDL')
          table = {}
          @socket.each_list_item do |line|
            num, uid = line.split(' ')
            table[num.to_i] = uid
          end
          return table
        }
      end
    end

    def quit
      check_response(critical { get_response('QUIT') })
    end

    private

    def getok(fmt, *fargs)
      @socket.writeline validate_line(sprintf(fmt, *fargs))
      check_response(recv_response())
    end

    def get_response(fmt, *fargs)
      @socket.writeline validate_line(sprintf(fmt, *fargs))
      recv_response()
    end

    def validate_line(line)
      if /[\r\n]/.match?(line)
        raise ArgumentError, "POP3 command cannot include CR/LF"
      end
      line
    end

    def recv_response
      @socket.readline
    end

    def check_response(res)
      raise POPError, res unless /\A\+OK/i =~ res
      res
    end

    def check_response_auth(res)
      raise POPAuthenticationError, res unless /\A\+OK/i =~ res
      res
    end

    def read_header_lines(command, limit:, fallback:)
      data = +''.b
      header_bytes = 0
      body_bytes = 0
      complete = false
      in_body = false

      loop do
        raw_line = @socket.readuntil("\n")
        break if raw_line == ".\r\n" || raw_line == ".\n"

        line = raw_line.delete_prefix('.')
        if in_body
          body_bytes += line.bytesize
          next
        end

        header_bytes += line.bytesize
        if line == "\r\n" || line == "\n"
          complete = true
          in_body = true
        end
        append_limited(data, line, limit)
      end

      {
        data: data,
        header_bytes_read: header_bytes,
        header_bytes_retained: data.bytesize,
        header_limit: limit,
        header_command: command,
        header_complete: complete,
        header_truncated: !!limit && header_bytes > data.bytesize,
        header_connection_usable: true,
        header_fallback: fallback,
        body_bytes_discarded: body_bytes
      }
    end

    def append_limited(data, bytes, limit)
      return data << bytes if limit.nil?
      room = limit - data.bytesize
      return data if room <= 0
      data << (bytes.bytesize <= room ? bytes : bytes.byteslice(0, room))
      data
    end

    def critical
      return '+OK dummy ok response' if @error_occurred
      begin
        return yield()
      rescue Exception
        @error_occurred = true
        raise
      end
    end

  end   # class POP3Command

end   # module Net
