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

require_relative "../errors"

module NATS
  class KeyValue
    class Error < NATS::Error; end

    # When a key is not found.
    class KeyNotFoundError < Error
      attr_reader :entry, :op
      def initialize(params = {})
        @entry = params[:entry]
        @op = params[:op]
        @message = params[:message]
      end

      def to_s
        msg = "nats: key not found"
        msg = "#{msg}: #{@message}" if @message
        msg
      end
    end

    # When a key is not found because it was deleted.
    class KeyDeletedError < KeyNotFoundError
      def to_s
        "nats: key was deleted"
      end
    end

    # When there was no bucket present.
    class BucketNotFoundError < Error; end

    # When it is an invalid bucket.
    class BadBucketError < Error; end

    # When the result is an unexpected sequence.
    class KeyWrongLastSequenceError < Error
      def initialize(msg)
        @msg = msg
      end

      def to_s
        "nats: #{@msg}"
      end
    end

    # When a conditional purge got no definite result from the server, as
    # when the request timed out or the connection closed after the marker
    # may have been sent: the purge marker may or may not have been stored.
    #
    # Distinct from KeyWrongLastSequenceError, which is a conflict the
    # server reported: this one says that no answer came back, so the
    # outcome is unknown. Retry with the same revision, and the same
    # message id if one was given, so that a purge that was applied is
    # refused by the revision check or confirmed by the stream as a
    # duplicate, and a value recreated meanwhile is not purged.
    #
    # The error that ended the request is the standard Exception#cause.
    class KeyPurgeIndeterminateError < Error
      attr_reader :key, :last, :msg_id, :cause_class

      def initialize(params = {})
        @key = params[:key]
        @last = params[:last]
        @msg_id = params[:msg_id]
        @cause_class = params[:cause_class]
        @message = params[:message]
      end

      # The purge may or may not have been applied by the stream.
      def indeterminate?
        true
      end

      def to_s
        msg = "nats: the purge of key #{@key.inspect} at revision #{@last} has an unknown outcome"
        msg = "#{msg}: #{@message}" if @message
        msg = "#{msg} (#{@cause_class})" if @cause_class
        msg
      end
    end

    # When there are no keys.
    class NoKeysFoundError < Error
      def to_s
        "nats: no keys found"
      end
    end

    # When history is too large.
    class KeyHistoryTooLargeError < Error
      def to_s
        "nats: history limited to a max of 64"
      end
    end

    class InvalidKeyError < Error
      def to_s
        "nats: invalid key"
      end
    end
  end
end
