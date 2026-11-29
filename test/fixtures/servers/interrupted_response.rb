#!/usr/bin/env ruby
# frozen_string_literal: true

require File.join(File.expand_path(File.dirname(__FILE__)), 'server')

# Every response promises 9 bytes with its Content-Length. The first request
# to each path breaks off: paths ending in after_abc send 'abc' first, others
# send no body byte. Later requests to the same path answer in full with
# 'abc123456', so a retried request can tell a complete answer from a broken
# one. Each test uses its own path, since the break-off only happens once.
counts = Hash.new(0)
counts_mutex = Mutex.new

serve("127.0.0.1", 9292) do |socket|
  request = read_request_head(socket)
  path = request[/\AGET (\S+)/, 1].to_s
  first_request = counts_mutex.synchronize { (counts[path] += 1) == 1 }

  socket.write "HTTP/1.1 200 OK\r\n"
  socket.write "Content-Length: 9\r\n"
  socket.write "\r\n"

  if first_request
    socket.write 'abc' if path.end_with?('after_abc')
  else
    socket.write 'abc123456'
  end
end
