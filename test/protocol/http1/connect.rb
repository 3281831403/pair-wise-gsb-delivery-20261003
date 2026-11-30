# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "protocol/http1/connection"
require "protocol/http/body/buffered"
require "connection_context"

describe Protocol::HTTP1::Connection do
	include_context ConnectionContext
	
	with "CONNECT tunnel" do
		# Read responses until the final (non-interim) response is returned:
		def read_final_response(connection, method)
			interim = []

			while (parts = connection.read_response(method))
				version, status, reason, headers, body = parts
				if connection.interim_status?(status)
					interim << status
					next
				end

				return version, status, reason, headers, body, interim
			end
		end
		
		it "hands over a successful 201 CONNECT response as a tunnel" do
			client.write_request("localhost:443", "CONNECT", "localhost:443", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)
			
			authority, method, target, version, headers, request_body = server.read_request
			expect(method).to be == "CONNECT"
			
			# An interim response followed by a successful (non-200) CONNECT response:
			server.stream.write("HTTP/1.1 100 Continue\r\n\r\n")
			server.stream.write("HTTP/1.1 201 Created\r\nContent-Length: 3\r\n\r\nXYZ")
			
			version, status, reason, headers, body, interim = read_final_response(client, "CONNECT")
			
			# The high level layer sees exactly one interim response and one genuine final response:
			expect(interim).to be == [100]
			expect(version).to be == "HTTP/1.1"
			expect(status).to be == 201

			# The Content-Length header is still present, but it must be ignored:
			# the rest of the stream is the tunnel rather than a fixed length body:
			expect(body).to be_a(Protocol::HTTP1::Body::Remainder)
			
			# The tunnel reader gets the complete application bytes in one read,
			# even though they may have been pre-read while parsing the headers:
			expect(body.read).to be == "XYZ"
			
			# The connection cannot be reused as an HTTP connection once the tunnel exists:
			expect(client.persistent).to be == false
			expect(client.hijacked?).to be == false # not yet hijacked, the stream is still owned by the connection

			stream = client.hijack!
			expect(client).to be(:hijacked?)
			expect(client.persistent).to be == false
			expect(stream).to be == sockets.first
		end
		
		it "can write to the tunnel and read the response from the other end" do
			client.write_request("localhost:443", "CONNECT", "localhost:443", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)
			
			server.read_request
			
			server.stream.write("HTTP/1.1 201 Created\r\n\r\nping")
			
			version, status, reason, headers, body, interim = read_final_response(client, "CONNECT")
			expect(status).to be == 201
			expect(body).to be_a(Protocol::HTTP1::Body::Remainder)
			
			expect(body.read).to be == "ping"
			
			stream = client.hijack!
			stream.write("pong")
			
			expect(server.stream.readpartial(1024)).to be == "pong"
		end
		
		it "still reads an ordinary body for a failed CONNECT and keeps the stream framed" do
			client.write_request("localhost:443", "CONNECT", "localhost:443", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)

			server.read_request

			# A failed CONNECT carries a normal fixed length body, followed by bytes
			# belonging to a subsequent response that the peer could send:
			server.stream.write("HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 5\r\n\r\nHello")
			server.stream.write("HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nWorld")

			version, status, reason, headers, body, interim = read_final_response(client, "CONNECT")
			expect(status).to be == 407
			expect(body).to be_a(Protocol::HTTP1::Body::Fixed)
			expect(body.join).to be == "Hello"

			# A CONNECT is never persistent, even when it fails:
			expect(client).to be(:closed?)
			expect(client.persistent).to be == false

			# The fixed length body stopped exactly after "Hello": the following bytes
			# were not swallowed as body data and are still available on the stream:
			expect(sockets.first.readpartial(1024)).to be == "HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nWorld"
		end

		it "reads a fixed length body for a 201 response to a GET request" do
			client.write_request("localhost", "GET", "/resource", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)

			expect(server.read_request[1]).to be == "GET"

			# 201 is only tunnel semantics for CONNECT; for GET it keeps its body:
			server.write_response("HTTP/1.1", 201, {})
			server.write_body("HTTP/1.1", Protocol::HTTP::Body::Buffered.new(["Created"]))

			version, status, reason, headers, body, interim = read_final_response(client, "GET")
			expect(status).to be == 201
			expect(body).to be_a(Protocol::HTTP1::Body::Fixed)
			expect(body.join).to be == "Created"
			expect(client).to be(:idle?)

			# The next application message is still readable:
			client.write_request("localhost", "GET", "/other", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)

			expect(server.read_request[2]).to be == "/other"
			server.write_response("HTTP/1.1", 200, {})
			server.write_body("HTTP/1.1", Protocol::HTTP::Body::Buffered.new(["OK"]))

			version, status, reason, headers, body, interim = read_final_response(client, "GET")
			expect(status).to be == 200
			expect(body).to be_a(Protocol::HTTP1::Body::Fixed)
			expect(body.join).to be == "OK"
			expect(client).to be(:idle?)
		end
		
		it "allows the tunnel to be closed before reading from it" do
			client.write_request("localhost:443", "CONNECT", "localhost:443", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)
			
			server.read_request
			server.stream.write("HTTP/1.1 201 Created\r\n\r\nXYZ")
			
			version, status, reason, headers, body, interim = read_final_response(client, "CONNECT")
			expect(status).to be == 201
			expect(body).to be_a(Protocol::HTTP1::Body::Remainder)
			
			# The consumer may close the tunnel without reading from it first:
			body.close
			expect(body).to be(:empty?)
			expect(client.persistent).to be == false
			
			client.close
			expect(client).to be(:closed?)
		end
		
		it "allows the tunnel to be closed after reading from it" do
			client.write_request("localhost:443", "CONNECT", "localhost:443", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)
			
			server.read_request
			server.stream.write("HTTP/1.1 201 Created\r\n\r\nXYZ")
			server.stream.close
			
			version, status, reason, headers, body, interim = read_final_response(client, "CONNECT")
			expect(status).to be == 201
			expect(body).to be_a(Protocol::HTTP1::Body::Remainder)
			
			expect(body.read).to be == "XYZ"
			expect(body.read).to be_nil
			
			# Closing after reading must not raise:
			body.close
			expect(body).to be(:empty?)
		end
		
		it "keeps the existing 200 CONNECT behavior working" do
			client.write_request("localhost:443", "CONNECT", "localhost:443", "HTTP/1.1", {})
			client.write_body("HTTP/1.1", nil)
			
			server.read_request
			server.stream.write("HTTP/1.1 200 Connection Established\r\n\r\nXYZ")
			
			version, status, reason, headers, body, interim = read_final_response(client, "CONNECT")
			expect(status).to be == 200
			expect(body).to be_a(Protocol::HTTP1::Body::Remainder)
			expect(body.read).to be == "XYZ"
			
			stream = client.hijack!
			expect(client).to be(:hijacked?)
			expect(client.persistent).to be == false
		end
	end
end

