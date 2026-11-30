# frozen_string_literal: true

# Copyright 2021 The NATS Authors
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
#

module NATS
  class JetStream
    module Msg
      module AckMethods
        # ack acknowledges the message. With a :timeout, it waits for the
        # server's receipt, like ack_sync; without one, it does not wait.
        def ack(**params)
          final_ack(Ack::Ack, **params)
        end

        # ack_sync acknowledges the message and waits for the server's receipt,
        # 0.5 seconds by default, like a request. When no receipt comes back in
        # time it raises NATS::Timeout, and the message stays unacked, so that
        # the ack may be sent again.
        def ack_sync(**params)
          params[:timeout] ||= 0.5
          final_ack(Ack::Ack, **params)
        end

        def nak(**params)
          payload = if params[:delay]
            "#{Ack::Nak} #{{delay: params[:delay]}.to_json}"
          else
            Ack::Nak
          end
          final_ack(payload, **params)
        end

        # term tells the server not to redeliver the message. A :reason is
        # passed on in the server's terminated advisory. Servers before
        # v2.10.4 do not terminate a message given a reason, so it will
        # be redelivered.
        def term(**params)
          reason = params.delete(:reason)
          payload = reason.to_s.strip.empty? ? Ack::Term : "#{Ack::Term} #{reason}"
          final_ack(payload, **params)
        end

        # in_progress tells the server that the message is still being
        # processed, so that it is not redelivered before the consumer's
        # ack_wait is up. It is not a final ack: it neither takes the final ack
        # of the message nor marks it as acknowledged, and can be sent at any
        # time, also while a final ack is in flight or after the message has
        # been acknowledged.
        def in_progress(**params)
          params[:timeout] ? @nc.request(@reply, Ack::Progress, **params) : @nc.publish(@reply, Ack::Progress)
        end

        # acked? tells whether the message has been acknowledged with a final
        # ack, ACK, NAK or TERM.
        def acked?
          @sub.synchronize { @ackd }
        end

        # ack_in_progress? tells whether a caller is currently sending the
        # final ack of the message.
        def ack_in_progress?
          @sub.synchronize { @ack_in_flight }
        end

        def metadata
          @meta ||= parse_metadata(@reply)
        end

        private

        # final_ack sends one of the final acks, ACK, NAK or TERM. Only one of
        # them may be sent per message: an attempt that finds another one in
        # flight raises MsgAckInProgress, and one that finds the message
        # acknowledged raises MsgAlreadyAckd. An attempt that gets no definite
        # result, as on a timeout, leaves the message unacked and gives the
        # final ack back, so that it may be sent again. A receipt that arrives
        # after its attempt gave the final ack back belongs to an earlier
        # round: it neither acknowledges the message nor frees the final ack
        # of the round that replaced it.
        def final_ack(payload, **params)
          generation = claim_final_ack!

          resp = nil
          confirmed = false
          begin
            resp = if params[:timeout]
              @nc.request(@reply, payload, **params)
            else
              @nc.publish(@reply, payload)
            end
            confirmed = true
          ensure
            resolve_final_ack(generation, confirmed)
          end

          resp
        end

        # claim_final_ack! takes the final ack of the message for this attempt,
        # and returns the generation that identifies it. The generation lets a
        # receipt of an earlier attempt be told apart from the one that owns
        # the final ack now. The acknowledgement state is checked and the
        # final ack taken in one critical section, so that no attempt slips
        # between a check and a claim.
        def claim_final_ack!
          @sub.synchronize do
            ensure_is_acked_once!
            if @ack_in_flight
              raise JetStream::Error::MsgAckInProgress.new(
                "nats: message acknowledgement is already in progress: #{self}"
              )
            end

            @ack_in_flight = true
            @ack_generation = (@ack_generation || 0) + 1
          end
        end

        # resolve_final_ack settles an attempt once it is done. A definite
        # result acknowledges the message; no definite result gives the final
        # ack back so that it may be sent again. Either way, an attempt whose
        # generation no longer owns the final ack, as one given back after a
        # timeout while a later attempt took it, leaves the state as it is.
        def resolve_final_ack(generation, confirmed)
          @sub.synchronize do
            if @ack_in_flight && @ack_generation == generation
              @ack_in_flight = false
              @ackd = true if confirmed
            end
          end
        end

        def ensure_is_acked_once!
          @sub.synchronize do
            if @ackd
              raise JetStream::Error::MsgAlreadyAckd.new("nats: message was already acknowledged: #{self}")
            end
          end
        end

        def parse_metadata(reply)
          return unless reply && !reply.empty?
          tokens = reply.split(Ack::DotSep)
          n = tokens.count

          if n < Ack::V1TokenCounts || ((n > Ack::V1TokenCounts) && (n < Ack::V2TokenCounts))
            raise JetStream::Error::NotJSMessage.new("nats: not a jetstream message")
          elsif tokens[0] != Ack::Prefix0 || tokens[1] != Ack::Prefix1
            raise JetStream::Error::NotJSMessage.new("nats: not a jetstream message")
          elsif n == Ack::V1TokenCounts
            tokens.insert(Ack::Domain, Ack::Empty)
            tokens.insert(Ack::AccHash, Ack::Empty)
          elsif tokens[Ack::Domain] == Ack::NoDomainName
            tokens[Ack::Domain] = Ack::Empty
          end

          unless Ack::NumericTokens.all? { |i| Ack::Digits.match?(tokens[i]) }
            raise JetStream::Error::NotJSMessage.new("nats: not a jetstream message")
          end

          Metadata.new(tokens)
        end
      end
    end
  end
end
