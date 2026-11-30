# frozen_string_literal: true

# Copyright 2016-2021 The NATS Authors
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

module NATS
  class Msg
    attr_accessor :subject, :reply, :data, :header
    attr_accessor :nc, :sub

    def initialize(opts = {})
      @subject = opts[:subject]
      @reply = opts[:reply]
      @data = opts[:data]
      @header = opts[:header]
      @nc = opts[:nc]
      @sub = opts[:sub]

      # JS related
      @ackd = false
      @meta = nil
    end

    # Sends a response to the reply inbox of the request that delivered
    # this message. Whether the response carries headers only selects the
    # wire command (PUB or HPUB): the subject it is sent to is always the
    # request's +reply+. The request message itself is left untouched, so
    # it can be answered or inspected again.
    def respond(data = "")
      return unless @nc

      if header
        dmsg = dup
        dmsg.subject = reply
        # The request's reply inbox is the destination, not a reply-to of
        # the response, so the wire command carries an empty reply.
        dmsg.reply = nil
        dmsg.data = data
        @nc.publish_msg(dmsg)
      else
        @nc.publish(reply, data)
      end
    end

    # Sends +msg+ as a response to the request that delivered this message.
    # The response is published to this request's +reply+ inbox, regardless
    # of the +subject+ set on +msg+, which is kept unchanged along with its
    # +reply+ and +header+ so the same message can be handed to the client
    # again or inspected by other consumers. A +reply+ given on +msg+ is
    # sent verbatim as the response's reply-to field for the next hop.
    def respond_msg(msg)
      return unless @nc

      raise TypeError, "nats: expected NATS::Msg, got #{msg.class.name}" unless msg.is_a?(Msg)

      response = msg.dup
      response.subject = reply
      @nc.publish_msg(response)
    end

    def inspect
      hdr = ", header=#{@header}" if @header
      dot = "..." if @data.length > 10
      dat = "#{data.slice(0, 10)}#{dot}"
      "#<NATS::Msg(subject: \"#{@subject}\", reply: \"#{@reply}\", data: #{dat.inspect}#{hdr})>"
    end
  end
end
