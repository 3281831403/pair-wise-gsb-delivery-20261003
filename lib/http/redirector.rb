# frozen_string_literal: true

require "http/headers"

module HTTP
  # Follows HTTP redirects according to configured policy
  class Redirector
    # Notifies that we reached max allowed redirect hops
    class TooManyRedirectsError < ResponseError; end

    # Notifies that following redirects got into an endless loop
    class EndlessRedirectError < TooManyRedirectsError; end

    # HTTP status codes which indicate redirects
    REDIRECT_CODES = [300, 301, 302, 303, 307, 308].to_set.freeze

    # Codes which which should raise StateError in strict mode if original
    # request was any of {UNSAFE_VERBS}
    STRICT_SENSITIVE_CODES = [300, 301, 302].to_set.freeze

    # Insecure http verbs, which should trigger StateError in strict mode
    # upon {STRICT_SENSITIVE_CODES}
    UNSAFE_VERBS = %i[put delete post].to_set.freeze

    # Verbs which will remain unchanged upon See Other response.
    SEE_OTHER_ALLOWED_VERBS = %i[get head].to_set.freeze

    # Return value of +on_redirect+ callback which pauses the redirect
    # chain instead of following it right away
    PAUSE = :pause

    # Processing state of a single hop on the redirect chain
    class Hop
      # Returns the request sent (or about to be sent) at this hop
      #
      # @return [HTTP::Request]
      attr_reader :request

      # Returns the loop identity of this hop
      #
      # @return [String]
      attr_reader :visit_key

      # Returns the processing state of this hop
      #
      # @return [Symbol] :committed, :pending or :rejected
      attr_reader :state

      # Initializes a new Hop
      #
      # @param [HTTP::Request] request
      # @param [Symbol] state
      def initialize(request, state)
        @request   = request
        @visit_key = Redirector.visit_key(request)
        @state     = state
      end

      # Checks if the request of this hop was sent
      #
      # @return [Boolean]
      def committed?
        @state.eql?(:committed)
      end

      # Checks if this hop awaits a review decision
      #
      # @return [Boolean]
      def pending?
        @state.eql?(:pending)
      end

      # Checks if the request of this hop was rejected by a reviewer
      #
      # @return [Boolean]
      def rejected?
        @state.eql?(:rejected)
      end

      # Transitions this hop to a new state
      #
      # @param [Symbol] state
      # @api private
      def transition!(state)
        @state = state
      end
    end

    # Recorded outcome of a review decision made for an audit credential
    class Decision
      # Returns the audit credential this decision was recorded for
      #
      # @return [Object]
      attr_reader :token

      # Returns the recorded verdict
      #
      # @return [Symbol] :approved or :rejected
      attr_reader :verdict

      # Returns the final response of the resumed chain, if any
      #
      # @return [HTTP::Response, nil]
      attr_reader :response

      # Returns the error the resumed chain failed with, if any
      #
      # @return [StandardError, nil]
      attr_reader :error

      # Initializes a new Decision
      #
      # @param [Object] token audit credential
      # @param [Symbol] verdict :approved or :rejected
      # @param [Boolean] performed whether this caller issued the decision
      # @param [HTTP::Response, nil] response
      # @param [StandardError, nil] error
      def initialize(token:, verdict:, performed:, response: nil, error: nil)
        @token     = token
        @verdict   = verdict
        @performed = performed
        @response  = response
        @error     = error
      end

      # Checks if the recorded verdict is :approved
      #
      # @return [Boolean]
      def approved?
        @verdict.eql?(:approved)
      end

      # Checks if the recorded verdict is :rejected
      #
      # @return [Boolean]
      def rejected?
        @verdict.eql?(:rejected)
      end

      # Checks if this caller is the one who actually issued the decision
      # (and sent the pending request, when approved)
      #
      # @return [Boolean]
      def performed?
        @performed
      end

      # Builds a replay view of this decision for a caller presenting the
      # same credential again: the recorded outcome is read back as is,
      # without performing anything
      #
      # @return [Decision]
      def replay
        self.class.new(
          token:     @token,
          verdict:   @verdict,
          performed: false,
          response:  @response,
          error:     @error
        )
      end
    end

    # A paused redirect awaiting a review decision
    class Continuation
      # Returns the pending request a reviewer is asked about
      #
      # @return [HTTP::Request]
      attr_reader :request

      # Returns the redirect response which triggered the review
      #
      # @return [HTTP::Response]
      attr_reader :response

      # Returns the decision recorded for this continuation, if any
      #
      # @return [Decision, nil]
      attr_reader :decision

      # Initializes a new Continuation
      #
      # @param [HTTP::Redirector] redirector
      # @param [HTTP::Request] request
      # @param [HTTP::Response] response
      # @param [HTTP::Redirector::Hop] hop
      def initialize(redirector, request, response, hop)
        @redirector = redirector
        @request    = request
        @response   = response
        @hop        = hop
        @decision   = nil
      end

      # Checks if no decision was recorded for this continuation yet
      #
      # @return [Boolean]
      def pending?
        @decision.nil?
      end

      # Approves the pending request and resumes the original redirect
      # chain within its remaining hops budget
      #
      # @param [Object] token audit credential (single use)
      # @return [Decision]
      def approve(token)
        @redirector.send(:resolve, self, token, :approved)
      end

      # Rejects the pending request; it is never sent
      #
      # @param [Object] token audit credential (single use)
      # @return [Decision]
      def reject(token)
        @redirector.send(:resolve, self, token, :rejected)
      end

      # Records the decision made for this continuation
      #
      # @param [Decision] decision
      # @api private
      def close!(decision)
        @hop.transition!(decision.approved? ? :committed : :rejected)
        @decision = decision
      end
    end

    # Returns redirector policy
    #
    # @example
    #   redirector.strict # => true
    #
    # @return [Boolean]
    # @api public
    attr_reader :strict

    # Returns maximum allowed hops
    #
    # @example
    #   redirector.max_hops # => 5
    #
    # @return [Fixnum]
    # @api public
    attr_reader :max_hops

    # Initializes a new Redirector
    #
    # @example
    #   HTTP::Redirector.new(strict: true, max_hops: 5)
    #
    # @param [Boolean] strict (true) redirector hops policy
    # @param [#to_i] max_hops (5) maximum allowed amount of hops
    # @param [#call, nil] on_redirect optional redirect callback;
    #   called with the current response and the next request before every
    #   hop, and pauses the chain for review when it returns {PAUSE}
    # @api public
    # @return [HTTP::Redirector]
    def initialize(strict: true, max_hops: 5, on_redirect: nil)
      @strict      = strict
      @max_hops    = Integer(max_hops)
      @on_redirect = on_redirect

      @visited        = []
      @hops           = []
      @pending        = nil
      @decisions      = {}
      @decision_mutex = Mutex.new
    end

    # Follows redirects until non-redirect response found
    #
    # @example
    #   redirector.perform(request, response) { |req| client.perform(req) }
    #
    # @param [HTTP::Request] request
    # @param [HTTP::Response] response
    # @api public
    # @return [HTTP::Response]
    def perform(request, response, &block)
      @request   = request
      @response  = response
      @performer = block
      @visited   = []
      @hops      = [Hop.new(request, :committed)]
      @pending   = nil

      follow_redirects while REDIRECT_CODES.include?(@response.code) && @pending.nil?

      @response
    end

    # Returns the paused redirect awaiting a review decision, if any
    #
    # @return [Continuation, nil]
    # @api public
    def pending_redirect
      @pending
    end

    # Checks if the redirect chain is paused awaiting a review decision
    #
    # @return [Boolean]
    # @api public
    def pending?
      !@pending.nil?
    end

    # Returns the processing state of every hop on the redirect chain
    #
    # @return [Array<Hop>]
    # @api public
    def hops
      @hops.dup
    end

    # Returns the most recently committed hop of the redirect chain
    #
    # @return [Hop, nil]
    # @api public
    def last_committed
      @hops.reverse_each.find(&:committed?)
    end

    # Builds the loop identity of a request
    #
    # Includes verb, URI, and Cookie header so that requests to the same URL
    # with different cookies are not falsely detected as an endless loop.
    #
    # @param [HTTP::Request] request
    # @return [String]
    # @api public
    def self.visit_key(request)
      "#{request.verb} #{request.uri} #{request.headers[Headers::COOKIE]}"
    end

    private

    # Perform a single redirect step
    #
    # @api private
    # @return [void]
    def follow_redirects
      @visited << self.class.visit_key(@request)

      raise TooManyRedirectsError if too_many_hops?
      raise EndlessRedirectError  if endless_loop?

      next_request = redirect_to(redirect_uri)

      if pause_requested?(next_request)
        pause(next_request)
        return
      end

      @response.flush
      @request = next_request
      commit
    end

    # Commits the current request and performs it
    #
    # @api private
    # @return [void]
    def commit
      @hops << Hop.new(@request, :committed)
      @response = @performer.call(@request)
    end

    # Checks if the reviewer asked to pause before the next request
    #
    # @api private
    # @return [Boolean]
    def pause_requested?(next_request)
      !@on_redirect.nil? && @on_redirect.call(@response, next_request).eql?(PAUSE)
    end

    # Pauses the redirect chain before the next request is sent
    #
    # @api private
    # @return [void]
    def pause(next_request)
      hop = Hop.new(next_request, :pending)
      @hops << hop
      @pending = Continuation.new(self, next_request, @response, hop)
    end

    # Records or replays a review decision for an audit credential
    #
    # The first caller presenting a credential records the decision and
    # performs it; any other caller presenting the same credential reads
    # the recorded decision back without performing anything.
    #
    # @api private
    # @return [Decision]
    def resolve(continuation, token, verdict)
      raise ArgumentError, "audit credential must not be nil" if token.nil?

      @decision_mutex.synchronize do
        recorded = @decisions[token]
        return recorded.replay if recorded

        unless continuation.pending? && @pending.equal?(continuation)
          raise StateError, "redirect continuation is no longer pending"
        end

        decision = decide(continuation, token, verdict)
        @decisions[token] = decision
        continuation.close!(decision)
        raise decision.error if decision.error

        decision
      end
    end

    # Performs a fresh review decision on the original redirect chain
    #
    # @api private
    # @return [Decision]
    def decide(continuation, token, verdict)
      response = resume(continuation, verdict)
      Decision.new(token: token, verdict: verdict, performed: true, response: response)
    rescue => error
      Decision.new(token: token, verdict: verdict, performed: true, error: error)
    end

    # Resumes the paused redirect chain within its remaining hops budget
    #
    # @api private
    # @return [HTTP::Response, nil]
    def resume(continuation, verdict)
      @pending = nil
      return nil if verdict.eql?(:rejected)

      @request  = continuation.request
      @response = continuation.response
      @response.flush
      @response = @performer.call(@request)

      follow_redirects while REDIRECT_CODES.include?(@response.code) && @pending.nil?

      @response
    end

    # Extracts the redirect URI from the Location header
    #
    # @api private
    # @return [String, nil] URI string or nil if no Location header
    def redirect_uri
      location = @response.headers.get(Headers::LOCATION)
      location.join unless location.empty?
    end

    # Check if we reached max amount of redirect hops
    #
    # @api private
    # @return [Boolean]
    def too_many_hops?
      @max_hops.positive? && @visited.length > @max_hops
    end

    # Check if we got into an endless loop
    #
    # @api private
    # @return [Boolean]
    def endless_loop?
      @visited.count(@visited.last) > 1
    end

    # Redirect policy for follow
    #
    # @api private
    # @return [Request]
    def redirect_to(uri)
      raise StateError, "no Location header in redirect" unless uri

      verb = @request.verb
      code = @response.code

      if UNSAFE_VERBS.include?(verb) && STRICT_SENSITIVE_CODES.include?(code)
        raise StateError, "can't follow #{@response.status} redirect" if @strict

        verb = :get
      end

      verb = :get if !SEE_OTHER_ALLOWED_VERBS.include?(verb) && code.eql?(303)

      @request.redirect(uri, verb)
    end
  end
end
