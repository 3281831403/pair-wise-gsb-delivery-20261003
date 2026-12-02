# frozen_string_literal: true
#
# = net/ftp.rb - FTP Client Library
#
# Written by Shugo Maeda <shugo@ruby-lang.org>.
#
# Documentation by Gavin Sinclair, sourced from "Programming Ruby" (Hunt/Thomas)
# and "Ruby In a Nutshell" (Matsumoto), used with permission.
#
# This library is distributed under the terms of the Ruby license.
# You can freely distribute/modify this library.
#
# It is included in the Ruby standard library.
#
# See the Net::FTP class for an overview.
#

require "socket"
require "monitor"
require "net/protocol"
require "time"
begin
  require "openssl"
rescue LoadError
end

module Net

  # :stopdoc:
  class FTPError < StandardError; end
  class FTPReplyError < FTPError; end
  class FTPTempError < FTPError; end
  class FTPPermError < FTPError; end
  class FTPProtoError < FTPError; end
  class FTPConnectionError < FTPError; end
  # :startdoc:

  #
  # This class implements the File Transfer Protocol.  If you have used a
  # command-line FTP program, and are familiar with the commands, you will be
  # able to use this class easily.  Some extra features are included to take
  # advantage of Ruby's style and strengths.
  #
  # == Example
  #
  #   require 'net/ftp'
  #
  # === Example 1
  #
  #   ftp = Net::FTP.new('example.com')
  #   ftp.login
  #   files = ftp.chdir('pub/lang/ruby/contrib')
  #   files = ftp.list('n*')
  #   ftp.getbinaryfile('nif.rb-0.91.gz', 'nif.gz', 1024)
  #   ftp.close
  #
  # === Example 2
  #
  #   Net::FTP.open('example.com') do |ftp|
  #     ftp.login
  #     files = ftp.chdir('pub/lang/ruby/contrib')
  #     files = ftp.list('n*')
  #     ftp.getbinaryfile('nif.rb-0.91.gz', 'nif.gz', 1024)
  #   end
  #
  # == Major Methods
  #
  # The following are the methods most likely to be useful to users:
  # - FTP.open
  # - #getbinaryfile
  # - #gettextfile
  # - #putbinaryfile
  # - #puttextfile
  # - #chdir
  # - #nlst
  # - #size
  # - #rename
  # - #delete
  #
  # == Mainframe User Support
  # - #literal
  # - #quote
  #
  class FTP < Protocol
    include MonitorMixin
    if defined?(OpenSSL::SSL)
      include OpenSSL
      include SSL
    end

    # :stopdoc:
    VERSION = "0.3.9"
    FTP_PORT = 21
    CRLF = "\r\n"
    DEFAULT_BLOCKSIZE = BufferedIO::BUFSIZE
    @@default_passive = true
    # :startdoc:

    # When +true+, transfers are performed in binary mode.  Default: +true+.
    attr_reader :binary

    # When +true+, the connection is in passive mode.  Default: +true+.
    attr_accessor :passive

    # When +true+, use the IP address in PASV responses.  Otherwise, it uses
    # the same IP address for the control connection.  Default: +false+.
    attr_accessor :use_pasv_ip

    # When +true+, all traffic to and from the server is written
    # to +$stdout+.  Default: +false+.
    attr_accessor :debug_mode

    # Sets or retrieves the output stream for debugging.
    # Output stream will be used only when +debug_mode+ is set to true.
    # The default value is +$stdout+.
    attr_accessor :debug_output

    # Sets or retrieves the +resume+ status, which decides whether incomplete
    # transfers are resumed or restarted.  Default: +false+.
    attr_accessor :resume

    # Number of seconds to wait for the connection to open. Any number
    # may be used, including Floats for fractional seconds. If the FTP
    # object cannot open a connection in this many seconds, it raises a
    # Net::OpenTimeout exception. The default value is +nil+.
    attr_accessor :open_timeout

    # Number of seconds to wait for the TLS handshake. Any number
    # may be used, including Floats for fractional seconds. If the FTP
    # object cannot complete the TLS handshake in this many seconds, it
    # raises a Net::OpenTimeout exception. The default value is +nil+.
    # If +ssl_handshake_timeout+ is +nil+, +open_timeout+ is used instead.
    attr_accessor :ssl_handshake_timeout

    # Number of seconds to wait for one block to be read (via one read(2)
    # call). Any number may be used, including Floats for fractional
    # seconds. If the FTP object cannot read data in this many seconds,
    # it raises a Timeout::Error exception. The default value is 60 seconds.
    attr_reader :read_timeout

    # Setter for the read_timeout attribute.
    def read_timeout=(sec)
      @sock.read_timeout = sec
      @read_timeout = sec
    end

    # The server's welcome message.
    attr_reader :welcome

    # The server's last response code.
    attr_reader :last_response_code
    alias lastresp last_response_code

    # The server's last response.
    attr_reader :last_response

    # When +true+, connections are in passive mode per default.
    # Default: +true+.
    def self.default_passive=(value)
      @@default_passive = value
    end

    # When +true+, connections are in passive mode per default.
    # Default: +true+.
    def self.default_passive
      @@default_passive
    end

    #
    # A synonym for <tt>FTP.new</tt>, but with a mandatory host parameter.
    #
    # If a block is given, it is passed the +FTP+ object, which will be closed
    # when the block finishes, or when an exception is raised.
    #
    def FTP.open(host, *args)
      if block_given?
        ftp = new(host, *args)
        begin
          yield ftp
        ensure
          ftp.close
        end
      else
        new(host, *args)
      end
    end

    # :call-seq:
    #    Net::FTP.new(host = nil, options = {})
    #
    # Creates and returns a new +FTP+ object. If a +host+ is given, a connection
    # is made.
    #
    # +options+ is an option hash, each key of which is a symbol.
    #
    # The available options are:
    #
    # port::      Port number (default value is 21)
    # ssl::       If +options+[:ssl] is true, then an attempt will be made
    #             to use SSL (now TLS) to connect to the server.  For this
    #             to work OpenSSL [OSSL] and the Ruby OpenSSL [RSSL]
    #             extensions need to be installed.  If +options+[:ssl] is a
    #             hash, it's passed to OpenSSL::SSL::SSLContext#set_params
    #             as parameters.
    # private_data_connection::  If true, TLS is used for data connections.
    #                            Default: +true+ when +options+[:ssl] is true.
    # implicit_ftps::  If true, TLS is established on initial connection.
    #                  Default: +false+
    # username::  Username for login.  If +options+[:username] is the string
    #             "anonymous" and the +options+[:password] is +nil+,
    #             "anonymous@" is used as a password.
    # password::  Password for login.
    # account::   Account information for ACCT.
    # passive::   When +true+, the connection is in passive mode. Default:
    #             +true+.
    # open_timeout::  Number of seconds to wait for the connection to open.
    #                 See Net::FTP#open_timeout for details.  Default: +nil+.
    # read_timeout::  Number of seconds to wait for one block to be read.
    #                 See Net::FTP#read_timeout for details.  Default: +60+.
    # ssl_handshake_timeout::  Number of seconds to wait for the TLS
    #                          handshake.
    #                          See Net::FTP#ssl_handshake_timeout for
    #                          details.  Default: +nil+.
    # use_pasv_ip::  When +true+, use the IP address in PASV responses.
    #                Otherwise, it uses the same IP address for the control
    #                connection.  Default: +false+.
    # debug_mode::  When +true+, all traffic to and from the server is
    #               written to +$stdout+.  Default: +false+.
    #
    def initialize(host = nil, user_or_options = {}, passwd = nil, acct = nil)
      super()
      begin
        options = user_or_options.to_hash
      rescue NoMethodError
        # for backward compatibility
        options = {}
        options[:username] = user_or_options
        options[:password] = passwd
        options[:account] = acct
      end
      @host = nil
      if options[:ssl]
        unless defined?(OpenSSL::SSL)
          raise "SSL extension not installed"
        end
        ssl_params = options[:ssl] == true ? {} : options[:ssl]
        @ssl_context = SSLContext.new
        @ssl_context.set_params(ssl_params)
        if defined?(VerifyCallbackProc)
          @ssl_context.verify_callback = VerifyCallbackProc
        end

        # jruby-openssl does not support session caching
        unless RUBY_ENGINE == "jruby"
          @ssl_context.session_cache_mode =
            OpenSSL::SSL::SSLContext::SESSION_CACHE_CLIENT |
            OpenSSL::SSL::SSLContext::SESSION_CACHE_NO_INTERNAL_STORE
          @ssl_context.session_new_cb = proc {|sock, sess| @ssl_session = sess }
        end

        @ssl_session = nil
        if options[:private_data_connection].nil?
          @private_data_connection = true
        else
          @private_data_connection = options[:private_data_connection]
        end
        if options[:implicit_ftps].nil?
          @implicit_ftps = false
        else
          @implicit_ftps = options[:implicit_ftps]
        end
      else
        @ssl_context = nil
        if options[:private_data_connection]
          raise ArgumentError,
            "private_data_connection can be set to true only when ssl is enabled"
        end
        @private_data_connection = false
        if options[:implicit_ftps]
          raise ArgumentError,
                "implicit_ftps can be set to true only when ssl is enabled"
        end
        @implicit_ftps = false
      end
      @binary = true
      if options[:passive].nil?
        @passive = @@default_passive
      else
        @passive = options[:passive]
      end
      if options[:debug_mode].nil?
        @debug_mode = false
      else
        @debug_mode = options[:debug_mode]
      end
      @debug_output = $stdout
      @resume = false
      @time_facts = {}
      @bare_sock = @sock = NullSocket.new
      @logged_in = false
      @open_timeout = options[:open_timeout]
      @ssl_handshake_timeout = options[:ssl_handshake_timeout]
      @read_timeout = options[:read_timeout] || 60
      @use_pasv_ip = options[:use_pasv_ip] || false
      if host
        connect(host, options[:port] || FTP_PORT)
        if options[:username]
          login(options[:username], options[:password], options[:account])
        end
      end
    end

    # A setter to toggle transfers in binary mode.
    # +newmode+ is either +true+ or +false+
    def binary=(newmode)
      if newmode != @binary
        @binary = newmode
        send_type_command if @logged_in
      end
    end

    # Sends a command to destination host, with the current binary sendmode
    # type.
    #
    # If binary mode is +true+, then "TYPE I" (image) is sent, otherwise "TYPE
    # A" (ascii) is sent.
    def send_type_command # :nodoc:
      if @binary
        voidcmd("TYPE I")
      else
        voidcmd("TYPE A")
      end
    end
    private :send_type_command

    # Toggles transfers in binary mode and yields to a block.
    # This preserves your current binary send mode, but allows a temporary
    # transaction with binary sendmode of +newmode+.
    #
    # +newmode+ is either +true+ or +false+
    def with_binary(newmode) # :nodoc:
      oldmode = binary
      self.binary = newmode
      begin
        yield
      ensure
        self.binary = oldmode
      end
    end
    private :with_binary

    # Obsolete
    def return_code # :nodoc:
      warn("Net::FTP#return_code is obsolete and do nothing", uplevel: 1)
      return "\n"
    end

    # Obsolete
    def return_code=(s) # :nodoc:
      warn("Net::FTP#return_code= is obsolete and do nothing", uplevel: 1)
    end

    # Constructs a socket with +host+ and +port+.
    #
    # If SOCKSSocket is defined and the environment (ENV) defines
    # SOCKS_SERVER, then a SOCKSSocket is returned, else a Socket is
    # returned.
    def open_socket(host, port) # :nodoc:
      return Timeout.timeout(@open_timeout, OpenTimeout) {
        if defined? SOCKSSocket and ENV["SOCKS_SERVER"]
          @passive = true
          SOCKSSocket.open(host, port)
        else
          Socket.tcp(host, port)
        end
      }
    end
    private :open_socket

    def start_tls_session(sock)
      ssl_sock = SSLSocket.new(sock, @ssl_context)
      ssl_sock.sync_close = true
      ssl_sock.hostname = @host if ssl_sock.respond_to? :hostname=
      if @ssl_session &&
          Process.clock_gettime(Process::CLOCK_REALTIME) < @ssl_session.time.to_f + @ssl_session.timeout
        # ProFTPD returns 425 for data connections if session is not reused.
        ssl_sock.session = @ssl_session
      end
      ssl_socket_connect(ssl_sock, @ssl_handshake_timeout || @open_timeout)
      if @ssl_context.verify_mode != VERIFY_NONE
        ssl_sock.post_connection_check(@host)
      end
      return ssl_sock
    end
    private :start_tls_session

    #
    # Establishes an FTP connection to host, optionally overriding the default
    # port. If the environment variable +SOCKS_SERVER+ is set, sets up the
    # connection through a SOCKS proxy. Raises an exception (typically
    # <tt>Errno::ECONNREFUSED</tt>) if the connection cannot be established.
    #
    def connect(host, port = FTP_PORT)
      debug_print "connect: #{host}:#{port}"
      synchronize do
        @time_facts = {}
        @host = host
        @bare_sock = open_socket(host, port)
        if @ssl_context
          begin
            unless @implicit_ftps
              set_socket(BufferedSocket.new(@bare_sock, read_timeout: @read_timeout))
              voidcmd("AUTH TLS")
            end
            set_socket(BufferedSSLSocket.new(start_tls_session(@bare_sock), read_timeout: @read_timeout), @implicit_ftps)
            if @private_data_connection
              voidcmd("PBSZ 0")
              voidcmd("PROT P")
            end
          rescue OpenSSL::SSL::SSLError, OpenTimeout
            @sock.close
            raise
          end
        else
          set_socket(BufferedSocket.new(@bare_sock, read_timeout: @read_timeout))
        end
      end
    end

    #
    # Set the socket used to connect to the FTP server.
    #
    # May raise FTPReplyError if +get_greeting+ is false.
    def set_socket(sock, get_greeting = true)
      synchronize do
        @sock = sock
        if get_greeting
          voidresp
        end
      end
    end

    # If string +s+ includes the PASS command (password), then the contents of
    # the password are cleaned from the string using "*"
    def sanitize(s) # :nodoc:
      if s =~ /^PASS /i
        return s[0, 5] + "*" * (s.length - 5)
      else
        return s
      end
    end
    private :sanitize

    # Ensures that +line+ has a control return / line feed (CRLF) and writes
    # it to the socket.
    def putline(line) # :nodoc:
      debug_print "put: #{sanitize(line)}"
      if /[\r\n]/ =~ line
        raise ArgumentError, "A line must not contain CR or LF"
      end
      line = line + CRLF
      @sock.write(line)
    end
    private :putline

    # Reads a line from the sock.  If EOF, then it will raise EOFError
    def getline # :nodoc:
      line = @sock.readline # if get EOF, raise EOFError
      line.sub!(/(\r\n|\n|\r)\z/n, "")
      debug_print "get: #{sanitize(line)}"
      return line
    end
    private :getline

    # Receive a section of lines until the response code's match.
    def getmultiline # :nodoc:
      lines = []
      lines << getline
      code = lines.last.slice(/\A([0-9a-zA-Z]{3})-/, 1)
      if code
        delimiter = code + " "
        begin
          lines << getline
        end until lines.last.start_with?(delimiter)
      end
      return lines.join("\n") + "\n"
    end
    private :getmultiline

    # Receives a response from the destination host.
    #
    # Returns the response code or raises FTPTempError, FTPPermError, or
    # FTPProtoError
    def getresp # :nodoc:
      @last_response = getmultiline
      @last_response_code = @last_response[0, 3]
      case @last_response_code
      when /\A[123]/
        return @last_response
      when /\A4/
        raise FTPTempError, @last_response
      when /\A5/
        raise FTPPermError, @last_response
      else
        raise FTPProtoError, @last_response
      end
    end
    private :getresp

    # Receives a response.
    #
    # Raises FTPReplyError if the first position of the response code is not
    # equal 2.
    def voidresp # :nodoc:
      resp = getresp
      if !resp.start_with?("2")
        raise FTPReplyError, resp
      end
    end
    private :voidresp

    #
    # Sends a command and returns the response.
    #
    def sendcmd(cmd)
      synchronize do
        putline(cmd)
        return getresp
      end
    end

    #
    # Sends a command and expect a response beginning with '2'.
    #
    def voidcmd(cmd)
      synchronize do
        putline(cmd)
        voidresp
      end
    end

    # Constructs and send the appropriate PORT (or EPRT) command
    def sendport(host, port) # :nodoc:
      remote_address = @bare_sock.remote_address
      if remote_address.ipv4?
        cmd = "PORT " + (host.split(".") + port.divmod(256)).join(",")
      elsif remote_address.ipv6?
        cmd = sprintf("EPRT |2|%s|%d|", host, port)
      else
        raise FTPProtoError, host
      end
      voidcmd(cmd)
    end
    private :sendport

    # Constructs a TCPServer socket
    def makeport # :nodoc:
      Addrinfo.tcp(@bare_sock.local_address.ip_address, 0).listen
    end
    private :makeport

    # sends the appropriate command to enable a passive connection
    def makepasv # :nodoc:
      if @bare_sock.remote_address.ipv4?
        host, port = parse227(sendcmd("PASV"))
      else
        host, port = parse229(sendcmd("EPSV"))
      end
      return host, port
    end
    private :makepasv

    # Constructs a connection for transferring data
    def transfercmd(cmd, rest_offset = nil) # :nodoc:
      if @passive
        host, port = makepasv
        succeeded = false
        begin
          conn = open_socket(host, port)
          if @resume and rest_offset
            resp = sendcmd("REST " + rest_offset.to_s)
            if !resp.start_with?("3")
              raise FTPReplyError, resp
            end
          end
          resp = sendcmd(cmd)
          # skip 2XX for some ftp servers
          resp = getresp if resp.start_with?("2")
          if !resp.start_with?("1")
            raise FTPReplyError, resp
          end
          succeeded = true
        ensure
          conn&.close if !succeeded
        end
      else
        sock = makeport
        begin
          addr = sock.local_address
          sendport(addr.ip_address, addr.ip_port)
          if @resume and rest_offset
            resp = sendcmd("REST " + rest_offset.to_s)
            if !resp.start_with?("3")
              raise FTPReplyError, resp
            end
          end
          resp = sendcmd(cmd)
          # skip 2XX for some ftp servers
          resp = getresp if resp.start_with?("2")
          if !resp.start_with?("1")
            raise FTPReplyError, resp
          end
          conn, = sock.accept
          sock.shutdown(Socket::SHUT_WR) rescue nil
          sock.read rescue nil
        ensure
          sock.close
        end
      end
      if @private_data_connection
        return BufferedSSLSocket.new(start_tls_session(conn),
                                     read_timeout: @read_timeout)
      else
        return BufferedSocket.new(conn, read_timeout: @read_timeout)
      end
    end
    private :transfercmd

    #
    # Logs in to the remote host.  The session must have been
    # previously connected.  If +user+ is the string "anonymous" and
    # the +password+ is +nil+, "anonymous@" is used as a password.  If
    # the +acct+ parameter is not +nil+, an FTP ACCT command is sent
    # following the successful login.  Raises an exception on error
    # (typically <tt>Net::FTPPermError</tt>).
    #
    def login(user = "anonymous", passwd = nil, acct = nil)
      if user == "anonymous" and passwd == nil
        passwd = "anonymous@"
      end

      resp = ""
      synchronize do
        resp = sendcmd('USER ' + user)
        if resp.start_with?("3")
          raise FTPReplyError, resp if passwd.nil?
          resp = sendcmd('PASS ' + passwd)
        end
        if resp.start_with?("3")
          raise FTPReplyError, resp if acct.nil?
          resp = sendcmd('ACCT ' + acct)
        end
      end
      if !resp.start_with?("2")
        raise FTPReplyError, resp
      end
      @welcome = resp
      send_type_command
      @logged_in = true
    end

    #
    # Puts the connection into binary (image) mode, issues the given command,
    # and fetches the data returned, passing it to the associated block in
    # chunks of +blocksize+ characters. Note that +cmd+ is a server command
    # (such as "RETR myfile").
    #
    def retrbinary(cmd, blocksize, rest_offset = nil) # :yield: data
      synchronize do
        with_binary(true) do
          begin
            conn = transfercmd(cmd, rest_offset)
            while data = conn.read(blocksize)
              yield(data)
            end
            conn.shutdown(Socket::SHUT_WR) rescue nil
            conn.read_timeout = 1
            conn.read rescue nil
          ensure
            conn.close if conn
          end
          voidresp
        end
      end
    end

    #
    # Puts the connection into ASCII (text) mode, issues the given command, and
    # passes the resulting data, one line at a time, to the associated block. If
    # no block is given, prints the lines. Note that +cmd+ is a server command
    # (such as "RETR myfile").
    #
    def retrlines(cmd) # :yield: line
      synchronize do
        with_binary(false) do
          begin
            conn = transfercmd(cmd)
            while line = conn.gets
              yield(line.sub(/\r?\n\z/, ""), !line.match(/\n\z/).nil?)
            end
            conn.shutdown(Socket::SHUT_WR) rescue nil
            conn.read_timeout = 1
            conn.read rescue nil
          ensure
            conn.close if conn
          end
          voidresp
        end
      end
    end

    #
    # Puts the connection into binary (image) mode, issues the given server-side
    # command (such as "STOR myfile"), and sends the contents of the file named
    # +file+ to the server. If the optional block is given, it also passes it
    # the data, in chunks of +blocksize+ characters.
    #
    def storbinary(cmd, file, blocksize, rest_offset = nil) # :yield: data
      if rest_offset
        file.seek(rest_offset, IO::SEEK_SET)
      end
      synchronize do
        with_binary(true) do
          begin
            conn = transfercmd(cmd)
            while buf = file.read(blocksize)
              conn.write(buf)
              yield(buf) if block_given?
            end
            conn.shutdown(Socket::SHUT_WR) rescue nil
            conn.read_timeout = 1
            conn.read rescue nil
          ensure
            conn.close if conn
          end
          voidresp
        end
      end
    rescue Errno::EPIPE
      # EPIPE, in this case, means that the data connection was unexpectedly
      # terminated.  Rather than just raising EPIPE to the caller, check the
      # response on the control connection.  If getresp doesn't raise a more
      # appropriate exception, re-raise the original exception.
      getresp
      raise
    end

    #
    # Puts the connection into ASCII (text) mode, issues the given server-side
    # command (such as "STOR myfile"), and sends the contents of the file
    # named +file+ to the server, one line at a time. If the optional block is
    # given, it also passes it the lines.
    #
    def storlines(cmd, file) # :yield: line
      synchronize do
        with_binary(false) do
          begin
            conn = transfercmd(cmd)
            while buf = file.gets
              if buf[-2, 2] != CRLF
                buf = buf.chomp + CRLF
              end
              conn.write(buf)
              yield(buf) if block_given?
            end
            conn.shutdown(Socket::SHUT_WR) rescue nil
            conn.read_timeout = 1
            conn.read rescue nil
          ensure
            conn.close if conn
          end
          getresp # The response might be important when connected to a mainframe
        end
      end
    rescue Errno::EPIPE
      # EPIPE, in this case, means that the data connection was unexpectedly
      # terminated.  Rather than just raising EPIPE to the caller, check the
      # response on the control connection.  If getresp doesn't raise a more
      # appropriate exception, re-raise the original exception.
      getresp
      raise
    end

    #
    # Retrieves +remotefile+ in binary mode, storing the result in +localfile+.
    # If +localfile+ is nil, returns retrieved data.
    # If a block is supplied, it is passed the retrieved data in +blocksize+
    # chunks.
    #
    def getbinaryfile(remotefile, localfile = File.basename(remotefile),
                      blocksize = DEFAULT_BLOCKSIZE, &block) # :yield: data
      f = nil
      result = nil
      if localfile
        if @resume
          rest_offset = File.size?(localfile)
          f = File.open(localfile, "a")
        else
          rest_offset = nil
          f = File.open(localfile, "w")
        end
      elsif !block_given?
        result = String.new
      end
      begin
        f&.binmode
        retrbinary("RETR #{remotefile}", blocksize, rest_offset) do |data|
          f&.write(data)
          block&.(data)
          result&.concat(data)
        end
        return result
      ensure
        f&.close
      end
    end

    #
    # Retrieves +remotefile+ in ASCII (text) mode, storing the result in
    # +localfile+.
    # If +localfile+ is nil, returns retrieved data.
    # If a block is supplied, it is passed the retrieved data one
    # line at a time.
    #
    def gettextfile(remotefile, localfile = File.basename(remotefile),
                    &block) # :yield: line
      f = nil
      result = nil
      if localfile
        f = File.open(localfile, "w")
      elsif !block_given?
        result = String.new
      end
      begin
        retrlines("RETR #{remotefile}") do |line, newline|
          l = newline ? line + "\n" : line
          f&.print(l)
          block&.(line, newline)
          result&.concat(l)
        end
        return result
      ensure
        f&.close
      end
    end

    #
    # Retrieves +remotefile+ in whatever mode the session is set (text or
    # binary).  See #gettextfile and #getbinaryfile.
    #
    def get(remotefile, localfile = File.basename(remotefile),
            blocksize = DEFAULT_BLOCKSIZE, &block) # :yield: data
      if @binary
        getbinaryfile(remotefile, localfile, blocksize, &block)
      else
        gettextfile(remotefile, localfile, &block)
      end
    end

    #
    # Transfers +localfile+ to the server in binary mode, storing the result in
    # +remotefile+. If a block is supplied, calls it, passing in the transmitted
    # data in +blocksize+ chunks.
    #
    def putbinaryfile(localfile, remotefile = File.basename(localfile),
                      blocksize = DEFAULT_BLOCKSIZE, &block) # :yield: data
      if @resume
        begin
          rest_offset = size(remotefile)
        rescue Net::FTPPermError
          rest_offset = nil
        end
      else
        rest_offset = nil
      end
      f = File.open(localfile)
      begin
        f.binmode
        if rest_offset
          storbinary("APPE #{remotefile}", f, blocksize, rest_offset, &block)
        else
          storbinary("STOR #{remotefile}", f, blocksize, rest_offset, &block)
        end
      ensure
        f.close
      end
    end

    #
    # Transfers +localfile+ to the server in ASCII (text) mode, storing the result
    # in +remotefile+. If callback or an associated block is supplied, calls it,
    # passing in the transmitted data one line at a time.
    #
    # Returns the response which will contain a job number if the user was communicating with a mainframe in ASCII mode
    # after issuing 'quote site filetype=jes'
    #
    def puttextfile(localfile, remotefile = File.basename(localfile), &block) # :yield: line
      f = File.open(localfile)
      response = ''
      begin
        response = storlines("STOR #{remotefile}", f, &block)
      ensure
        f.close
      end
      response
    end

    #
    # Transfers +localfile+ to the server in whatever mode the session is set
    # (text or binary).  See #puttextfile and #putbinaryfile.
    #
    def put(localfile, remotefile = File.basename(localfile),
            blocksize = DEFAULT_BLOCKSIZE, &block)
      if @binary
        putbinaryfile(localfile, remotefile, blocksize, &block)
      else
        puttextfile(localfile, remotefile, &block)
      end
    end

    #
    # Sends the ACCT command.
    #
    # This is a less common FTP command, to send account
    # information if the destination host requires it.
    #
    def acct(account)
      cmd = "ACCT " + account
      voidcmd(cmd)
    end

    #
    # Returns an array of filenames in the remote directory.
    #
    def nlst(dir = nil)
      cmd = "NLST"
      if dir
        cmd = "#{cmd} #{dir}"
      end
      files = []
      retrlines(cmd) do |line|
        files.push(line)
      end
      return files
    end

    #
    # Returns an array of file information in the directory (the output is like
    # `ls -l`).  If a block is given, it iterates through the listing.
    #
    def list(*args, &block) # :yield: line
      cmd = "LIST"
      args.each do |arg|
        cmd = "#{cmd} #{arg}"
      end
      lines = []
      retrlines(cmd) do |line|
        lines << line
      end
      if block
        lines.each(&block)
      end
      return lines
    end
    alias ls list
    alias dir list

    #
    # TimeRange represents the range of possible times described by a fact.
    # A whole-second MDTM value, for example, describes the half-open interval
    # from that second through the next second.
    #
    class TimeRange
      attr_reader :lower, :upper
      alias_method :begin, :lower
      alias_method :first, :lower
      alias_method :start, :lower
      alias_method :end, :upper
      alias_method :last, :upper
      alias_method :finish, :upper

      def initialize(lower = nil, upper = nil, exclude_end: true, **options)
        lower ||= options.delete(:lower) || options.delete(:start) ||
                  options.delete(:from) || options.delete(:begin)
        upper ||= options.delete(:upper) || options.delete(:finish) ||
                  options.delete(:stop) || options.delete(:to) || options.delete(:end)
        upper ||= lower
        unless lower
          raise ArgumentError, "lower bound is required"
        end
        @lower = lower
        @upper = upper
        @exclude_end = exclude_end
        if @upper < @lower
          raise ArgumentError, "range upper bound precedes lower bound"
        end
      end

      def exclude_end?
        @exclude_end
      end

      def empty?
        @exclude_end && @lower == @upper
      end

      def point?
        @lower == @upper && !@exclude_end
      end

      def duration
        @upper - @lower
      end

      alias precision duration
      alias resolution duration
      alias uncertainty duration

      def range
        Range.new(lower, upper, exclude_end?)
      end

      alias to_range range

      def cover?(time)
        return false if time < @lower
        return true if time < @upper
        !@exclude_end && time == @upper
      end

      alias include? cover?

      def intersection(other)
        other = self.class.coerce(other)
        lower = [@lower, other.lower].max
        upper = [@upper, other.upper].min
        if lower < upper
          TimeRange.new(lower, upper)
        elsif lower == upper && cover?(lower) && other.cover?(lower)
          TimeRange.new(lower, lower, exclude_end: false)
        end
      end

      alias intersect intersection

      def intersects?(other)
        !intersection(other).nil?
      end

      alias overlap? intersects?

      def self.coerce(value)
        if value.is_a?(TimeRange)
          value
        elsif value.is_a?(Range)
          new(value.begin, value.end, exclude_end: value.exclude_end?)
        else
          raise TypeError, "cannot coerce #{value.class} into TimeRange"
        end
      end

      def to_h
        {
          lower: lower,
          upper: upper,
          exclude_end: exclude_end?,
          duration: duration
        }
      end

      def ==(other)
        if other.is_a?(TimeRange)
          lower == other.lower &&
            upper == other.upper &&
            exclude_end? == other.exclude_end?
        elsif other.is_a?(Range)
          lower == other.begin &&
            upper == other.end &&
            exclude_end? == other.exclude_end?
        else
          false
        end
      end

      alias eql? ==

      def hash
        [lower, upper, exclude_end?].hash
      end

      def inspect
        "#<#{self.class} #{lower.inspect}...#{upper.inspect} " \
          "exclude_end=#{exclude_end?}>"
      end
    end

    #
    # TimeFact records a modification-time observation together with the
    # command that produced it and the precision represented by its wire value.
    #
    class TimeFact
      PRECISIONS = {
        second: Rational(1),
        millisecond: Rational(1, 1_000),
        microsecond: Rational(1, 1_000_000),
        nanosecond: Rational(1, 1_000_000_000)
      }
      TIME_VALUE_PATTERN = /\A(?<year>\d{4})(?<month>\d{2})(?<day>\d{2})
                             (?<hour>\d{2})(?<min>\d{2})(?<sec>\d{2})
                             (?:\.(?<fractions>\d{1,17}))?\z/x

      attr_reader :time, :source, :precision, :interval, :identity,
                  :pathname, :raw, :factname

      alias value time
      alias at time
      alias resolution precision
      alias uncertainty precision
      alias precision_seconds precision
      alias time_range interval
      alias origin source

      def initialize(time = nil, source: nil, command: nil, precision: nil,
                     precision_digits: nil, identity: nil,
                     identity_confirmed: nil, pathname: nil, raw: nil,
                     factname: "modify", interval: nil, **options)
        if time.nil?
          time = options.delete(:time) || options.delete(:value) || options.delete(:at)
        end
        if time.is_a?(Hash)
          values = time.each_with_object({}) { |(key, value), h| h[key.to_sym] = value }
          time = values.delete(:time) || values.delete(:value) || values.delete(:at)
          source ||= values.delete(:source)
          command ||= values.delete(:command)
          precision ||= values.delete(:precision)
          precision_digits ||= values.delete(:precision_digits)
          identity ||= values.delete(:identity)
          identity_confirmed = values.delete(:identity_confirmed) if identity_confirmed.nil?
          pathname ||= values.delete(:pathname)
          raw ||= values.delete(:raw)
          factname = values.delete(:factname) || factname
          interval ||= values.delete(:interval)
          options = values.merge(options)
        end

        source ||= options.delete(:origin)
        command ||= options.delete(:cmd)

        if time.is_a?(String)
          parsed = self.class.parse_time_value(time)
          time = parsed[:time]
          precision ||= parsed[:precision]
          precision_digits ||= parsed[:precision_digits]
          raw ||= parsed[:raw]
        end

        unless time.is_a?(Time)
          raise ArgumentError, "time must be a Time or time-val string"
        end

        @source = self.class.normalize_source(source || command || :unknown)
        @precision = self.class.normalize_precision(precision, precision_digits)
        @identity = identity
        @identity_confirmed = identity_confirmed.nil? ? !identity.nil? : identity_confirmed
        @pathname = pathname
        @raw = raw
        @factname = factname.to_s.downcase
        @time = time
        @interval = if interval
          TimeRange.coerce(interval)
        elsif @precision.zero?
          TimeRange.new(time, time, exclude_end: false)
        else
          TimeRange.new(time, time + @precision)
        end
      end

      def command
        source.to_s.upcase
      end

      def source_name
        command
      end

      alias source_command source

      def range
        interval.range
      end

      alias to_range range

      def precision_digits
        return nil if precision.zero?
        digits = 0
        value = precision
        while value < 1
          value *= 10
          digits += 1
        end
        value == 1 ? digits : nil
      end

      def identity_known?
        !identity.nil?
      end

      def identity_confirmed?
        @identity_confirmed == true
      end

      alias identity_confirmed identity_confirmed?

      def generation
        identity
      end

      def same_object?(other)
        other = FactMerge.coerce(other)
        return nil unless identity_known? && other.identity_known?
        identity == other.identity
      end

      def same_time?(other)
        interval.intersects?(FactMerge.coerce(other).interval)
      end

      alias intersects? same_time?

      def merge(*others)
        FactMerge.merge(self, *others)
      end

      def with_identity(identity, confirmed: true)
        self.class.new(time, source: source, precision: precision,
                       identity: identity, identity_confirmed: confirmed,
                       pathname: pathname, raw: raw, factname: factname,
                       interval: interval)
      end

      def to_h
        {
          time: time,
          source: source,
          command: command,
          precision: precision,
          precision_digits: precision_digits,
          interval: interval.to_h,
          identity: identity,
          identity_confirmed: identity_confirmed?,
          pathname: pathname,
          raw: raw,
          factname: factname
        }
      end

      def ==(other)
        other.is_a?(TimeFact) && to_h == other.to_h
      end

      alias eql? ==

      def hash
        [time, source, precision, identity, pathname, raw, factname].hash
      end

      def inspect
        "#<#{self.class} #{command} #{time.inspect} precision=#{precision.inspect} " \
          "identity=#{identity.inspect}>"
      end

      def self.from_mlst(value, factname: "modify", **options)
        from(value, source: :mlst, factname: factname, **options)
      end

      def self.from_mdtm(value, factname: "modify", **options)
        from(value, source: :mdtm, factname: factname, **options)
      end

      def self.merge(*facts)
        FactMerge.merge(*facts)
      end

      def self.merge_facts(*facts)
        FactMerge.merge(*facts)
      end

      def self.from(value, source:, factname: "modify", **options)
        if value.is_a?(MLSxEntry)
          return value.time_fact(factname, source: source)
        elsif value.is_a?(TimeFact)
          return value
        elsif value.is_a?(Hash)
          values = value.each_with_object({}) { |(key, item), h| h[key.to_sym] = item }
          factname = values.delete(:factname) || factname
          values[:source] = source
          values[:factname] = factname
          values.merge!(options)
          return new(values)
        elsif value.is_a?(String) && value.include?("=")
          return from_mlsx_line(value, source: source, factname: factname, **options)
        end

        new(value, source: source, factname: factname, **options)
      end

      def self.from_mlsx_line(line, source: :mlst, factname: "modify", **options)
        facts = {}
        line.scan(/([^=; ]+)=([^;]*);/) do |name, value|
          facts[name.downcase] = value
        end
        value = facts[factname.to_s.downcase]
        raise FTPProtoError, "missing #{factname} fact" unless value
        new(value, source: source, factname: factname,
            identity: facts["unique"], **options)
      end

      def self.parse_time_value(value)
        match = TIME_VALUE_PATTERN.match(value)
        unless match
          value = value[0, 97] + "..." if value.size > 100
          raise FTPProtoError, "invalid time-val: #{value}"
        end

        fractions = match[:fractions]
        usec = if fractions
          Rational(fractions.to_i, 10 ** fractions.length) * 1_000_000
        else
          0
        end
        time = Time.utc(match[:year], match[:month], match[:day],
                        match[:hour], match[:min], match[:sec], usec)
        precision = fractions ? Rational(1, 10 ** fractions.length) : Rational(1)
        {
          time: time,
          precision: precision,
          precision_digits: fractions ? fractions.length : 0,
          raw: value
        }
      end

      def self.normalize_source(source)
        case source.to_s.downcase
        when "mlst", "mlsd"
          :mlst
        when "mdtm", "mtime"
          :mdtm
        else
          source.to_s.downcase.to_sym
        end
      end

      def self.normalize_precision(precision, precision_digits)
        if precision_digits
          return Rational(1, 10 ** Integer(precision_digits))
        end

        case precision
        when nil
          Rational(1)
        when Symbol
          PRECISIONS.fetch(precision) do
            raise ArgumentError, "unknown precision: #{precision.inspect}"
          end
        when Integer, Rational
          Rational(precision)
        when Float
          Rational(precision.to_s)
        else
          raise ArgumentError, "invalid precision: #{precision.inspect}"
        end
      end
    end

    #
    # MergeResult combines observations of the same pathname. It keeps the
    # most precise representative and exposes whether the observations really
    # describe one object and one time.
    #
    class MergeResult
      SOURCE_ORDER = { mlst: 0, mdtm: 1 }

      attr_reader :facts, :time, :precision, :interval, :source, :sources,
                  :status, :identity, :candidate_fact, :reason

      alias value time
      alias at time
      alias time_range interval
      alias state status
      alias origin source

      def initialize(facts = nil, **options)
        facts ||= options.delete(:facts)
        facts = Array(facts).flatten.compact
        facts = facts.map { |fact| FactMerge.coerce(fact) }.compact
        raise ArgumentError, "at least one time fact is required" if facts.empty?

        @facts = facts.sort_by { |fact| fact_sort_key(fact) }.freeze
        @candidate_fact = @facts.min_by { |fact| representative_sort_key(fact) }
        build
      end

      def same?
        status == :same
      end

      alias compatible? same?
      alias same_time? same?

      def conflict?
        !same?
      end

      alias incompatible? conflict?

      def generation_changed?
        status == :generation_changed
      end

      alias different_object? generation_changed?

      def identity_known?
        !identity.nil?
      end

      def identity_confirmed?
        @identity_confirmed == true
      end

      def needs_revalidation?
        same? && !identity_confirmed?
      end

      def commands
        sources.map { |name| name.to_s.upcase }
      end

      def merge(*others)
        FactMerge.merge(self, *others)
      end

      def to_h
        {
          status: status,
          time: time,
          precision: precision,
          precision_digits: precision_digits,
          interval: interval&.to_h,
          source: source,
          command: source&.to_s&.upcase,
          sources: sources,
          commands: commands,
          identity: identity,
          identity_confirmed: identity_confirmed?,
          reason: reason,
          candidate: candidate_fact&.to_h,
          facts: facts.map(&:to_h)
        }
      end

      alias details to_h

      def explain
        if same?
          "time #{time.inspect} with precision #{precision.inspect} " \
            "from #{commands.join('+')}; " \
            "identity_confirmed=#{identity_confirmed?}"
        else
          "#{status}: #{reason}; " \
            "observations=#{commands.join('+')}; " \
            "identity_confirmed=#{identity_confirmed?}"
        end
      end

      def ==(other)
        other.is_a?(MergeResult) &&
          status == other.status &&
          time == other.time &&
          precision == other.precision &&
          sources == other.sources &&
          identity == other.identity &&
          identity_confirmed? == other.identity_confirmed?
      end

      alias eql? ==

      def hash
        [status, time, precision, sources, identity, identity_confirmed?].hash
      end

      def inspect
        "#<#{self.class} #{explain}>"
      end

      def command
        source&.to_s&.upcase
      end

      def identity_confirmed
        identity_confirmed?
      end

      def generation
        identity
      end

      def same_object?
        identity_known? && identity_confirmed?
      end

      def range
        interval&.range
      end

      alias to_range range

      def precision_digits
        return nil if precision.nil? || precision.zero?
        digits = 0
        value = precision
        while value < 1
          value *= 10
          digits += 1
        end
        value == 1 ? digits : nil
      end

      private

      def build
        identities = facts.map(&:identity).compact.uniq
        pathnames = facts.map(&:pathname).compact.uniq
        @identity = identities.length == 1 ? identities.first : nil
        @identity_confirmed =
          identities.length == 1 &&
          facts.count { |fact| fact.identity == identities.first } >= 2
        @sources = facts.map(&:source).uniq.sort_by do |source|
          SOURCE_ORDER.fetch(source, 99)
        end

        if identities.length > 1 || pathnames.length > 1
          @status = :generation_changed
          @time = nil
          @precision = nil
          @interval = nil
          @source = nil
          @reason = "object identity changed"
          return
        end

        intersection = facts.map(&:interval).reduce do |left, right|
          left&.intersection(right)
        end
        if intersection.nil? || intersection.empty?
          @status = :conflict
          @time = nil
          @precision = nil
          @interval = nil
          @source = nil
          @reason = "time precision intervals do not intersect"
          return
        end

        @status = :same
        @time = candidate_fact.time
        @precision = candidate_fact.precision
        @interval = intersection
        @source = candidate_fact.source
        @reason = "time precision intervals intersect"
      end

      def representative_sort_key(fact)
        [
          fact.precision,
          SOURCE_ORDER.fetch(fact.source, 99),
          fact.time.to_r,
          fact.raw.to_s,
          fact.identity.to_s,
          fact.pathname.to_s
        ]
      end

      def fact_sort_key(fact)
        [
          fact.time.to_r,
          fact.precision,
          SOURCE_ORDER.fetch(fact.source, 99),
          fact.raw.to_s,
          fact.identity.to_s,
          fact.pathname.to_s
        ]
      end
    end

    #
    # FactMerge is the order-independent merge entry for already-read facts.
    #
    module FactMerge
      extend self

      def merge(*facts)
        facts = facts.flatten.compact.flat_map { |fact| coerce_all(fact) }
        MergeResult.new(facts)
      end

      def merge_facts(*facts)
        merge(*facts)
      end

      def same_time?(*facts)
        merge(*facts).same?
      end

      def coerce_all(value)
        case value
        when MergeResult
          value.facts
        when MLSxEntry
          fact = value.time_fact
          fact ? [fact] : []
        when TimeFact
          [value]
        when Array
          value.flat_map { |item| coerce_all(item) }
        when Hash
          if value.key?(:facts)
            coerce_all(value[:facts])
          elsif value.key?(:time) || value.key?("time")
            [TimeFact.new(value)]
          elsif value.key?(:mdtm) || value.key?("mdtm")
            [TimeFact.from_mdtm(value[:mdtm] || value["mdtm"])]
          elsif value.key?(:mlst) || value.key?("mlst")
            [TimeFact.from_mlst(value[:mlst] || value["mlst"])]
          else
            []
          end
        when String
          [TimeFact.from_mdtm(value)]
        when nil
          []
        else
          if value.respond_to?(:time_fact)
            fact = value.time_fact
            fact ? [fact] : []
          else
            raise TypeError, "cannot merge #{value.class} as a time fact"
          end
        end
      end

      def coerce(value)
        result = coerce_all(value)
        return nil if result.empty?
        return result.first if result.length == 1
        MergeResult.new(result)
      end
    end

    #
    # MirrorDecision turns a pair of observations into an incremental mirror
    # action. Replacement and missing command support are deliberately distinct.
    #
    class MirrorDecision
      attr_reader :decision, :action, :mode, :reason, :result, :previous,
                  :current

      def initialize(previous = nil, current = nil, command_supported: true,
                     supported_commands: nil, command: nil, error: nil,
                     unsupported: false, **options)
        previous = options[:previous] if options.key?(:previous)
        current = options[:current] if options.key?(:current)
        command_supported = options[:command_supported] if options.key?(:command_supported)
        supported_commands = options[:supported_commands] if options.key?(:supported_commands)
        command ||= options[:command]
        error ||= options[:error]
        unsupported ||= options.fetch(:unsupported, false)
        unsupported ||= options.fetch(:not_supported, false)
        unsupported ||= options.fetch(:mdtm_supported, true) == false
        unsupported ||= options.fetch(:mlst_supported, true) == false
        unsupported ||= current == :unsupported
        if current.is_a?(Exception)
          error ||= current
          current = nil
          unsupported = true
        end
        if error
          message = error.respond_to?(:message) ? error.message : error.to_s
          unsupported ||= error.is_a?(FTPPermError) ||
                          error.is_a?(FTPProtoError) ||
                          message.match?(/not (?:supported|implemented)|unsupported|(?:^|\s)5\d\d\s/i)
          current = nil
        end

        @previous = previous
        @current = current
        supported = command_supported && !unsupported
        if supported && supported_commands && current
          names = Array(supported_commands).map { |name| name.to_s.downcase }
          current_sources = FactMerge.coerce_all(current).map { |fact| fact.command.downcase }
          supported &&= (current_sources - names).empty? && !current_sources.empty?
        end
        if supported && command
          names = Array(command).map { |name| name.to_s.downcase }
          current_sources = FactMerge.coerce_all(current).map { |fact| fact.command.downcase }
          supported &&= (current_sources - names).empty? && !current_sources.empty?
        end

        if !supported
          @decision = :unsupported
          @action = :unsupported
          @mode = :fallback
          @reason = "time command is not supported"
          return
        end

        if previous.nil?
          @decision = :transfer
          @action = :transfer
          @mode = :full
          @reason = "no previous observation"
          return
        end

        if current.nil?
          @decision = :verify
          @action = :verify
          @mode = :verify
          @reason = "no current observation"
          return
        end

        @result = FactMerge.merge(previous, current)
        if @result.generation_changed?
          @decision = :replace
          @action = :replace
          @mode = :replace
          @reason = "object generation changed"
        elsif @result.conflict?
          @decision = :conflict
          @action = :conflict
          @mode = :halt
          @reason = @result.reason
        elsif @result.identity_confirmed?
          @decision = :skip
          @action = :skip
          @mode = :none
          @reason = "same time and object identity confirmed"
        else
          @decision = :verify
          @action = :verify
          @mode = :verify
          @reason = "same time but object identity is not confirmed"
        end
      end

      def plan
        self
      end

      def skip?
        decision == :skip
      end

      alias unchanged? skip?

      def transfer?
        [:transfer, :replace].include?(decision)
      end

      alias needs_transfer? transfer?

      def full_transfer?
        transfer?
      end

      def replace?
        decision == :replace
      end

      def verify?
        decision == :verify
      end

      def conflict?
        decision == :conflict
      end

      def unsupported?
        decision == :unsupported
      end

      alias generation_changed? replace?
      alias replacement? replace?

      def identity_confirmed?
        result ? result.identity_confirmed? : false
      end

      def next_action
        decision
      end

      def to_h
        {
          decision: decision,
          action: action,
          mode: mode,
          reason: reason,
          result: result&.to_h
        }
      end

      def self.decide(previous: nil, current: nil, **options)
        new(previous: previous, current: current, **options)
      end

      class << self
        alias for decide
        alias plan decide
        alias incremental_plan decide
      end
    end

    TimeInterval = TimeRange
    PrecisionRange = TimeRange
    MTimeRange = TimeRange
    Fact = TimeFact
    FileTimeFact = TimeFact
    TimeObservation = TimeFact
    MergedTime = MergeResult
    TimeMergeResult = MergeResult
    MergedFact = MergeResult
    MirrorPlan = MirrorDecision
    IncrementalPlan = MirrorDecision

    #
    # MLSxEntry represents an entry in responses of MLST/MLSD.
    # Each entry has the facts (e.g., size, last modification time, etc.)
    # and the pathname.
    #
    class MLSxEntry
      attr_reader :facts, :pathname, :fact_metadata

      def initialize(facts, pathname, fact_metadata = nil, **options)
        @facts = facts
        @pathname = pathname
        @fact_metadata = fact_metadata || options.delete(:fact_metadata) ||
                         options.delete(:metadata) || {}
      end

      def fact_metadata_for(factname)
        fact_metadata[factname.to_s.downcase] || {}
      end

      def time_precision(factname = "modify")
        metadata = fact_metadata_for(factname)
        metadata[:precision] || metadata["precision"]
      end

      def time_fact(factname = "modify", source: :mlst)
        name = factname.to_s.downcase
        time = facts[name]
        return nil unless time.is_a?(Time)

        metadata = fact_metadata_for(name)
        TimeFact.new(
          time,
          source: source,
          precision: metadata[:precision] || metadata["precision"],
          precision_digits: metadata[:precision_digits] || metadata["precision_digits"],
          raw: metadata[:raw] || metadata["raw"],
          factname: name,
          identity: facts["unique"],
          identity_confirmed: !facts["unique"].nil?,
          pathname: pathname
        )
      end

      def modify_fact(source: :mlst)
        time_fact("modify", source: source)
      end

      def create_fact(source: :mlst)
        time_fact("create", source: source)
      end

      def merge(*others, **options)
        facts = [modify_fact]
        facts.concat(options.delete(:facts)) if options.key?(:facts)
        facts.concat(others)
        return FactMerge.merge(*facts) if options.empty?
        FactMerge.merge(*facts, options)
      end

      alias merge_time_fact merge

      def self.merge(*entries)
        FactMerge.merge(*entries)
      end

      class << self
        alias merge_entries merge
        alias merge_facts merge
      end

      standard_facts = %w(size modify create type unique perm
                          lang media-type charset)
      standard_facts.each do |factname|
        define_method factname.gsub(/-/, "_") do
          facts[factname]
        end
      end

      #
      # Returns +true+ if the entry is a file (i.e., the value of the type
      # fact is file).
      #
      def file?
        return facts["type"] == "file"
      end

      #
      # Returns +true+ if the entry is a directory (i.e., the value of the
      # type fact is dir, cdir, or pdir).
      #
      def directory?
        if /\A[cp]?dir\z/.match(facts["type"])
          return true
        else
          return false
        end
      end

      #
      # Returns +true+ if the APPE command may be applied to the file.
      #
      def appendable?
        return facts["perm"].include?(?a)
      end

      #
      # Returns +true+ if files may be created in the directory by STOU,
      # STOR, APPE, and RNTO.
      #
      def creatable?
        return facts["perm"].include?(?c)
      end

      #
      # Returns +true+ if the file or directory may be deleted by DELE/RMD.
      #
      def deletable?
        return facts["perm"].include?(?d)
      end

      #
      # Returns +true+ if the directory may be entered by CWD/CDUP.
      #
      def enterable?
        return facts["perm"].include?(?e)
      end

      #
      # Returns +true+ if the file or directory may be renamed by RNFR.
      #
      def renamable?
        return facts["perm"].include?(?f)
      end

      #
      # Returns +true+ if the listing commands, LIST, NLST, and MLSD are
      # applied to the directory.
      #
      def listable?
        return facts["perm"].include?(?l)
      end

      #
      # Returns +true+ if the MKD command may be used to create a new
      # directory within the directory.
      #
      def directory_makable?
        return facts["perm"].include?(?m)
      end

      #
      # Returns +true+ if the objects in the directory may be deleted, or
      # the directory may be purged.
      #
      def purgeable?
        return facts["perm"].include?(?p)
      end

      #
      # Returns +true+ if the RETR command may be applied to the file.
      #
      def readable?
        return facts["perm"].include?(?r)
      end

      #
      # Returns +true+ if the STOR command may be applied to the file.
      #
      def writable?
        return facts["perm"].include?(?w)
      end
    end

    CASE_DEPENDENT_PARSER = ->(value) { value }
    CASE_INDEPENDENT_PARSER = ->(value) { value.downcase }
    DECIMAL_PARSER = ->(value) { value.to_i }
    OCTAL_PARSER = ->(value) { value.to_i(8) }
    TIME_PARSER = ->(value, local = false) {
      unless /\A(?<year>\d{4})(?<month>\d{2})(?<day>\d{2})
            (?<hour>\d{2})(?<min>\d{2})(?<sec>\d{2})
            (?:\.(?<fractions>\d{1,17}))?/x =~ value
        value = value[0, 97] + "..." if value.size > 100
        raise FTPProtoError, "invalid time-val: #{value}"
      end
      usec = ".#{fractions}".to_r * 1_000_000 if fractions
      Time.public_send(local ? :local : :utc, year, month, day, hour, min, sec, usec)
    }
    FACT_PARSERS = Hash.new(CASE_DEPENDENT_PARSER)
    FACT_PARSERS["size"] = DECIMAL_PARSER
    FACT_PARSERS["modify"] = TIME_PARSER
    FACT_PARSERS["create"] = TIME_PARSER
    FACT_PARSERS["type"] = CASE_INDEPENDENT_PARSER
    FACT_PARSERS["unique"] = CASE_DEPENDENT_PARSER
    FACT_PARSERS["perm"] = CASE_INDEPENDENT_PARSER
    FACT_PARSERS["lang"] = CASE_INDEPENDENT_PARSER
    FACT_PARSERS["media-type"] = CASE_INDEPENDENT_PARSER
    FACT_PARSERS["charset"] = CASE_INDEPENDENT_PARSER
    FACT_PARSERS["unix.mode"] = OCTAL_PARSER
    FACT_PARSERS["unix.owner"] = DECIMAL_PARSER
    FACT_PARSERS["unix.group"] = DECIMAL_PARSER
    FACT_PARSERS["unix.ctime"] = TIME_PARSER
    FACT_PARSERS["unix.atime"] = TIME_PARSER

    def parse_mlsx_entry(entry)
      facts, pathname = entry.chomp.split(/ /, 2)
      unless pathname
        raise FTPProtoError, entry
      end
      parsed_facts = {}
      fact_metadata = {}
      facts.scan(/(.*?)=(.*?);/).each do |factname, value|
        name = factname.downcase
        parsed_facts[name] = FACT_PARSERS[name].(value)
        if TIME_PARSER.equal?(FACT_PARSERS[name])
          begin
            parsed = TimeFact.parse_time_value(value)
            fact_metadata[name] = {
              raw: value,
              precision: parsed[:precision],
              precision_digits: parsed[:precision_digits]
            }
          rescue FTPProtoError
            nil
          end
        end
      end
      return MLSxEntry.new(parsed_facts, pathname, fact_metadata)
    end
    private :parse_mlsx_entry

    #
    # Returns data (e.g., size, last modification time, entry type, etc.)
    # about the file or directory specified by +pathname+.
    # If +pathname+ is omitted, the current directory is assumed.
    #
    def mlst(pathname = nil)
      cmd = pathname ? "MLST #{pathname}" : "MLST"
      resp = sendcmd(cmd)
      if !resp.start_with?("250")
        raise FTPReplyError, resp
      end
      line = resp.lines[1]
      unless line
        raise FTPProtoError, resp
      end
      entry = line.sub(/\A(250-| *)/, "")
      result = parse_mlsx_entry(entry)
      remember_time_fact(pathname, result.modify_fact)
      remember_time_fact(result.pathname, result.modify_fact)
      return result
    end

    #
    # Returns an array of the entries of the directory specified by
    # +pathname+.
    # Each entry has the facts (e.g., size, last modification time, etc.)
    # and the pathname.
    # If a block is given, it iterates through the listing.
    # If +pathname+ is omitted, the current directory is assumed.
    #
    def mlsd(pathname = nil, &block) # :yield: entry
      cmd = pathname ? "MLSD #{pathname}" : "MLSD"
      entries = []
      retrlines(cmd) do |line|
        entry = parse_mlsx_entry(line)
        remember_time_fact(entry.pathname, entry.modify_fact)
        entries << entry
      end
      if block
        entries.each(&block)
      end
      return entries
    end

    #
    # Renames a file on the server.
    #
    def rename(fromname, toname)
      resp = sendcmd("RNFR #{fromname}")
      if !resp.start_with?("3")
        raise FTPReplyError, resp
      end
      voidcmd("RNTO #{toname}")
    end

    #
    # Deletes a file on the server.
    #
    def delete(filename)
      resp = sendcmd("DELE #{filename}")
      if resp.start_with?("250")
        return
      elsif resp.start_with?("5")
        raise FTPPermError, resp
      else
        raise FTPReplyError, resp
      end
    end

    #
    # Changes the (remote) directory.
    #
    def chdir(dirname)
      if dirname == ".."
        begin
          voidcmd("CDUP")
          return
        rescue FTPPermError => e
          if e.message[0, 3] != "500"
            raise e
          end
        end
      end
      cmd = "CWD #{dirname}"
      voidcmd(cmd)
    end

    def get_body(resp) # :nodoc:
      resp.slice(/\A[0-9a-zA-Z]{3} (.*)$/, 1)
    end
    private :get_body

    #
    # Returns the size of the given (remote) filename.
    #
    def size(filename)
      with_binary(true) do
        resp = sendcmd("SIZE #{filename}")
        if !resp.start_with?("213")
          raise FTPReplyError, resp
        end
        return get_body(resp).to_i
      end
    end

    #
    # Returns the last modification time of the (remote) file.  If +local+ is
    # +true+, it is returned as a local time, otherwise it's a UTC time.
    #
    def mtime(filename, local = false)
      fact = mtime_fact(filename, local)
      fact&.time
    end

    #
    # Returns an MDTM observation without changing the return type of #mtime.
    # The fact remembers the command and the precision of the wire value.
    #
    def mdtm_fact(filename)
      value = mdtm(filename)
      return nil unless value
      TimeFact.from_mdtm(value)
    end

    #
    # Returns an MDTM observation as local time when +local+ is +true+.
    #
    def mtime_fact(filename, local = false)
      fact = mdtm_fact(filename)
      return nil unless fact
      cached = cached_time_facts(filename)
      unless cached.empty?
        merged = FactMerge.merge(cached + [fact])
        if merged.same?
          fact = TimeFact.new(
            merged.time,
            source: merged.source,
            precision: merged.precision,
            interval: merged.interval,
            identity: merged.identity,
            identity_confirmed: merged.identity_confirmed?,
            pathname: fact.pathname,
            raw: merged.candidate_fact.raw,
            factname: fact.factname
          )
        end
      end
      return fact unless local

      TimeFact.new(
        localize_time(fact.time),
        source: fact.source,
        precision: fact.precision,
        interval: TimeRange.new(
          localize_time(fact.interval.lower),
          localize_time(fact.interval.upper),
          exclude_end: fact.interval.exclude_end?
        ),
        identity: fact.identity,
        identity_confirmed: fact.identity_confirmed?,
        raw: fact.raw,
        factname: fact.factname
      )
    end

    #
    # Returns a structured modification-time fact from MLST.
    #
    def mlst_fact(pathname = nil, factname = "modify")
      entry = mlst(pathname)
      entry.time_fact(factname, source: :mlst)
    end

    def cached_time_facts(pathname)
      key = time_fact_key(pathname)
      return [] unless key
      @time_facts ||= {}
      (@time_facts[key] || []).dup
    end
    private :cached_time_facts

    def remember_time_fact(pathname, fact)
      key = time_fact_key(pathname)
      return if key.nil? || fact.nil?
      @time_facts ||= {}
      facts = @time_facts[key] || []
      begin
        combined = FactMerge.merge(facts + [fact])
      rescue TypeError, ArgumentError
        combined = nil
      end
      @time_facts[key] = if combined.nil? || combined.conflict?
        [fact]
      else
        combined.facts
      end
    end
    private :remember_time_fact

    def time_fact_key(pathname)
      pathname&.to_s
    end
    private :time_fact_key

    def localize_time(time)
      Time.local(time.year, time.month, time.day, time.hour, time.min,
                 time.sec, time.subsec * 1_000_000)
    end
    private :localize_time

    #
    # Creates a remote directory.
    #
    def mkdir(dirname)
      resp = sendcmd("MKD #{dirname}")
      return parse257(resp)
    end

    #
    # The "quote" subcommand sends arguments verbatim to the remote ftp server.
    # The "literal" subcommand is an alias for "quote".
    # @param arguments Array[String] to be sent verbatim to the remote ftp server
    #
    def quote(arguments)
      sendcmd(arguments)
    end
    alias literal quote

    #
    # Removes a remote directory.
    #
    def rmdir(dirname)
      voidcmd("RMD #{dirname}")
    end

    #
    # Returns the current remote directory.
    #
    def pwd
      resp = sendcmd("PWD")
      return parse257(resp)
    end
    alias getdir pwd

    #
    # Returns system information.
    #
    def system
      resp = sendcmd("SYST")
      if !resp.start_with?("215")
        raise FTPReplyError, resp
      end
      return get_body(resp)
    end

    #
    # Aborts the previous command (ABOR command).
    #
    def abort
      line = "ABOR" + CRLF
      debug_print "put: ABOR"
      @sock.send(line, Socket::MSG_OOB)
      resp = getmultiline
      unless ["426", "226", "225"].include?(resp[0, 3])
        raise FTPProtoError, resp
      end
      return resp
    end

    #
    # Returns the status (STAT command).
    #
    # pathname:: when stat is invoked with pathname as a parameter it acts like
    #            list but a lot faster and over the same tcp session.
    #
    def status(pathname = nil)
      line = pathname ? "STAT #{pathname}" : "STAT"
      if /[\r\n]/ =~ line
        raise ArgumentError, "A line must not contain CR or LF"
      end
      debug_print "put: #{line}"
      @sock.send(line + CRLF, Socket::MSG_OOB)
      return getresp
    end

    #
    # Returns the raw last modification time of the (remote) file in the format
    # "YYYYMMDDhhmmss" (MDTM command).
    #
    # Use +mtime+ if you want a parsed Time instance.
    #
    def mdtm(filename)
      resp = sendcmd("MDTM #{filename}")
      if resp.start_with?("213")
        return get_body(resp)
      end
    end

    #
    # Merges already-read MLST/MDTM observations without performing I/O.
    #
    def self.merge_time_facts(*facts)
      FactMerge.merge(*facts)
    end

    class << self
      alias merge_facts merge_time_facts
    end

    def merge_time_facts(*facts)
      FactMerge.merge(*facts)
    end

    alias merge_facts merge_time_facts

    def self.mirror_decision(previous: nil, current: nil, **options)
      MirrorDecision.new(previous: previous, current: current, **options)
    end

    class << self
      alias mirror_plan mirror_decision
      alias incremental_plan mirror_decision
    end

    def mirror_decision(previous: nil, current: nil, **options)
      MirrorDecision.new(previous: previous, current: current, **options)
    end

    alias mirror_plan mirror_decision

    #
    # Issues the HELP command.
    #
    def help(arg = nil)
      cmd = "HELP"
      if arg
        cmd = cmd + " " + arg
      end
      sendcmd(cmd)
    end

    #
    # Exits the FTP session.
    #
    def quit
      voidcmd("QUIT")
    end

    #
    # Issues a NOOP command.
    #
    # Does nothing except return a response.
    #
    def noop
      voidcmd("NOOP")
    end

    #
    # Issues a SITE command.
    #
    def site(arg)
      cmd = "SITE " + arg
      voidcmd(cmd)
    end

    #
    # Issues a FEAT command
    #
    # Returns an array of supported optional features
    #
    def features
      resp = sendcmd("FEAT")
      if !resp.start_with?("211")
        raise FTPReplyError, resp
      end

      feats = []
      resp.each_line do |line|
        next if !line.start_with?(' ') # skip status lines

        feats << line.strip
      end

      return feats
    end

    #
    # Issues an OPTS command
    # - name Should be the name of the option to set
    # - params is any optional parameters to supply with the option
    #
    # example: option('UTF8', 'ON') => 'OPTS UTF8 ON'
    #
    def option(name, params = nil)
      cmd = "OPTS #{name}"
      cmd += " #{params}" if params

      voidcmd(cmd)
    end

    #
    # Closes the connection.  Further operations are impossible until you open
    # a new connection with #connect.
    #
    def close
      if @sock and not @sock.closed?
        begin
          @sock.shutdown(Socket::SHUT_WR) rescue nil
          orig, self.read_timeout = self.read_timeout, 3
          @sock.read rescue nil
        ensure
          @sock.close
          self.read_timeout = orig
        end
      end
    end

    #
    # Returns +true+ if and only if the connection is closed.
    #
    def closed?
      @sock == nil or @sock.closed?
    end

    # handler for response code 227
    # (Entering Passive Mode (h1,h2,h3,h4,p1,p2))
    #
    # Returns host and port.
    def parse227(resp) # :nodoc:
      if !resp.start_with?("227")
        raise FTPReplyError, resp
      end
      if m = /(?<host>\d+(?:,\d+){3}),(?<port>\d+,\d+)/.match(resp)
        if @use_pasv_ip
          host = parse_pasv_ipv4_host(m["host"])
        else
          host = @bare_sock.remote_address.ip_address
        end
        return host, parse_pasv_port(m["port"])
      else
        raise FTPProtoError, resp
      end
    end
    private :parse227

    def parse_pasv_ipv4_host(s)
      return s.tr(",", ".")
    end
    private :parse_pasv_ipv4_host

    def parse_pasv_ipv6_host(s)
      return s.split(/,/).map { |i|
        "%02x" % i.to_i
      }.each_slice(2).map(&:join).join(":")
    end
    private :parse_pasv_ipv6_host

    def parse_pasv_port(s)
      return s.split(/,/).map(&:to_i).inject { |x, y|
        (x << 8) + y
      }
    end
    private :parse_pasv_port

    # handler for response code 229
    # (Extended Passive Mode Entered)
    #
    # Returns host and port.
    def parse229(resp) # :nodoc:
      if !resp.start_with?("229")
        raise FTPReplyError, resp
      end
      if m = /\((?<d>[!-~])\k<d>\k<d>(?<port>\d+)\k<d>\)/.match(resp)
        return @bare_sock.remote_address.ip_address, m["port"].to_i
      else
        raise FTPProtoError, resp
      end
    end
    private :parse229

    # handler for response code 257
    # ("PATHNAME" created)
    #
    # Returns host and port.
    def parse257(resp) # :nodoc:
      if !resp.start_with?("257")
        raise FTPReplyError, resp
      end
      return resp.slice(/"(([^"]|"")*)"/, 1).to_s.gsub(/""/, '"')
    end
    private :parse257

    #
    # Writes debug message to the debug output stream
    #
    def debug_print(msg)
      @debug_output << msg + "\n" if @debug_mode && @debug_output
    end

    # :stopdoc:
    class NullSocket
      def read_timeout=(sec)
      end

      def closed?
        true
      end

      def close
      end

      def method_missing(mid, *args)
        raise FTPConnectionError, "not connected"
      end
    end

    class BufferedSocket < BufferedIO
      [:local_address, :remote_address, :addr, :peeraddr, :send, :shutdown].each do |method|
        define_method(method) { |*args|
          @io.__send__(method, *args)
        }
      end

      def read(len = nil)
        if len
          s = super(len, String.new, true)
          return s.empty? ? nil : s
        else
          result = String.new
          while s = super(DEFAULT_BLOCKSIZE, String.new, true)
            break if s.empty?
            result << s
          end
          return result
        end
      end

      def gets
        line = readuntil("\n", true)
        return line.empty? ? nil : line
      end

      def readline
        line = gets
        if line.nil?
          raise EOFError, "end of file reached"
        end
        return line
      end
    end

    if defined?(OpenSSL::SSL::SSLSocket)
      class BufferedSSLSocket < BufferedSocket

        def shutdown(*args)
          # Invokes SSL_shutdown, which sends a close_notify message to the peer.
          @io.__send__(:stop)
        end

        def send(mesg, flags, dest = nil)
          # Ignore flags and dest.
          @io.write(mesg)
        end

      end
    end
    # :startdoc:
  end
end


# Documentation comments:
#  - sourced from pickaxe and nutshell, with improvements (hopefully)
