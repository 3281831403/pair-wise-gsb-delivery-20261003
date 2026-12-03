# The MIT License
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
require_relative 'worker'

module InfluxDB2
  module WriteType
    SYNCHRONOUS = 1
    BATCHING = 2
  end

  # Creates write api configuration.
  #
  class WriteOptions
    # @param [WriteType] write_type: methods of write (batching, synchronous)
    # @param [Integer] batch_size: the number of data point to collect in batch
    # @param [Integer] flush_interval: flush data at least in this interval
    # @param [Integer] retry_interval: number of milliseconds to retry unsuccessful write.
    #   The retry interval is used when the InfluxDB server does not specify "Retry-After" header.
    # @param [Integer] jitter_interval: the number of milliseconds to increase the batch flush interval
    # @param [Integer] max_retries: max number of retries when write fails
    # @param [Integer] max_retry_delay: maximum delay when retrying write in milliseconds
    # @param [Integer] max_retry_time: maximum total retry timeout in milliseconds
    # @param [Integer] exponential_base: the next delay is computed using random exponential backoff as a random value
    #   within the interval retry_interval*exponential_base^(attempts-1) and retry_interval*exponential_base^(attempts).
    #   Example for retry_interval=5000, exponential_base=2, max_retry_delay=125000, total=5
    #   Retry delays are random distributed values within the ranges of
    #   [5000-10000, 10000-20000, 20000-40000, 40000-80000, 80000-125000]
    # @param [Boolean] batch_abort_on_exception: batching worker will be aborted after failed retry strategy
    def initialize(write_type: WriteType::SYNCHRONOUS, batch_size: 1_000, flush_interval: 1_000, retry_interval: 5_000,
                   jitter_interval: 0, max_retries: 5, max_retry_delay: 125_000, max_retry_time: 180_000,
                   exponential_base: 2, batch_abort_on_exception: false)
      _check_not_negative('batch_size', batch_size)
      _check_not_negative('flush_interval', flush_interval)
      _check_not_negative('retry_interval', retry_interval)
      _check_positive('jitter_interval', jitter_interval)
      _check_positive('max_retries', max_retries)
      _check_positive('max_retry_delay', max_retry_delay)
      _check_positive('max_retry_time', max_retry_time)
      _check_positive('exponential_base', exponential_base)
      @write_type = write_type
      @batch_size = batch_size
      @flush_interval = flush_interval
      @retry_interval = retry_interval
      @jitter_interval = jitter_interval
      @max_retries = max_retries
      @max_retry_delay = max_retry_delay
      @max_retry_time = max_retry_time
      @exponential_base = exponential_base
      @batch_abort_on_exception = batch_abort_on_exception
    end

    attr_reader :write_type, :batch_size, :flush_interval, :retry_interval, :jitter_interval,
                :max_retries, :max_retry_delay, :max_retry_time, :exponential_base, :batch_abort_on_exception

    def _check_not_negative(key, value)
      raise ArgumentError, "The '#{key}' should be positive or zero, but is: #{value}" if value <= 0
    end

    def _check_positive(key, value)
      raise ArgumentError, "The '#{key}' should be positive number, but is: #{value}" if value < 0
    end
  end

  SYNCHRONOUS = InfluxDB2::WriteOptions.new(write_type: WriteType::SYNCHRONOUS)

  # Settings to store default tags.
  #
  class PointSettings
    # @param [Hash] default_tags Default tags which will be added to each point written by api.
    def initialize(default_tags: nil)
      @default_tags = default_tags || {}
    end
    attr_reader :default_tags

    def add_default_tag(key, expression)
      @default_tags[key] = expression
    end

    def self.get_value(value)
      if value.start_with?('${env.')
        ENV[value[6..-2]]
      else
        value
      end
    end
  end

  DEFAULT_POINT_SETTINGS = InfluxDB2::PointSettings.new

  # Precision constants.
  #
  class WritePrecision
    SECOND = 's'.freeze
    MILLISECOND = 'ms'.freeze
    MICROSECOND = 'us'.freeze
    NANOSECOND = 'ns'.freeze

    def get_from_value(value)
      constants = WritePrecision.constants.select { |c| WritePrecision.const_get(c) == value }
      raise "The time precision #{value} is not supported." if constants.empty?

      value
    end
  end

  # Write time series data into InfluxDB.
  #
  class WriteApi < DefaultApi
    # @param [Hash] options The options to be used by the client.
    # @param [WriteOptions] write_options Write api configuration.
    # @param [PointSettings] point_settings Default tags configuration
    def initialize(options:, write_options: SYNCHRONOUS, point_settings: InfluxDB2::PointSettings.new)
      super(options: options)
      @write_options = write_options
      @point_settings = point_settings
      @closed = false
      @options[:tags].each { |key, value| point_settings.add_default_tag(key, value) } if @options.key?(:tags)
    end
    attr_reader :closed

    # Write data into specified Bucket.
    #
    # @example write(data:
    #   [
    #     {
    #       name: 'cpu',
    #       tags: { host: 'server_nl', region: 'us' },
    #       fields: {internal: 5, external: 6},
    #       time: 1422568543702900257
    #     },
    #     {name: 'gpu', fields: {value: 0.9999}}
    #   ],
    #   precision: InfluxDB2::WritePrecision::NANOSECOND,
    #   bucket: 'my-bucket',
    #   org: 'my-org'
    # )
    #
    # @example write(data: 'h2o,location=west value=33i 15')
    #
    # @example point = InfluxDB2::Point.new(name: 'h2o')
    #   .add_tag('location', 'europe')
    #   .add_field('level', 2)
    #
    # hash = { name: 'h2o', tags: { host: 'aws', region: 'us' }, fields: { level: 5, saturation: '99%' }, time: 123 }
    #
    # write(data: ['h2o,location=west value=33i 15', point, hash])
    #
    # @param [Object] data DataPoints to write into InfluxDB. The data could be represent by [Hash], [Point], [String]
    #   or by collection of these types
    # @param [WritePrecision] precision The precision for the unix timestamps within the body line-protocol
    # @param [String] bucket specifies the destination bucket for writes
    # @param [String] org specifies the destination organization for writes
    def write(data:, precision: nil, bucket: nil, org: nil)
      precision_param = precision || @options[:precision]
      bucket_param = bucket || @options[:bucket]
      org_param = org || @options[:org]
      _check('precision', precision_param)
      _check('bucket', bucket_param)
      _check('org', org_param)

      _add_default_tags(data)

      if WriteType::BATCHING == @write_options.write_type
        payload = _generate_payload(data, bucket: bucket_param, org: org_param, precision: precision_param)
        return nil if payload.nil?

        return _worker.push(payload)
      end

      batches = _build_precision_batches(data, precision_param)
      return nil if batches.empty?

      responses = batches.map do |batch|
        write_raw(batch.payload, precision: batch.precision, bucket: bucket_param, org: org_param)
      end

      return responses.first if batches.length == 1

      BatchWriteResult.new(batches.map.with_index do |batch, index|
        BatchOutcome.new(batch, BatchOutcome::SUCCESS, response: responses[index])
      end)
    end

    # Write mixed-precision data as ordered, precision-paired batches and report
    # how every batch ended.
    #
    # Each contiguous run of samples that shares one effective write precision is
    # sent as its own request. The precision paired with a batch is the precision
    # its numbers actually use: a {Point} carries its own `precision` (set through
    # {Point#initialize} or {Point#time}), while a raw line-protocol [String] and
    # a [Hash] follow the outer `precision` argument / client default. Original
    # line bytes are preserved; integer timestamps are never converted or rounded
    # to a common unit. Consecutive equal-precision samples are coalesced under
    # one explicit run-length rule, and precision boundaries never reorder the
    # submitted sequence.
    #
    # Unlike {#write}, this method records the outcome of every batch instead of
    # raising on the first failed one: the returned {BatchWriteResult} maps each
    # batch to its input indexes and exposes the actual response or error status.
    # The batching ({WriteType::BATCHING}) worker path is not used or changed.
    #
    # @example Three groups in submission order: millisecond Point m, nanosecond Point n,
    #   and a raw line p declared as microsecond by the outer precision
    #
    #   result = write_api.write_precision_batches(
    #     data: [m_point, n_point, 'p,host=lab value=42i 1700000000123456'],
    #     precision: InfluxDB2::WritePrecision::MICROSECOND,
    #     bucket: 'my-bucket', org: 'my-org')
    #   result.statuses # => [['ms', :success, '204'], ['ns', :failed, '500'], ['us', :success, '204']]
    #
    # @param [Object] data DataPoints to write into InfluxDB. The data could be represent by [Hash], [Point], [String]
    #   or by collection of these types
    # @param [WritePrecision] precision The outer precision for raw line-protocol strings and Hashes
    # @param [String] bucket specifies the destination bucket for writes
    # @param [String] org specifies the destination organization for writes
    # @return [BatchWriteResult] ordered per-batch outcomes
    def write_precision_batches(data:, precision: nil, bucket: nil, org: nil)
      precision_param = precision || @options[:precision]
      bucket_param = bucket || @options[:bucket]
      org_param = org || @options[:org]
      _check('precision', precision_param)
      _check('bucket', bucket_param)
      _check('org', org_param)

      _add_default_tags(data)
      batches = _build_precision_batches(data, precision_param)

      outcomes = batches.map do |batch|
        _submit_precision_batch(batch, bucket: bucket_param, org: org_param)
      end

      BatchWriteResult.new(outcomes)
    end

    # @return [ true ] Always true.
    def close!
      _worker.flush_all unless _worker.nil?
      @closed = true
      true
    end

    # @param [String] payload data as String
    # @param [WritePrecision] precision The precision for the unix timestamps within the body line-protocol
    # @param [String] bucket specifies the destination bucket for writes
    # @param [String] org specifies the destination organization for writes
    def write_raw(payload, precision: nil, bucket: nil, org: nil)
      precision_param = precision || @options[:precision]
      bucket_param = bucket || @options[:bucket]
      org_param = org || @options[:org]
      _check('precision', precision_param)
      _check('bucket', bucket_param)
      _check('org', org_param)

      return nil unless payload.instance_of?(String) || payload.empty?

      uri = _parse_uri('/api/v2/write')
      uri.query = URI.encode_www_form(bucket: bucket_param, org: org_param, precision: precision_param.to_s)

      _post_text(payload, uri)
    end

    # A contiguous, ordered run of rendered lines that share one effective write
    # precision. The payload bytes are paired with `precision` for the request.
    class PrecisionBatch
      attr_reader :precision, :lines, :indexes, :positions, :entries

      # @param [String] precision the transport precision for every line in the batch
      # @param [Array<String>] lines the rendered line-protocol lines in submission order
      # @param [Array<Integer>] indexes the top-level input indexes covered by the batch
      # @param [Array<Integer>] positions the flat leaf positions covered by the batch
      # @param [Array<Object>] entries the original input entries (Point, String or Hash)
      def initialize(precision:, lines:, indexes:, positions: [], entries: [])
        @precision = precision
        @lines = lines
        @indexes = indexes
        @positions = positions
        @entries = entries
      end

      # The request body: the batch lines joined with the same separator used by
      # the historical collection payload.
      def payload
        @payload ||= @lines.join("\n".freeze)
      end

      def size
        @lines.length
      end
      alias length size
      alias count size

      def to_h
        { precision: @precision, payload: payload, lines: @lines.dup,
          indexes: @indexes.dup, positions: @positions.dup }
      end
    end

    # The recorded outcome of submitting one {PrecisionBatch}. A successful
    # batch keeps the actual transport response; a failed batch keeps the raised
    # error and its status code without discarding the other batches.
    class BatchOutcome
      SUCCESS = :success.freeze
      FAILED = :failed.freeze

      attr_reader :batch, :status, :response, :error

      def initialize(batch, status, response: nil, error: nil)
        @batch = batch
        @status = status
        @response = response
        @error = error
      end

      def success?
        @status == SUCCESS
      end

      def failed?
        !success?
      end

      def precision
        @batch.precision
      end

      def payload
        @batch.payload
      end

      def indexes
        @batch.indexes
      end

      # Status taken from the batch's own actual response or error, never from
      # another batch.
      def status_code
        code = @error.code if @error.respond_to?(:code)
        return code unless code.nil? || code.to_s.empty?

        @response&.code
      end

      def to_h
        { precision: precision, indexes: indexes, status: @status,
          status_code: status_code, payload: payload, error: @error&.message }
      end
    end

    # Ordered reconciliation report for a mixed-precision write. Outcomes are
    # stored in submission order, so each batch can be mapped back to its inputs
    # and to how its own submission ended.
    class BatchWriteResult
      include Enumerable

      attr_reader :outcomes

      def initialize(outcomes)
        @outcomes = outcomes
      end

      def batches
        @outcomes.map(&:batch)
      end

      def each(&block)
        return enum_for(:each) unless block_given?

        @outcomes.each(&block)
      end

      def size
        @outcomes.length
      end
      alias length size

      def [](index)
        @outcomes[index]
      end

      def success?
        @outcomes.all?(&:success?)
      end

      def failed?
        !success?
      end

      def failures
        @outcomes.reject(&:success?)
      end

      # Compact ordered view: `[precision, status, status_code]` per batch.
      def statuses
        @outcomes.map { |outcome| [outcome.precision, outcome.status, outcome.status_code] }
      end

      def to_a
        @outcomes.dup
      end

      def to_h
        { success: success?, batches: @outcomes.map(&:to_h) }
      end
    end

    # Item for batching queue
    class BatchItem
      def initialize(key, data)
        @key = key
        @data = data
      end
      attr_reader :key, :data
    end

    # Key for batch item
    class BatchItemKey
      def initialize(bucket, org, precision = DEFAULT_WRITE_PRECISION)
        @bucket = bucket
        @org = org
        @precision = precision
      end
      attr_reader :bucket, :org, :precision

      def ==(other)
        @bucket == other.bucket && @org == other.org && @precision == other.precision
      end

      alias eql? ==

      def hash
        @bucket.hash ^ @org.hash ^ @precision.hash # XOR
      end
    end

    private

    WORKER_MUTEX = Mutex.new
    def _worker
      return nil unless @write_options.write_type == WriteType::BATCHING

      return @worker if @worker

      WORKER_MUTEX.synchronize do
        # this return is necessary because the previous mutex holder
        # might have already assigned the @worker
        return @worker if @worker

        @worker = Worker.new(self, @write_options)
      end
    end

    def _add_default_tags(data)
      default_tags = @point_settings.default_tags

      default_tags.each do |key, expression|
        value = PointSettings.get_value(expression)
        _add_default_tag(data, key, value)
      end
    end

    def _add_default_tag(data, key, value)
      if data.is_a?(Point)
        data.add_tag(key, value)
      elsif data.is_a?(Hash)
        data[:tags][key] = value
      elsif data.respond_to? :map
        data.map do |item|
          _add_default_tag(item, key, value)
        end.reject(&:nil?)
      end
    end

    def _generate_payload(data, precision: nil, bucket: nil, org: nil)
      if data.nil?
        nil
      elsif data.is_a?(Point)
        _generate_payload(data.to_line_protocol, bucket: bucket, org: org, precision: data.precision ||
            DEFAULT_WRITE_PRECISION)
      elsif data.is_a?(String)
        if data.empty?
          nil
        elsif @write_options.write_type == WriteType::BATCHING
          BatchItem.new(BatchItemKey.new(bucket, org, precision), data)
        else
          data
        end
      elsif data.is_a?(Hash)
        _generate_payload(Point.from_hash(data), bucket: bucket, org: org, precision: precision)
      elsif data.respond_to? :map
        payloads = data.map do |item|
          _generate_payload(item, bucket: bucket, org: org, precision: precision)
        end.reject(&:nil?)
        if @write_options.write_type == WriteType::BATCHING
          payloads
        else
          payloads.join("\n".freeze)
        end
      end
    end

    # Flatten the ordered input into rendered segments, each carrying the
    # precision its bytes must be interpreted with.
    def _build_precision_batches(data, outer_precision)
      segments = []
      position = 0

      if data.is_a?(Array)
        data.each_with_index do |item, index|
          position = _collect_precision_segments(item, outer_precision, index, position, segments)
        end
      else
        _collect_precision_segments(data, outer_precision, 0, position, segments)
      end

      runs = []
      segments.each do |segment|
        if runs.last && runs.last[:precision] == segment[:precision]
          run = runs.last
          run[:lines] << segment[:line]
          run[:indexes] << segment[:index]
          run[:positions] << segment[:position]
          run[:entries] << segment[:entry]
        else
          runs << { precision: segment[:precision], lines: [segment[:line]],
                    indexes: [segment[:index]], positions: [segment[:position]],
                    entries: [segment[:entry]] }
        end
      end

      runs.map do |run|
        PrecisionBatch.new(precision: run[:precision], lines: run[:lines],
                           indexes: run[:indexes].uniq, positions: run[:positions],
                           entries: run[:entries])
      end
    end

    def _collect_precision_segments(item, outer_precision, source_index, position, segments)
      case item
      when nil
        position
      when Point
        line = item.to_line_protocol
        return position if line.nil? || line.empty?

        segments << { line: line, precision: item.precision || DEFAULT_WRITE_PRECISION,
                      index: source_index, position: position, entry: item }
        position + 1
      when String
        return position if item.empty?

        segments << { line: item, precision: outer_precision, index: source_index,
                      position: position, entry: item }
        position + 1
      when Hash
        point = Point.from_hash(item)
        line = point.to_line_protocol
        return position if line.nil? || line.empty?

        segments << { line: line, precision: outer_precision, index: source_index,
                      position: position, entry: item }
        position + 1
      else
        if item.respond_to?(:each_with_index)
          item.each_with_index do |child, _child_index|
            position = _collect_precision_segments(child, outer_precision, source_index, position, segments)
          end
        elsif item.respond_to?(:map)
          item.map do |child|
            position = _collect_precision_segments(child, outer_precision, source_index, position, segments)
          end
        end
        position
      end
    end

    def _submit_precision_batch(batch, bucket:, org:)
      response = write_raw(batch.payload, precision: batch.precision, bucket: bucket, org: org)
      BatchOutcome.new(batch, BatchOutcome::SUCCESS, response: response)
    rescue StandardError => error
      BatchOutcome.new(batch, BatchOutcome::FAILED, error: error)
    end
  end
end
