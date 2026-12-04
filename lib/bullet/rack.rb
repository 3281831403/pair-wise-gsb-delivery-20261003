# frozen_string_literal: true

require 'rack/request'
require 'json'

if RUBY_VERSION.to_i >= 4
  require 'cgi/escape'
else
  require 'cgi'
end

module Bullet
  class Rack
    include Dependency

    NONCE_MATCHER = /(script|style)-src .*'nonce-(?<nonce>[A-Za-z0-9+\/]+={0,2})'/
    DEFAULT_HTTP_HEADERS_BUDGET = 8 * 1024
    DEBUG_HEADERS_IVAR = :@__bullet_debug_headers

    def initialize(app, budget = nil, **options)
      @app = app
      @http_headers_budget = budget || option_value(options, :http_headers_budget, :http_header_budget, :budget)
      @http_headers_priority = option_value(options, :http_headers_priority, :http_header_priority, :priority)
    end

    def call(env)
      return @app.call(env) unless Bullet.enable?

      Bullet.start_request
      status, headers, response = @app.call(env)

      response_body = nil

      if Bullet.notification? || Bullet.always_append_html_body
        request = ::Rack::Request.new(env)
        if Bullet.inject_into_page? && !skip_html_injection?(request) && !file?(headers) && !sse?(headers) && !empty?(response) && status == 200
          if html_request?(headers, response)
            response_body = response_body(response)

            with_security_policy_nonce(headers) do |nonce|
              response_body = append_to_html_body(response_body, footer_note(nonce)) if Bullet.add_footer
              response_body = append_to_html_body(response_body, Bullet.gather_inline_notifications)
              if Bullet.add_footer && !Bullet.skip_http_headers
                response_body = append_to_html_body(response_body, xhr_script(nonce))
              end
            end

            headers['Content-Length'] = response_body.bytesize.to_s
          elsif !Bullet.skip_http_headers
            debug_headers = []
            debug_headers << ['X-bullet-footer-text', Bullet.footer_info.uniq] if Bullet.add_footer
            debug_headers << ['X-bullet-console-text', Bullet.text_notifications] if Bullet.console_enabled?
            debug_headers.reverse! if http_headers_priority == :console

            debug_headers.each { |header_name, header_array| set_header(headers, header_name, header_array) }
          end
        end
        Bullet.perform_out_of_channel_notifications(env)
      end
      [status, headers, response_body ? [response_body] : response]
    ensure
      Bullet.end_request
    end

    # fix issue if response's body is a Proc
    def empty?(response)
      # response may be ["Not Found"], ["Move Permanently"], etc, but
      # those should not happen if the status is 200
      return true if !response.respond_to?(:body) && !response.respond_to?(:first)

      body = response_body(response)
      body.nil? || body.empty?
    end

    def append_to_html_body(response_body, content)
      body = response_body.dup
      content = content.html_safe if content.respond_to?(:html_safe)
      if body.include?('</body>')
        position = body.rindex('</body>')
        body.insert(position, content)
      else
        body << content
      end
    end

    def footer_note(nonce = nil)
      %(<details id="bullet-footer" data-is-bullet-footer><summary>Bullet Warnings</summary><div>#{Bullet.footer_info.uniq.join('<br>')}#{footer_console_message(nonce)}</div>#{footer_style(nonce)}</details>)
    end

    # Make footer styles work with ContentSecurityPolicy style-src as self
    def footer_style(nonce = nil)
      position_css = footer_position_css
      css = <<~CSS
        details#bullet-footer {cursor: pointer; position: fixed; #{position_css}; z-index: 9999; background: #fdf2f2; color: #9b1c1c; font-size: 12px; #{footer_border_radius}; border: 1px solid #9b1c1c;}
        details#bullet-footer summary {font-weight: 600; padding: 2px 8px;}
        details#bullet-footer div {padding: 8px; border-top: 1px solid #9b1c1c;}
      CSS
      if nonce
        %(<style type="text/css" nonce="#{nonce}">#{css}</style>)
      else
        %(<style type="text/css">#{css}</style>)
      end
    end

    private

    def option_value(options, *keys)
      keys.each do |key|
        return options[key] if options.key?(key)
      end
      nil
    end

    def debug_header_keys(headers)
      keys = headers.instance_variable_get(DEBUG_HEADERS_IVAR)
      return keys if keys

      keys = []
      headers.instance_variable_set(DEBUG_HEADERS_IVAR, keys)
      keys
    rescue FrozenError, TypeError
      @debug_header_keys_fallback ||= {}
      @debug_header_keys_fallback[headers.object_id] ||= []
    end

    def header_value_bytes(value)
      value ? value.to_s.bytesize : 0
    end

    def omitted_header_name(header_name)
      name = header_name.to_s
      return if name.end_with?('-omitted')
      return "#{name}-omitted" if name.downcase.include?('footer') || name.downcase.include?('console')
    end

    def footer_position_css
      case Bullet.footer_position
      when 'bottom_left'
        'left: 0px; bottom: 0px'
      when 'bottom_right'
        'right: 0px; bottom: 0px'
      when 'top_left'
        'left: 0px; top: 0px'
      when 'top_right'
        'right: 0px; top: 0px'
      else
        'left: 0px; bottom: 0px'
      end
    end

    def footer_border_radius
      case Bullet.footer_position
      when 'bottom_left'
        'border-radius: 0px 8px 0px 0px'
      when 'bottom_right'
        'border-radius: 8px 0px 0px 0px'
      when 'top_left'
        'border-radius: 0px 0px 8px 0px'
      when 'top_right'
        'border-radius: 0px 0px 0px 8px'
      else
        'border-radius: 0px 8px 0px 0px'
      end
    end

    def set_header(headers, header_name, header_array, budget = nil, **options)
      budget = options[:budget] if options.key?(:budget)
      budget ||= http_headers_budget

      tracked_headers = debug_header_keys(headers)
      omitted_header = omitted_header_name(header_name)
      tracked_headers.delete(header_name)
      tracked_headers.delete(omitted_header) if omitted_header
      headers.delete(omitted_header) if omitted_header && headers.key?(omitted_header)

      used_bytes = tracked_headers.sum { |name| header_value_bytes(headers[name]) }
      remaining_bytes = [budget - used_bytes, 0].max

      # Keep the source array untouched: the same array can be inspected by
      # other notifiers after the HTTP headers have been trimmed.
      header_array = header_array.dup
      original_count = header_array.length

      encoded = JSON.generate(header_array)
      # The smallest fallback is the valid JSON array "[]". If the budget is
      # below that floor we still emit it rather than invalid JSON, and the
      # companion overflow count is skipped when it cannot fit.
      while encoded.bytesize > remaining_bytes && !header_array.empty?
        header_array.pop
        encoded = JSON.generate(header_array)
      end

      headers[header_name] = encoded
      tracked_headers << header_name

      omitted_count = original_count - header_array.length
      if omitted_header && omitted_count > 0
        count_value = omitted_count.to_s
        while encoded.bytesize + count_value.bytesize > remaining_bytes && !header_array.empty?
          header_array.pop
          encoded = JSON.generate(header_array)
          omitted_count += 1
          count_value = omitted_count.to_s
        end
        if encoded.bytesize + count_value.bytesize <= remaining_bytes
          headers[omitted_header] = count_value
          tracked_headers << omitted_header
        end
      end

      encoded
    end

    def http_headers_budget
      value = instance_variable_defined?(:@http_headers_budget) && @http_headers_budget ? @http_headers_budget : Bullet.http_headers_budget
      Integer(value)
    rescue ArgumentError, TypeError
      DEFAULT_HTTP_HEADERS_BUDGET
    end

    def http_headers_priority
      value = instance_variable_defined?(:@http_headers_priority) && @http_headers_priority ? @http_headers_priority : Bullet.http_headers_priority
      value.to_s.downcase.include?('console') ? :console : :footer
    end

    def skip_html_injection?(request)
      query_string = request.env['QUERY_STRING']
      return false if query_string.nil? || query_string.empty?

      params = simple_parse_query_string(query_string)
      params['skip_html_injection'] == 'true'
    end

    # Simple query string parser
    def simple_parse_query_string(query_string)
      params = {}
      query_string.split('&').each do |pair|
        key, value = pair.split('=', 2).map { |s| CGI.unescape(s) }
        params[key] = value if key && !key.empty?
      end
      params
    end

    def file?(headers)
      headers['Content-Transfer-Encoding'] == 'binary' || headers['Content-Disposition']
    end

    def sse?(headers)
      headers['Content-Type'] == 'text/event-stream'
    end

    def html_request?(headers, response)
      headers['Content-Type']&.include?('text/html') || false
    end

    def response_body(response)
      if response.respond_to?(:body)
        Array === response.body ? response.body.first : response.body
      elsif response.respond_to?(:first)
        response.first
      end
    end

    private

    def footer_console_message(nonce = nil)
      if Bullet.console_enabled?
        footer = %(<br/><span id="console-message">See 'Uniform Notifier' in JS Console for Stacktrace</span>)
        css = "details#bullet-footer #console-message {font-style: italic;}"
        style =
          if nonce
            %(<style type="text/css" nonce="#{nonce}">#{css}</style>)
          else
            %(<style type="text/css">#{css}</style>)
          end

        footer + style
      end
    end

    # Make footer work for XHR requests by appending data to the footer
    def xhr_script(nonce = nil)
      script = File.read("#{__dir__}/bullet_xhr.js")

      if nonce
        "<script type='text/javascript' nonce='#{nonce}'>#{script}</script>"
      else
        "<script type='text/javascript'>#{script}</script>"
      end
    end

    def with_security_policy_nonce(headers)
      csp = headers['Content-Security-Policy'] || headers['Content-Security-Policy-Report-Only'] || ''
      matched = csp.match(NONCE_MATCHER)
      nonce = matched[:nonce] if matched

      if nonce
        console_enabled = UniformNotifier.console
        alert_enabled = UniformNotifier.alert

        UniformNotifier.console = { attributes: { nonce: nonce } } if console_enabled
        UniformNotifier.alert = { attributes: { nonce: nonce } } if alert_enabled

        yield nonce

        UniformNotifier.console = console_enabled
        UniformNotifier.alert = alert_enabled
      else
        yield
      end
    end
  end
end
