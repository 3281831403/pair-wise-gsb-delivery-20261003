# frozen_string_literal: true

require 'set'
require 'thread'

module Bullet
  class NotificationCollector
    attr_reader :collection, :groups, :request_id
    attr_accessor :url

    class << self
      def normalize_source(callers)
        normalize_callers(callers).join("\n")
      end

      def normalize_callers(callers)
        Array(callers).map { |caller| normalize_caller(caller) }
      end

      def normalize_caller(caller)
        if caller.respond_to?(:absolute_path) || caller.respond_to?(:path)
          path = caller.respond_to?(:absolute_path) ? caller.absolute_path : nil
          path ||= caller.path if caller.respond_to?(:path)
          label = caller.base_label if caller.respond_to?(:base_label)
          label ||= caller.label if caller.respond_to?(:label)

          path = path.to_s
          return "#{path}:in `#{label}'" if label && !label.to_s.empty?
          return path
        end

        source = caller.to_s
        source = source.sub(/:\d+:in /, ':in ')
        source.sub(/\A(.+):\d+\z/, '\1')
      end

      def report
        @report ||= NotificationReport.new
      end

      def record(collector)
        report.add(collector.request_snapshot)
      end

      def reset_report!
        @report = NotificationReport.new
        @next_request_id = 0
      end

      def next_request_id
        mutex.synchronize do
          @next_request_id ||= 0
          @next_request_id += 1
        end
      end

      private

      def mutex
        @mutex ||= Mutex.new
      end
    end

    def initialize(options = nil, sample_limit: nil, request_id: nil, **kwargs)
      options ||= {}
      sample_limit = options.fetch(:sample_limit, sample_limit)
      sample_limit = kwargs[:sample_limit] unless kwargs[:sample_limit].nil?
      request_id = options.fetch(:request_id, request_id)
      @sample_limit =
        if sample_limit.nil?
          nil
        else
          Integer(sample_limit)
        end
      @request_id = request_id || self.class.next_request_id
      @completed = false
      reset
    end

    def sample_limit
      @sample_limit
    end

    def sample_limit=(limit)
      @sample_limit = limit.nil? ? nil : Integer(limit)
    end

    def reset
      @collection = Set.new
      @groups = {}
      @completed = false
    end

    def add(value, source = nil, callers: nil)
      @collection << value

      raw_source = callers || source
      raw_source = notification_source(value) if raw_source.nil?
      normalized_source = self.class.normalize_source(raw_source)
      group = @groups[value] ||= new_group(value)

      add_source(group, normalized_source, raw_source)
      group[:count] += 1
      value.request_statistics = group_detail(group) if value.respond_to?(:request_statistics=)
      value
    end

    def notifications_present?
      !@collection.empty?
    end

    def details
      @groups.values.map { |group| group_detail(group) }
    end

    alias statistics details
    alias source_statistics details

    def details_for(value)
      group = @groups[value]
      group && group_detail(group)
    end

    alias detail_for details_for

    def sources
      details.flat_map { |detail| detail[:sources] }
    end

    alias samples sources
    alias retained_sources sources

    def overflow
      details.flat_map { |detail| detail[:overflow] }
    end

    alias overflow_records overflow

    def source_counts
      details.each_with_object({}) do |detail, counts|
        (detail[:sources] + detail[:overflow]).each do |source|
          counts[source[:key] || source[:source]] = source[:count]
        end
      end
    end

    alias counts source_counts

    def counts_by_notification
      details.each_with_object({}) do |detail, counts|
        counts[detail[:key]] = detail[:source_counts]
      end
    end

    def source_count(source)
      normalized_source = self.class.normalize_source(source)
      source_counts[normalized_source] || 0
    end

    def report
      request_snapshot
    end

    def request_snapshot
      request_details = details
      request_sources = request_details.flat_map { |detail| detail[:sources] }
      request_overflow = request_details.flat_map { |detail| detail[:overflow] }

      {
        request_id: @request_id,
        id: @request_id,
        url: @url,
        sample_limit: @sample_limit,
        completed: @completed,
        details: request_details,
        notifications: request_details,
        sources: request_sources,
        overflow: request_overflow,
        overflow_records: request_overflow,
        source_counts: source_counts,
        counts_by_notification: counts_by_notification,
        count: request_details.sum { |detail| detail[:count] },
        notification_count: request_details.length
      }
    end

    def finalize!
      return if @completed

      @completed = true
      self.class.record(self)
    end

    def completed?
      @completed
    end

    private

    def new_group(value)
      {
        notification: value,
        count: 0,
        sources: [],
        source_index: {},
        overflow: [],
        overflow_index: {}
      }
    end

    def notification_source(value)
      return value.callers if value.respond_to?(:callers)

      []
    end

    def add_source(group, normalized_source, raw_source)
      retained = @sample_limit.nil? || group[:sources].length < @sample_limit
      collection = retained ? group[:sources] : group[:overflow]
      index = retained ? group[:source_index] : group[:overflow_index]

      source = index[normalized_source]
      unless source
        source = {
          key: normalized_source,
          source: normalized_source,
          normalized: self.class.normalize_callers(raw_source),
          stack: Array(raw_source).dup,
          sample: Array(raw_source).dup,
          count: 0,
          request_id: @request_id,
          retained: retained
        }
        index[normalized_source] = source
        collection << source
      end

      source[:count] += 1
    end

    def group_detail(group)
      value = group[:notification]
      retained_sources = group[:sources].map { |source| source_snapshot(source) }
      overflow_sources = group[:overflow].map { |source| source_snapshot(source) }
      source_counts = retained_sources.each_with_object({}) do |source, counts|
        counts[source[:key]] = source[:count]
      end

      {
        key: notification_key(value),
        type: notification_type(value),
        base_class: value.base_class,
        associations: value.associations,
        path: value.path,
        title: value.title,
        count: group[:count],
        sources: retained_sources,
        samples: retained_sources,
        retained_sources: retained_sources,
        overflow: overflow_sources,
        overflow_records: overflow_sources,
        overflow_count: overflow_sources.sum { |source| source[:count] },
        source_counts: source_counts,
        sample_limit: @sample_limit,
        request_id: @request_id
      }
    end

    def source_snapshot(source)
      {
        key: source[:key],
        source: source[:source],
        normalized: source[:normalized].dup,
        count: source[:count],
        occurrences: source[:count],
        stack: source[:stack].dup,
        sample: source[:sample].dup,
        backtrace: source[:stack].dup,
        request_id: @request_id,
        retained: source[:retained]
      }
    end

    def notification_type(value)
      value.class.to_s.split('::').last
    end

    def notification_key(value)
      [notification_type(value), value.base_class, value.associations.map(&:inspect)]
    end
  end

  class NotificationReport
    include Enumerable

    def initialize
      @requests = {}
      @order = []
      @mutex = Mutex.new
    end

    def add(snapshot)
      request_id = snapshot[:request_id]
      @mutex.synchronize do
        @order << request_id unless @requests.key?(request_id)
        @requests[request_id] = snapshot
      end
    end

    def requests
      @order.map { |request_id| @requests[request_id] }
    end

    alias notifications requests

    def request_ids
      @order.dup
    end

    def entries
      requests.flat_map do |request|
        (request[:sources] + request[:overflow]).map do |source|
          source.merge(request_id: request[:request_id])
        end
      end
    end

    def source_counts
      requests.each_with_object({}) do |request, counts|
        counts[request[:request_id]] = request[:source_counts]
      end
    end

    alias counts_by_request source_counts

    def each(&block)
      requests.each(&block)
    end

    def first
      requests.first
    end

    def last
      requests.last
    end

    def empty?
      requests.empty?
    end

    def length
      requests.length
    end

    alias size length
    alias count length

    def [](key)
      if key.is_a?(Symbol) || key.is_a?(String)
        case key.to_sym
        when :requests, :notifications
          requests
        when :entries
          entries
        when :source_counts, :counts_by_request
          source_counts
        when :request_ids
          request_ids
        end
      elsif key.is_a?(Integer)
        @requests[key] || @order[key] && @requests[@order[key]]
      end
    end

    def keys
      %i[requests entries source_counts request_ids]
    end

    def to_h
      {
        requests: requests,
        entries: entries,
        source_counts: source_counts,
        request_ids: request_ids
      }
    end
  end
end
