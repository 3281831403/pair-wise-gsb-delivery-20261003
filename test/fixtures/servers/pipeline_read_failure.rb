#!/usr/bin/env ruby

require File.join(File.expand_path(File.dirname(__FILE__)), 'server')

# Simulates a transport failure while reading pipelined responses.
#
# A connection whose first request is GET /a answers /a with a complete
# response, then, once the next two request heads have arrived, closes without
# answering them: the client reads /a fully and its next response read fails
# with EOF, so the connection is reset. A connection whose first request is
# anything else is a healthy keep-alive connection that answers every request
# with the body "1" (it is a fresh connection, so this is its first request).
# The reset after the failed batch therefore opens a fresh connection whose
# response is read off that connection alone.
serve("127.0.0.1", 9292) do |socket|
  first_head = read_request_head(socket)

  if first_head =~ %r{^GET /a\s}
    socket.write "HTTP/1.1 200 OK\r\n"
    socket.write "Content-Length: 1\r\n"
    socket.write "Connection: Keep-Alive\r\n"
    socket.write "\r\n"
    socket.write "a"
    read_request_head(socket)
    read_request_head(socket)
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
