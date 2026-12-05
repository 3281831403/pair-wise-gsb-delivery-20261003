# frozen_string_literal: true
require 'openssl'
require 'securerandom'

module Parallel
  # Pluggable wire serializers. Each must respond to `dump(data, io)` /
  # `load(io)` (used directly by Worker) and `dump(data)` / `load(string)`
  # (used by wrappers like Hmac).
  module Serializer
    # Raw Marshal. Fast but trusts anything written to the pipe — a same-UID
    # attacker that reopens /proc/<pid>/fd/<n> can inject Marshal gadgets (RCE).
    Marshal = ::Marshal

    # Wraps any inner serializer with a length-prefixed HMAC-SHA256 frame keyed
    # on a per-worker secret generated before fork. Forged frames from a
    # pipe-injector fail verification.
    class Hmac
      LENGTH_FORMAT = 'N' # 32-bit big-endian unsigned int
      LENGTH_BYTES = 4
      MAC_BYTES = 32 # SHA256

      def initialize(inner: Marshal, secret: SecureRandom.bytes(32))
        @inner = inner
        @secret = secret
      end

      def inspect
        "#<#{self.class} @inner=#{@inner.inspect}, @secret=[REDACTED]>"
      end

      def dump(data, io)
        payload = @inner.dump(data)
        mac = OpenSSL::HMAC.digest('SHA256', @secret, payload)
        io.write([payload.bytesize].pack(LENGTH_FORMAT), mac, payload)
      end

      def load(io)
        # nil at frame boundary = clean EOF (worker died / pipe closed between messages)
        header = io.read(LENGTH_BYTES) || raise(EOFError) # eof stops worker
        raise SecurityError, "truncated frame header" if header.bytesize != LENGTH_BYTES

        length = header.unpack1(LENGTH_FORMAT)
        mac = io.read(MAC_BYTES)
        raise SecurityError, "truncated frame mac" if mac.nil? || mac.bytesize != MAC_BYTES

        payload = io.read(length)
        raise SecurityError, "truncated frame payload" if payload.nil? || payload.bytesize != length

        expected = OpenSSL::HMAC.digest('SHA256', @secret, payload)
        raise SecurityError, "HMAC mismatch on worker pipe" unless OpenSSL.fixed_length_secure_compare(mac, expected)

        @inner.load(payload)
      end
    end

    # Optional, versioned result receipts. They are plain Hash values so they
    # can travel over any serializer, including custom ones, without changing
    # the serializer interface. Old peers keep exchanging bare values.
    module ResultReceipt
      VERSION = 1
      ID_KEYS = [:id, 'id'].freeze
      PAYLOAD_KEYS = [:value, 'value', :exception, 'exception', :error, 'error'].freeze

      module_function

      def result?(value)
        value.is_a?(Hash) &&
          ID_KEYS.any? { |key| value.key?(key) } &&
          PAYLOAD_KEYS.any? { |key| value.key?(key) }
      end

      def id(value)
        fetch(value, :id)
      end

      def version(value)
        fetch(value, :version)
      end

      def payload(value)
        PAYLOAD_KEYS.each { |key| return value[key] if value.key?(key) }
        nil
      end

      def build(id, payload, version: VERSION)
        { id: id, value: payload, version: version }
      end

      def fetch(value, key)
        return value[key] if value.key?(key)
        string_key = key.to_s
        value[string_key] if value.key?(string_key)
      end
    end
  end
end
