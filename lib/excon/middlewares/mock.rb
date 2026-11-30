# frozen_string_literal: true
module Excon
  module Middleware
    class Mock < Excon::Middleware::Base
      def self.valid_parameter_keys
        [
          :allow_unstubbed_requests,
          :captures,
          :mock
        ]
      end

      def request_call(datum)
        if datum[:mock]
          # A matching body IO is read by Excon.stub_for, which leaves it open
          # and where it was, so don't convert or rewind it here.
          if !datum[:body].nil? && !datum[:body].is_a?(String) && !datum[:body].respond_to?(:read)
            raise Excon::Errors::InvalidStub.new("Request body should be a string or an IO object. #{datum[:body].class} provided")
          end

          if (stub = Excon.stub_for(datum))
            # count before calling a block stub, so one that raises still counts
            Excon.record_stub_call(stub)
            datum[:remote_ip] ||= '127.0.0.1'
            datum[:response] = {
              :body       => '',
              :headers    => {},
              :status     => 200,
              :remote_ip  => datum[:remote_ip]
            }

            stub_datum = case stub.last
            when Proc
              stub.last.call(datum)
            else
              stub.last
            end

            datum[:response].merge!(stub_datum.reject {|key,_| key == :headers})
            if stub_datum.has_key?(:headers)
              datum[:response][:headers].merge!(stub_datum[:headers])
            end
          elsif datum[:allow_unstubbed_requests] != true
            # if we reach here no stubs matched
            message = StringIO.new
            message.puts('no stubs matched')
            Excon::PrettyPrinter.pp(message, datum)
            raise(Excon::Errors::StubNotFound.new(message.string))
          end
        end

        @stack.request_call(datum)
      end
    end
  end
end
