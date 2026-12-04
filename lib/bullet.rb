# frozen_string_literal: true

require 'active_support/core_ext/string/inflections'
require 'active_support/core_ext/module/delegation'
require 'set'
require 'uniform_notifier'
require 'bullet/ext/object'
require 'bullet/ext/string'
require 'bullet/dependency'
require 'bullet/stack_trace_filter'

module Bullet
  extend Dependency

  autoload :ActiveRecord, "bullet/#{active_record_version}" if active_record?
  autoload :Mongoid, "bullet/#{mongoid_version}" if mongoid?
  autoload :Rack, 'bullet/rack'
  autoload :ActiveJob, 'bullet/active_job'
  autoload :Notification, 'bullet/notification'
  autoload :Detector, 'bullet/detector'
  autoload :Registry, 'bullet/registry'
  autoload :NotificationCollector, 'bullet/notification_collector'
  autoload :ProfileReport, 'bullet/profile_report'
  autoload :ProfileEntry, 'bullet/notification_collector'

  if defined?(Rails::Railtie)
    class BulletRailtie < Rails::Railtie
      initializer 'bullet.add_middleware', after: :load_config_initializers do |app|
        if defined?(ActionDispatch::ContentSecurityPolicy::Middleware) && Rails.application.config.content_security_policy && !app.config.api_only
          app.middleware.insert_before ActionDispatch::ContentSecurityPolicy::Middleware, Bullet::Rack
        else
          app.middleware.use Bullet::Rack
        end
      end
    end
  end

  ProfileFrame =
    Struct.new(:name, :path, :collector, :standalone, :retain_on_error, :owns_request, keyword_init: true)

  class << self
    attr_writer :n_plus_one_query_enable,
                :unused_eager_loading_enable,
                :counter_cache_enable,
                :stacktrace_includes,
                :stacktrace_excludes,
                :skip_html_injection,
                :footer_position
    attr_reader :safelist
    attr_accessor :add_footer,
                  :orm_patches_applied,
                  :skip_http_headers,
                  :always_append_html_body,
                  :skip_user_in_notification

    available_notifiers =
      UniformNotifier::AVAILABLE_NOTIFIERS.select { |notifier| notifier != :raise }
                                          .map { |notifier| "#{notifier}=" }
    available_notifiers_options = { to: UniformNotifier }
    delegate(*available_notifiers, **available_notifiers_options)

    def raise=(should_raise)
      UniformNotifier.raise = (should_raise ? Notification::UnoptimizedQueryError : false)
    end

    DETECTORS = [
      Bullet::Detector::NPlusOneQuery,
      Bullet::Detector::UnusedEagerLoading,
      Bullet::Detector::CounterCache
    ].freeze

    def enable=(enable)
      @enable = enable

      if enable?
        reset_safelist
        unless orm_patches_applied
          self.orm_patches_applied = true
          Bullet::Mongoid.enable if mongoid?
          Bullet::ActiveRecord.enable if active_record?
        end
      end
    end

    alias enabled= enable=

    def enable?
      !!@enable
    end

    alias enabled? enable?

    # Rails.root might be nil if `railties` is a dependency on a project that does not use Rails
    def app_root
      @app_root ||= (defined?(::Rails.root) && !::Rails.root.nil? ? Rails.root.to_s : Dir.pwd).to_s
    end

    def n_plus_one_query_enable?
      enable? && (@n_plus_one_query_enable.nil? ? true : @n_plus_one_query_enable)
    end

    def unused_eager_loading_enable?
      enable? && (@unused_eager_loading_enable.nil? ? true : @unused_eager_loading_enable)
    end

    def counter_cache_enable?
      enable? && (@counter_cache_enable.nil? ? true : @counter_cache_enable)
    end

    def stacktrace_includes
      @stacktrace_includes ||= []
    end

    def stacktrace_excludes
      @stacktrace_excludes ||= []
    end

    def add_safelist(options)
      reset_safelist
      @safelist[options[:type]][options[:class_name]] ||= []
      @safelist[options[:type]][options[:class_name]] << options[:association].to_sym
    end

    def delete_safelist(options)
      reset_safelist
      @safelist[options[:type]][options[:class_name]] ||= []
      @safelist[options[:type]][options[:class_name]].delete(options[:association].to_sym)
      @safelist[options[:type]].delete_if { |_key, val| val.empty? }
    end

    def get_safelist_associations(type, class_name)
      Array.wrap(@safelist[type][class_name]).flat_map { |a| [a, a.to_s] }
    end

    def reset_safelist
      @safelist ||= { n_plus_one_query: {}, unused_eager_loading: {}, counter_cache: {} }
    end

    def clear_safelist
      @safelist = nil
    end

    def bullet_logger=(active)
      if active
        require 'fileutils'
        FileUtils.mkdir_p(app_root + '/log')
        bullet_log_file = File.open("#{app_root}/log/bullet.log", 'a+')
        bullet_log_file.sync = true
        UniformNotifier.customized_logger = bullet_log_file
      end
    end

    def debug(title, message)
      puts "[Bullet][#{title}] #{message}" if ENV['BULLET_DEBUG'] == 'true'
    end

    # Fiber storage reaches child fibers; start_request gives each request its own, and the owner check keeps it off new threads.
    def state
      unless Fiber.respond_to?(:[])
        return Thread.current.thread_variable_get(:bullet_state) || Thread.current.thread_variable_set(:bullet_state, {})
      end

      current = Fiber[:bullet_state]
      return current if current && current[:owner].equal?(Thread.current)

      Fiber[:bullet_state] = { owner: Thread.current }
    end

    def start_request
      if Fiber.respond_to?(:[])
        Fiber[:bullet_state] = state.slice(:owner)
      end
      Bullet.state[:bullet_start] = true
      Bullet.state[:bullet_notification_collector] = Bullet::NotificationCollector.new
      Bullet.state[:bullet_profile_stack] = []

      Bullet.state[:bullet_object_associations] = Bullet::Registry::Base.new
      Bullet.state[:bullet_call_object_associations] = Bullet::Registry::Base.new
      Bullet.state[:bullet_possible_objects] = Bullet::Registry::Object.new
      Bullet.state[:bullet_impossible_objects] = Bullet::Registry::Object.new
      Bullet.state[:bullet_inversed_objects] = Bullet::Registry::Base.new
      Bullet.state[:bullet_eager_loadings] = Bullet::Registry::Association.new
      Bullet.state[:bullet_call_stacks] = Bullet::Registry::CallStack.new

      unless Bullet.state[:bullet_counter_possible_objects]
        Bullet.state[:bullet_counter_possible_objects] = Bullet::Registry::Object.new
      end

      unless Bullet.state[:bullet_counter_impossible_objects]
        Bullet.state[:bullet_counter_impossible_objects] = Bullet::Registry::Object.new
      end
    end

    def end_request
      Bullet.state[:bullet_start] = nil
      Bullet.state[:bullet_notification_collector] = nil
      Bullet.state[:bullet_profile_stack] = nil

      Bullet.state[:bullet_object_associations] = nil
      Bullet.state[:bullet_call_object_associations] = nil
      Bullet.state[:bullet_possible_objects] = nil
      Bullet.state[:bullet_impossible_objects] = nil
      Bullet.state[:bullet_inversed_objects] = nil
      Bullet.state[:bullet_eager_loadings] = nil

      Bullet.state[:bullet_counter_possible_objects] = nil
      Bullet.state[:bullet_counter_impossible_objects] = nil
    end

    def start?
      enable? && Bullet.state[:bullet_start]
    end

    def pause
      Bullet.state[:bullet_start] = false
    end

    def resume
      Bullet.state[:bullet_start] = true
    end

    def paused?
      enable? && !Bullet.state[:bullet_start]
    end

    def skip
      bullet_was_started = start?
      pause if bullet_was_started
      yield
    ensure
      resume if bullet_was_started
    end

    def notification_collector
      Bullet.state[:bullet_notification_collector]
    end

    def notification?
      return unless start?

      Bullet::Detector::UnusedEagerLoading.check_unused_preload_associations
      notification_collector.notifications_present?
    end

    def gather_inline_notifications
      responses = []
      for_each_active_notifier_with_notification { |notification| responses << notification.notify_inline }
      responses.join("\n")
    end

    def perform_out_of_channel_notifications(env = {})
      request_uri = build_request_uri(env)
      for_each_active_notifier_with_notification do |notification|
        notification.url = request_uri
        notification.notify_out_of_channel
      end
    end

    def footer_info
      info = []
      notification_collector.collection.each { |notification| info << notification.short_notice }
      info
    end

    def text_notifications
      info = []
      notification_collector.collection.each do |notification|
        info << notification.notification_data.values.compact.join("\n")
      end
      info
    end

    def warnings
      notification_collector.collection.each_with_object({}) do |notification, warnings|
        warning_type = notification.class.to_s.split(':').last.tableize
        warnings[warning_type] ||= []
        warnings[warning_type] << notification
      end
    end

    # Profile a block of background work.
    #
    # Nested calls form parent/child profiling scopes. A child either folds
    # its evidence into the enclosing report (+merge: true+, the default) or
    # keeps an isolated report (+standalone: true+). Folded entries keep their
    # nested scope path, and a folded child never fires its own notifications.
    #
    # Options:
    # +name+::            label of this profiling layer (the scope path element).
    # +merge+::           when false, the nested layer keeps an isolated report.
    # +retain_on_error+:: keep evidence gathered before a raised exception.
    # +report+::          return the ProfileReport instead of the block result.
    def profile(name = :profile, report: false, **options, &block)
      run_profile(name: name, report: report, **options, &block)
    end

    def console_enabled?
      UniformNotifier.active_notifiers.include?(UniformNotifier::JavascriptConsole)
    end

    def footer_position
      @footer_position || 'bottom_left'
    end

    def inject_into_page?
      return false if defined?(@skip_html_injection) && @skip_html_injection

      console_enabled? || add_footer
    end

    private

    def for_each_active_notifier_with_notification
      UniformNotifier.active_notifiers.each do |notifier|
        notification_collector.collection.each do |notification|
          notification.notifier = notifier
          yield notification
        end
      end
    end

    def build_request_uri(env)
      return "#{env['REQUEST_METHOD']} #{env['REQUEST_URI']}" if env['REQUEST_URI']

      if env['QUERY_STRING'].present?
        "#{env['REQUEST_METHOD']} #{env['PATH_INFO']}?#{env['QUERY_STRING']}"
      else
        "#{env['REQUEST_METHOD']} #{env['PATH_INFO']}"
      end
    end

    def run_profile(name:, report:, merge: true, retain_on_error: false, &block)
      return yield unless Bullet.enable?

      profile_stack.empty? ? run_root_profile(name, report, retain_on_error, block)
                           : run_nested_profile(name, report, merge, retain_on_error, block)
    end

    def run_root_profile(name, report, retain_on_error, block)
      result = nil
      owns_request = !Bullet.start?
      Bullet.start_request if owns_request
      previous_collector = Bullet.state[:bullet_notification_collector]
      begin
        frame = push_profile_frame(name, Bullet::NotificationCollector.new([name]), false, retain_on_error,
                                   owns_request)
        activate_frame(frame)
        result = block.call
        profile_report = build_report(frame, result)
        perform_notifications_with(notification_collector) if notification_collector.notifications_present?
        report ? profile_report : result
      ensure
        profile_stack.pop
        Bullet.state[:bullet_notification_collector] = previous_collector
        Bullet.end_request if owns_request
      end
    end

    def run_nested_profile(name, report, merge, retain_on_error, block)
      parent_frame = profile_stack.last
      standalone = merge == false
      frame = push_profile_frame(name, Bullet::NotificationCollector.new(parent_frame.path + [name]),
                                 standalone, retain_on_error, false)
      previous_collector = Bullet.state[:bullet_notification_collector]
      activate_frame(frame)
      result = nil
      completed = false
      begin
        result = block.call
        completed = true
      ensure
        unwind_profile_frame(frame, completed)
        Bullet.state[:bullet_notification_collector] = previous_collector
      end
      profile_report = build_report(frame, result)
      report ? profile_report : result
    end

    def unwind_profile_frame(frame, completed)
      profile_stack.pop
      return unless frame.collector.notifications_present?
      return unless completed || frame.retain_on_error

      if frame.standalone
        perform_notifications_with(frame.collector)
      else
        profile_stack.last.collector.absorb(frame.collector)
      end
    end

    def activate_frame(frame)
      Bullet.state[:bullet_notification_collector] = frame.collector
    end

    def push_profile_frame(name, collector, standalone, retain_on_error, owns_request)
      path = profile_stack.empty? ? [name] : profile_stack.last.path + [name]
      frame = Bullet::ProfileFrame.new(
        name: name,
        path: path,
        collector: collector,
        standalone: standalone,
        retain_on_error: retain_on_error,
        owns_request: owns_request
      )
      profile_stack << frame
      frame
    end

    def build_report(frame, result)
      Bullet::ProfileReport.new(frame.name, frame.collector.entries, result)
    end

    def perform_notifications_with(collector)
      previous_collector = Bullet.state[:bullet_notification_collector]
      Bullet.state[:bullet_notification_collector] = collector
      Bullet.perform_out_of_channel_notifications
    ensure
      Bullet.state[:bullet_notification_collector] = previous_collector
    end

    def profile_stack
      Bullet.state[:bullet_profile_stack] ||= []
    end
  end
end
