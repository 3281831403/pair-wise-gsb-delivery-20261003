#!/usr/bin/env ruby

require File.join(File.expand_path(File.dirname(__FILE__)), 'server')

# Simulates a transport failure while writing pipelined requests.
#
# A connection whose first request is GET /a reads that one request head and
# closes the socket. The client pipelines a small GET, a large POST and another
# GET: the first write goes out, the large POST fills the send buffer and fails
# once the close is reported (ECONNRESET), and the third request is never
# written. A connection whose first request is anything else is a healthy
# keep-alive connection that answers every request with the body "1" (it is a
# fresh connection), so the reset after the failed batch opens a fresh
# connection whose response is read off that connection alone.
serve("127.0.0.1", 9292) do |socket|
  first_head = read_request_head(socket)

  if first_head =~ %r{^GET /a\s}
    socket.close
  else
    loop do
      socket.write "HTTP/1.1 200 OK\r\n"
      socket.write "Content-Length: 1\r\n"
      socket.write "Connection: Keep-Alive\r\n"
      socket.write "\r\n"
      socket.write "1"
      break if read_request_head(socket).empty? # EOF: the client closed the connection
    end
  end
end
