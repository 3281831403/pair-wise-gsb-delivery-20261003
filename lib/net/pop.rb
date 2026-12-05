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
                   isapop = false, &block)   # :yield: pop
      new(address, port, isapop).start(account, password, &block)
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
    def initialize(addr, port = nil, isapop = false)
      @address = addr
      @ssl_params = POP3.ssl_params
      @port = port
      @apop = isapop

      @command = nil
      @socket = nil
      @started = false
      @open_timeout = 30
      @read_timeout = 60
      @debug_output = nil

      @mails = nil
      @n_mails = nil
      @n_bytes = nil

      # Versioned, recomputable session observations (see MailboxSnapshot).
      # The legacy @mails/@n_mails/@n_bytes caches above keep their
      # first-read semantics and are never refreshed by the observation
      # layer; these state arrays only back the new view.
      @observations = []
      @observation_seq = 0
      @message_versions = {}
      @deletion_marks = {}
      @session_events = []
      @event_cursor = 0
      @session_generation = 0
      @observation_clock = nil
    end

    # A callable returning the current time used to stamp observations.
    # Defaults to Time.now; tests inject a deterministic clock.
    attr_accessor :observation_clock

    # Does this instance use APOP authentication?
    def apop?
      @apop
    end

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
      @session_generation += 1
      @deletion_marks = {}
      @session_events = []
      @event_cursor = 0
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
      trace = @command.respond_to?(:trace) ? @command.trace : nil
      entry = trace&.last
      rset_confirmed = !entry.nil? && entry[:command] == 'RSET' && entry[:ok]
      # Only clear the observation ledger when a real RSET exchange was
      # observed.  When the command critical section is latched after an
      # earlier error it returns a dummy +OK without sending anything, in
      # which case the marks must not be reported as restored.
      @deletion_marks.clear if rset_confirmed
      @session_events << {
        type: :rset,
        at: observation_now,
        confirmed: rset_confirmed,
        command_seq: entry&.fetch(:seq, nil)
      }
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

    #
    # Session mailbox observation
    #
    # The legacy +mails+, +n_mails+ and +n_bytes+ accessors cache the first
    # read of a session and keep serving that batch.  The methods below add
    # a separate, versioned observation path: every call to {#observe} reads
    # a fresh STAT/LIST pair, stamps when the values were read, labels the
    # message-set version they correspond to, and merges the session's
    # DELE/RSET ledger so pending-deletion items stay visible.  Snapshots
    # are retained as independent read batches and can be shown side by
    # side; a fresh STAT is never silently spliced onto an old LIST.

    # Returns every {MailboxSnapshot} taken in this session, in read order.
    def observations
      @observations.dup
    end

    # Returns the DELE/RSET events recorded by the observation layer.
    def session_events
      @session_events.dup
    end

    # Returns the most recent {MailboxSnapshot}, or +nil+ before the first
    # observation.
    def last_observation
      @observations.last
    end

    # Observes the mailbox afresh and returns a recomputable
    # {MailboxSnapshot}.
    #
    # The snapshot records the read time (+read_at+), the monotonic
    # +message_version+ of the message-set content, the protocol double's
    # +server_revision+ when the socket exposes one, the raw STAT/LIST
    # replies, the merged message rows (active plus pending-deletion), the
    # +:consistent+/+:mismatch+ status and the command trace for this batch.
    #
    # +read_at+ may be supplied explicitly (useful with deterministic
    # clocks in tests); otherwise {#observation_clock} is called when set
    # and Time.now is used.
    def observe(read_at = nil)
      raise IOError, 'POP session not opened yet' if !@socket || @socket.closed?
      cmd = command()
      now = read_at || (@observation_clock && @observation_clock.call) || Time.now

      trace_start = cmd.trace.size
      stat = cmd.stat
      list_rows = cmd.list
      trace_entries = cmd.trace[trace_start..] || []

      new_events = @session_events[@event_cursor..] || []
      @event_cursor = @session_events.size
      previous = @observations.last
      server_revision = @socket.respond_to?(:mailbox_revision) ? @socket.mailbox_revision : nil
      session_generation = @session_generation.zero? ? 1 : @session_generation

      snapshot = MailboxSnapshot.build(
        sequence: @observation_seq + 1,
        session_generation: session_generation,
        read_at: now,
        version_for_key: ->(key) { @message_versions[key] ||= @message_versions.size + 1 },
        server_revision: server_revision,
        stat: stat,
        list_rows: list_rows,
        marks: @deletion_marks,
        events: new_events,
        command_trace: trace_entries,
        previous_sequence: previous&.sequence
      )
      @observation_seq += 1
      @observations << snapshot
      snapshot
    end

    alias snapshot observe
    alias mailbox_snapshot observe

    # Side-by-side summary rows for every observation in this session.
    def observation_table
      MailboxSnapshot.table(@observations)
    end

    # Human-readable side-by-side report of all observations.  Each column
    # group stays tied to its own read batch and version.
    def format_observations
      MailboxSnapshot.render_table(@observations)
    end

    # Change records between consecutive observations, explaining e.g. why
    # the active count recovered after a confirmed RSET.
    def compare_observations
      @observations.each_cons(2).map { |previous, current| current.changes_from(previous) }
    end

    # Records a DELE exchange performed through {POPMail#delete}.  The mark
    # is only treated as confirmed when the command trace shows the actual
    # +DELE <number>+ exchange with a +OK+ reply; the critical-section dummy
    # response after an earlier failure leaves no trace and is recorded as
    # unconfirmed.
    def record_deletion_mark(mail) # :nodoc:
      trace = @command.respond_to?(:trace) ? @command.trace : nil
      entry = trace&.last
      confirmed = !entry.nil? && entry[:command] == "DELE #{mail.number}" && entry[:ok]
      at = observation_now
      @deletion_marks[mail.number] = {
        number: mail.number,
        bytes: mail.length,
        marked_at: at,
        command_seq: entry&.fetch(:seq, nil),
        confirmed: confirmed
      }
      @session_events << {
        type: :dele,
        number: mail.number,
        at: at,
        confirmed: confirmed,
        command_seq: entry&.fetch(:seq, nil)
      }
    end

    private

    def observation_now
      @observation_clock && @observation_clock.call || Time.now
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
    # This method raises a POPError if an error occurs.
    def header(dest = +'')
      top(0, dest)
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
      @pop.record_deletion_mark(self) if @pop.respond_to?(:record_deletion_mark)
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

  end   # class POPMail


  #
  # A recomputable, versioned observation of a POP3 mailbox for the current
  # session.
  #
  # A snapshot is built from one fresh STAT/LIST read batch plus the
  # session's DELE/RSET ledger.  The raw STAT tuple and LIST rows are kept
  # verbatim and every total is derived from the merged {Message} rows, so
  # the result can be recomputed independently from {#to_h}.  When the STAT
  # counts/bytes disagree with the LIST rows the snapshot is marked
  # +:mismatch+ with explicit {#discrepancies}; the two responses are never
  # silently combined into a reconciled-looking table.
  #
  # Snapshots are immutable value records; {Net::POP3#observe} appends each
  # one to {Net::POP3#observations} and {render_table} lays them out side by
  # side without merging generations.
  #
  class MailboxSnapshot

    # One message row in a snapshot.
    class Message
      # Present in the fresh server LIST, i.e. part of the server's active
      # mailbox view.
      ACTIVE = :active

      # Absent from the fresh server LIST because this session marked it for
      # deletion; the mark is still pending commit (QUIT) or was not cleared
      # by a confirmed RSET.
      PENDING_DELETION = :pending_deletion

      attr_reader :number, :bytes, :state, :provenance, :mark_confirmed, :uid

      def initialize(number:, bytes:, state:, provenance: :server_list,
                     mark_confirmed: true, uid: nil, marked: false)
        @number = number.to_i
        @bytes = bytes.to_i
        @state = state
        @provenance = provenance
        @mark_confirmed = mark_confirmed
        @uid = uid
        @marked = marked
      end

      def active?
        @state == ACTIVE
      end

      def pending_deletion?
        @state == PENDING_DELETION
      end

      # A pending-deletion row is the item carrying the session's delete
      # mark, so this mirrors Net::POPMail#deleted?.
      def deleted?
        pending_deletion?
      end

      def marked?
        @marked || pending_deletion?
      end

      def to_h
        {
          number: @number,
          bytes: @bytes,
          state: @state.to_s,
          active: active?,
          pending_deletion: pending_deletion?,
          marked: marked?,
          mark_confirmed: @mark_confirmed,
          provenance: @provenance.to_s,
          uid: @uid
        }
      end
    end

    CONSISTENT = :consistent
    MISMATCH = :mismatch

    attr_reader :sequence,
                :session_generation,
                :read_at,
                :message_version,
                :message_key,
                :fingerprint,
                :server_revision,
                :status,
                :discrepancies,
                :warnings,
                :stat_count,
                :stat_bytes,
                :list_rows,
                :messages,
                :command_trace,
                :events,
                :previous_sequence

    def initialize(sequence:, session_generation:, read_at:, message_version:,
                   message_key:, fingerprint:, server_revision:,
                   stat_count:, stat_bytes:, list_rows:, messages:,
                   discrepancies:, warnings:, command_trace:, events:,
                   previous_sequence:)
      @sequence = sequence
      @session_generation = session_generation
      @read_at = read_at
      @message_version = message_version
      @message_key = message_key
      @fingerprint = fingerprint
      @server_revision = server_revision
      @stat_count = stat_count
      @stat_bytes = stat_bytes
      @list_rows = list_rows
      @messages = messages
      @discrepancies = discrepancies
      @warnings = warnings
      @command_trace = command_trace
      @events = events
      @previous_sequence = previous_sequence
      @status = discrepancies.empty? ? CONSISTENT : MISMATCH
    end

    def consistent?
      @status == CONSISTENT
    end

    def mismatch?
      @status == MISMATCH
    end

    def active_messages
      @messages.select(&:active?)
    end

    def pending_messages
      @messages.select(&:pending_deletion?)
    end

    def active_count
      active_messages.size
    end

    def active_bytes
      sum_bytes(active_messages)
    end

    def pending_count
      pending_messages.size
    end

    def pending_bytes
      sum_bytes(pending_messages)
    end

    # All rows the session knows about: active server entries plus
    # pending-deletion items still held by this session.
    def total_count
      @messages.size
    end

    def total_bytes
      sum_bytes(@messages)
    end

    # Finds a row by message sequence number (1-based POP number).
    def message(number)
      @messages.find { |row| row.number == number.to_i }
    end
    alias [] message

    # JSON-friendly, fully recomputable representation: raw STAT/LIST inputs,
    # derived totals and every merged row are all present.
    def to_h
      {
        sequence: @sequence,
        session_generation: @session_generation,
        read_at: iso_time(@read_at),
        message_version: @message_version,
        message_key: @message_key,
        fingerprint: @fingerprint,
        server_revision: @server_revision,
        status: @status.to_s,
        discrepancies: @discrepancies,
        warnings: @warnings,
        stat: { count: @stat_count, bytes: @stat_bytes },
        list: @list_rows.map { |number, bytes| { number: number, bytes: bytes } },
        totals: {
          active_count: active_count,
          active_bytes: active_bytes,
          pending_deletion_count: pending_count,
          pending_deletion_bytes: pending_bytes,
          total_count: total_count,
          total_bytes: total_bytes
        },
        messages: @messages.map(&:to_h),
        command_trace: @command_trace,
        events: @events.map do |event|
          event.merge(at: event[:at].respond_to?(:utc) ? iso_time(event[:at]) : event[:at])
        end,
        previous_sequence: @previous_sequence
      }
    end

    # One side-by-side summary row for this observation.
    def row
      {
        sequence: @sequence,
        read_at: iso_time(@read_at),
        message_version: @message_version,
        server_revision: @server_revision,
        status: @status.to_s,
        active_count: active_count,
        active_bytes: active_bytes,
        pending_count: pending_count,
        pending_bytes: pending_bytes,
        total_count: total_count,
        total_bytes: total_bytes,
        note: note
      }
    end

    def note
      if mismatch?
        'STAT/LIST mismatch: ' + @discrepancies.map { |d| d[:code] }.join(',')
      elsif pending_count.positive?
        "#{pending_count} message(s) pending deletion"
      elsif @events.any? { |event| event[:type] == :rset && event[:confirmed] }
        'RSET cleared deletion marks; server view restored'
      else
        'server active view'
      end
    end

    # Explains the change from +previous+ to this snapshot, including which
    # numbers moved between the active and pending-deletion sets and the
    # session event that caused it.
    def changes_from(previous)
      return nil unless previous
      before_pending = previous.pending_messages.map(&:number)
      after_pending = pending_messages.map(&:number)
      {
        from_sequence: previous.sequence,
        to_sequence: @sequence,
        read_at: iso_time(@read_at),
        active_count: { before: previous.active_count, after: active_count },
        active_bytes: { before: previous.active_bytes, after: active_bytes },
        pending_count: { before: previous.pending_count, after: pending_count },
        pending_bytes: { before: previous.pending_bytes, after: pending_bytes },
        active_numbers_before: previous.active_messages.map(&:number),
        active_numbers_after: active_messages.map(&:number),
        newly_pending_numbers: after_pending - before_pending,
        restored_numbers: before_pending - after_pending,
        reason: reason_from_events
      }
    end

    # Summary rows for many snapshots, suitable for side-by-side display.
    def self.table(snapshots)
      snapshots.map(&:row)
    end

    # Renders snapshots as an aligned ASCII table.  Rows are never merged:
    # each line is one read batch with its own timestamp and version.
    def self.render_table(snapshots)
      return 'No mailbox observations yet.' if snapshots.empty?
      headers = %w[seq read_at ver rev status active bytes pending pbytes note]
      cell_sets = snapshots.map do |snapshot|
        [
          snapshot.sequence.to_s,
          iso_time(snapshot.read_at),
          snapshot.message_version.to_s,
          snapshot.server_revision.nil? ? '-' : snapshot.server_revision.to_s,
          snapshot.status.to_s,
          snapshot.active_count.to_s,
          snapshot.active_bytes.to_s,
          snapshot.pending_count.to_s,
          snapshot.pending_bytes.to_s,
          snapshot.note
        ]
      end
      widths = headers.each_with_index.map do |header, index|
        [header.length, *cell_sets.map { |cells| cells[index].length }].max
      end
      render_line = lambda do |cells|
        cells.each_with_index.map { |cell, index| cell.ljust(widths[index]) }.join('  ').rstrip
      end
      separator = widths.map { |width| '-' * width }.join('  ')
      [render_line.call(headers), separator, *cell_sets.map { |cells| render_line.call(cells) }].join("\n")
    end

    # Recomputes active/pending totals from plain row data.  This is the
    # pure function a caller can use to cross-check a snapshot.
    def self.recompute_totals(messages)
      rows = messages.map do |number, bytes, state|
        { number: number.to_i, bytes: bytes.to_i, state: state.to_s }
      end
      active = rows.select { |row| row[:state] == Message::ACTIVE.to_s }
      pending = rows.select { |row| row[:state] == Message::PENDING_DELETION.to_s }
      {
        active_count: active.size,
        active_bytes: active.sum(0) { |row| row[:bytes] },
        pending_deletion_count: pending.size,
        pending_deletion_bytes: pending.sum(0) { |row| row[:bytes] },
        total_count: rows.size,
        total_bytes: rows.sum(0) { |row| row[:bytes] }
      }
    end

    # Builds a snapshot from raw STAT/LIST replies and the session mark
    # ledger.  All merge and consistency rules live here, making the result
    # reproducible from the inputs recorded in {#to_h}.
    def self.build(sequence:, session_generation:, read_at:, version_for_key:,
                    server_revision:, stat:, list_rows:, marks:, events:,
                    command_trace:, previous_sequence:)
      stat_count, stat_bytes = stat
      key = canonical_key(stat_count, stat_bytes, list_rows)
      message_version = version_for_key.call(key)
      fingerprint = Digest::MD5.hexdigest(key)[0, 12]

      discrepancies = []
      if stat_count != list_rows.size
        discrepancies << {
          code: 'stat_count_mismatch',
          stat_count: stat_count,
          list_count: list_rows.size
        }
      end
      list_bytes = list_rows.sum(0) { |_number, size| size }
      if stat_bytes != list_bytes
        discrepancies << {
          code: 'stat_bytes_mismatch',
          stat_bytes: stat_bytes,
          list_bytes: list_bytes
        }
      end

      warnings = []
      messages = []
      listed_numbers = {}
      list_rows.each do |number, size|
        listed_numbers[number] = true
        mark = marks[number]
        if mark
          warnings << { code: 'marked_still_listed', number: number }
          messages << Message.new(
            number: number, bytes: size, state: Message::ACTIVE,
            provenance: :server_list, mark_confirmed: mark[:confirmed], marked: true
          )
        else
          messages << Message.new(
            number: number, bytes: size, state: Message::ACTIVE, provenance: :server_list
          )
        end
      end

      marks.each do |number, mark|
        next if listed_numbers.key?(number)
        unless mark[:confirmed]
          warnings << { code: 'deletion_without_confirmed_reply', number: number }
        end
        messages << Message.new(
          number: number,
          bytes: mark[:bytes],
          state: Message::PENDING_DELETION,
          provenance: :session_deletion_ledger,
          mark_confirmed: mark[:confirmed]
        )
      end
      messages.sort_by!(&:number)

      new(
        sequence: sequence,
        session_generation: session_generation,
        read_at: read_at,
        message_version: message_version,
        message_key: key,
        fingerprint: fingerprint,
        server_revision: server_revision,
        stat_count: stat_count,
        stat_bytes: stat_bytes,
        list_rows: list_rows.map { |number, size| [number.to_i, size.to_i] },
        messages: messages,
        discrepancies: discrepancies,
        warnings: warnings,
        command_trace: command_trace,
        events: events,
        previous_sequence: previous_sequence
      )
    end

    def self.canonical_key(stat_count, stat_bytes, list_rows)
      entries = list_rows.map { |number, size| "#{number}:#{size}" }.join(',')
      "STAT #{stat_count} #{stat_bytes}|LIST #{entries}"
    end

    def self.iso_time(time)
      return time.to_s unless time.respond_to?(:utc)
      time.utc.strftime('%Y-%m-%dT%H:%M:%S.%L') + 'Z'
    end

    private

    def sum_bytes(rows)
      rows.sum(0) { |row| row.bytes }
    end

    def iso_time(time)
      self.class.iso_time(time)
    end

    def reason_from_events
      if @events.any? { |event| event[:type] == :rset && event[:confirmed] }
        :rset_cleared_deletion_marks
      elsif @events.any? { |event| event[:type] == :dele }
        :dele_marked_messages
      else
        :fresh_server_observation
      end
    end
  end


  class POP3Command   #:nodoc: internal use only

    def initialize(sock)
      @socket = sock
      @error_occurred = false
      @trace = []
      res = check_response(critical { recv_response() })
      @apop_stamp = res.slice(/<[!-~]+@[!-~]+>/)
    end

    attr_reader :socket, :trace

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
      line = validate_line(sprintf(fmt, *fargs))
      @socket.writeline line
      res = check_response(recv_response())
      record_exchange(line, res)
      res
    end

    def get_response(fmt, *fargs)
      line = validate_line(sprintf(fmt, *fargs))
      @socket.writeline line
      res = recv_response()
      record_exchange(line, res)
      res
    end

    # Records one real command/response exchange.  Exchanges served by the
    # critical-section dummy response after an earlier failure never reach
    # this method, so the trace doubles as proof that a command was actually
    # written and answered.
    def record_exchange(command, response) # :nodoc:
      @trace << {
        seq: @trace.size + 1,
        command: command,
        response: response.to_s,
        ok: /\A\+OK/i.match?(response.to_s)
      }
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
