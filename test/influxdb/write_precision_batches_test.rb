require 'minitest/autorun'

LIB_PATH = File.expand_path('../../lib', __dir__)
$LOAD_PATH.unshift(LIB_PATH) unless $LOAD_PATH.include?(LIB_PATH)
require 'influxdb-client'

# Transport double for the synchronous write seam. It records every submitted
# request exactly as the transport would see it and scripts the response (or
# raised error) per precision group. It never opens a socket.
class PrecisionTransportDouble
  FakeResponse = Struct.new(:code)
  Call = Struct.new(:precision, :payload, :bucket, :org)

  attr_reader :calls, :responses

  def initialize(responses = {})
    @calls = []
    @responses = responses
  end

  def attach(write_api)
    transport = self
    write_api.define_singleton_method(:write_raw) do |payload, precision:, bucket: nil, org: nil, **_other|
      transport.record(precision, payload, bucket, org)
      behavior = transport.responses[precision] || FakeResponse.new('204')
      raise behavior if behavior.is_a?(StandardError)

      behavior
    end
  end

  def record(precision, payload, bucket, org)
    @calls << Call.new(precision, payload, bucket, org)
  end

  def precision_sequence
    @calls.map(&:precision)
  end

  def observed_rows
    @calls.map { |call| [call.precision, call.payload.lines.map { |line| line.split.first }] }
  end
end

class WritePrecisionBatchesTest < Minitest::Test
  BUCKET = 'lab'.freeze
  ORG = 'test'.freeze

  def api(write_options: InfluxDB2::SYNCHRONOUS)
    InfluxDB2::WriteApi.new(options: { url: 'http://localhost', bucket: BUCKET, org: ORG,
                                       precision: InfluxDB2::WritePrecision::NANOSECOND },
                            write_options: write_options)
  end

  def millisecond_point
    InfluxDB2::Point.new(name: 'm', fields: { value: 1 }, time: 1_700_000_000_123,
                         precision: InfluxDB2::WritePrecision::MILLISECOND)
  end

  def nanosecond_point
    InfluxDB2::Point.new(name: 'n', fields: { value: 1 }, time: 1_700_000_000_123_456_789,
                         precision: InfluxDB2::WritePrecision::NANOSECOND)
  end

  def microsecond_raw_line
    'p,host=lab value=42i 1700000000123456'
  end

  def test_pinned_probe_scenario_split_by_point_precision
    transport = PrecisionTransportDouble.new
    write_api = api
    transport.attach(write_api)

    mixed = [
      InfluxDB2::Point.new(name: 'm', fields: { n: 1 }, time: 2, precision: 'ms'),
      InfluxDB2::Point.new(name: 'n', fields: { n: 1 }, time: 3, precision: 'ns')
    ]
    write_api.write(data: mixed, precision: InfluxDB2::WritePrecision::NANOSECOND)

    assert_equal [['ms', ['m']], ['ns', ['n']]], transport.observed_rows

    transport2 = PrecisionTransportDouble.new
    write_api2 = api
    transport2.attach(write_api2)
    same_precision = [
      InfluxDB2::Point.new(name: 'm', fields: { n: 1 }, time: 2, precision: 'ms'),
      InfluxDB2::Point.new(name: 'n', fields: { n: 1 }, time: 3, precision: 'ms')
    ]
    write_api2.write(data: same_precision, precision: InfluxDB2::WritePrecision::NANOSECOND)

    assert_equal [['ms', ['m', 'n']]], transport2.observed_rows
  end

  def test_three_groups_pair_precision_order_bytes_and_per_group_status
    failure = InfluxDB2::InfluxError.new(nil, message: 'HTTP 500 from ns group', code: '500',
                                         reference: 'temporarily unavailable', retry_after: nil)
    transport = PrecisionTransportDouble.new(
      'ms' => PrecisionTransportDouble::FakeResponse.new('204'),
      'ns' => failure,
      'us' => PrecisionTransportDouble::FakeResponse.new('204')
    )
    write_api = api
    transport.attach(write_api)

    m = millisecond_point
    n = nanosecond_point
    p = microsecond_raw_line
    result = write_api.write_precision_batches(data: [m, n, p],
                                               precision: InfluxDB2::WritePrecision::MICROSECOND,
                                               bucket: BUCKET, org: ORG)

    assert_equal %w[ms ns us], transport.precision_sequence
    assert_equal 3, transport.calls.length

    expected_ms = 'm value=1i 1700000000123'
    expected_ns = 'n value=1i 1700000000123456789'
    expected_us = microsecond_raw_line

    assert_equal expected_ms.bytes, transport.calls[0].payload.bytes
    assert_equal expected_ns.bytes, transport.calls[1].payload.bytes
    assert_equal expected_us.bytes, transport.calls[2].payload.bytes

    ns_timestamp = transport.calls[1].payload.split.last
    assert_equal '1700000000123456789', ns_timestamp
    assert_equal 19, ns_timestamp.length

    assert_equal [0], result[0].indexes
    assert_equal [1], result[1].indexes
    assert_equal [2], result[2].indexes
    assert_equal %w[ms ns us], result.batches.map(&:precision)
    assert_equal [[:success, '204'], [:failed, '500'], [:success, '204']],
                 result.outcomes.map { |outcome| [outcome.status, outcome.status_code] }
    assert_equal [['ms', :success, '204'], ['ns', :failed, '500'], ['us', :success, '204']],
                 result.statuses
    refute result.success?
    assert_equal ['ns'], result.failures.map(&:precision)
    assert_same failure, result.failures.first.error
  end

  def test_classic_write_also_splits_and_reports_all_success
    transport = PrecisionTransportDouble.new
    write_api = api
    transport.attach(write_api)

    result = write_api.write(data: [millisecond_point, nanosecond_point, microsecond_raw_line],
                             precision: InfluxDB2::WritePrecision::MICROSECOND,
                             bucket: BUCKET, org: ORG)

    assert_kind_of InfluxDB2::WriteApi::BatchWriteResult, result
    assert result.success?
    assert_equal %w[ms ns us], transport.precision_sequence
    assert_equal [['ms', ['m']], ['ns', ['n']], ['us', ['p,host=lab']]], transport.observed_rows
    assert_equal 'n value=1i 1700000000123456789', transport.calls[1].payload
  end

  def test_consecutive_same_precision_coalesce_but_never_cross_boundaries
    transport = PrecisionTransportDouble.new
    write_api = api
    transport.attach(write_api)

    m1 = InfluxDB2::Point.new(name: 'm1', fields: { value: 1 }, time: 1,
                              precision: InfluxDB2::WritePrecision::MILLISECOND)
    m2 = InfluxDB2::Point.new(name: 'm2', fields: { value: 1 }, time: 2,
                              precision: InfluxDB2::WritePrecision::MILLISECOND)
    n = InfluxDB2::Point.new(name: 'n', fields: { value: 1 }, time: 3,
                             precision: InfluxDB2::WritePrecision::NANOSECOND)
    m3 = InfluxDB2::Point.new(name: 'm3', fields: { value: 1 }, time: 4,
                              precision: InfluxDB2::WritePrecision::MILLISECOND)
    p = 'p value=1i 5'

    write_api.write(data: [m1, m2, n, m3, p],
                   precision: InfluxDB2::WritePrecision::MICROSECOND)

    assert_equal %w[ms ns ms us], transport.precision_sequence
    assert_equal "m1 value=1i 1\nm2 value=1i 2", transport.calls[0].payload
    assert_equal 'n value=1i 3', transport.calls[1].payload
    assert_equal 'm3 value=1i 4', transport.calls[2].payload
    assert_equal 'p value=1i 5', transport.calls[3].payload

    first_batch = InfluxDB2::WriteApi::PrecisionBatch.new(
      precision: 'ms', lines: ['m1 value=1i 1', 'm2 value=1i 2'], indexes: [0, 1])
    assert_equal [0, 1], first_batch.indexes
    assert_equal "m1 value=1i 1\nm2 value=1i 2", first_batch.payload
  end

  def test_uniform_precision_collection_still_single_legacy_request
    transport = PrecisionTransportDouble.new
    write_api = api
    transport.attach(write_api)

    point = InfluxDB2::Point.new(name: 'h2o').add_tag('location', 'europe').add_field('level', 2)
    hash = { name: 'h2o', tags: { host: 'aws', region: 'us' },
             fields: { level: 5, saturation: '99%' }, time: 123 }
    raw = 'h2o,location=west value=33i 15'

    write_api.write(data: [raw, nil, '', point, hash])

    assert_equal %w[ns], transport.precision_sequence
    expected = "h2o,location=west value=33i 15\nh2o,location=europe level=2i" \
               "\nh2o,host=aws,region=us level=5i,saturation=\"99%\" 123"
    assert_equal expected.bytes, transport.calls[0].payload.bytes
  end

  def test_batching_path_remains_queue_based_and_groups_by_key
    options = InfluxDB2::WriteOptions.new(write_type: InfluxDB2::WriteType::BATCHING,
                                          batch_size: 100, flush_interval: 60_000,
                                          retry_interval: 1_000, max_retries: 1)
    transport = PrecisionTransportDouble.new
    write_api = api(write_options: options)
    transport.attach(write_api)

    write_api.write(data: [millisecond_point, nanosecond_point, microsecond_raw_line],
                    precision: InfluxDB2::WritePrecision::MICROSECOND,
                    bucket: BUCKET, org: ORG)
    write_api.close!

    assert_equal %w[ms ns us], transport.precision_sequence
    assert_equal 'm value=1i 1700000000123', transport.calls[0].payload
    assert_equal 'n value=1i 1700000000123456789', transport.calls[1].payload
    assert_equal microsecond_raw_line, transport.calls[2].payload
  end

  def test_nested_arrays_flatten_in_order_as_one_uniform_batch
    transport = PrecisionTransportDouble.new
    write_api = api
    transport.attach(write_api)

    write_api.write(data: ['h2o,location=west value=33i 15',
                           ['h2o,location=west value=34i 16',
                            'h2o,location=west value=35i 17']])

    assert_equal %w[ns], transport.precision_sequence
    expected = "h2o,location=west value=33i 15\nh2o,location=west value=34i 16" \
               "\nh2o,location=west value=35i 17"
    assert_equal expected.bytes, transport.calls[0].payload.bytes
  end

  def test_single_forms_and_empty_data
    raw_transport = PrecisionTransportDouble.new
    raw_api = api
    raw_transport.attach(raw_api)
    raw_api.write(data: 'h2o,location=west value=33i 15')
    assert_equal %w[ns], raw_transport.precision_sequence
    assert_equal 'h2o,location=west value=33i 15', raw_transport.calls[0].payload

    point_transport = PrecisionTransportDouble.new
    point_api = api
    point_transport.attach(point_api)
    point_api.write(data: InfluxDB2::Point.new(name: 'only', fields: { value: 1 }, time: 9,
                                               precision: 'ms'))
    assert_equal %w[ms], point_transport.precision_sequence
    assert_equal 'only value=1i 9', point_transport.calls[0].payload

    empty_transport = PrecisionTransportDouble.new
    empty_api = api
    empty_transport.attach(empty_api)
    assert_nil empty_api.write(data: '')
    assert_nil empty_api.write(data: nil)
    assert_equal 0, empty_transport.calls.length
  end

  def test_classic_write_propagates_batch_error_like_single_request
    error = InfluxDB2::InfluxError.new(nil, message: 'unable to parse line', code: '400',
                                        reference: 'invalid', retry_after: nil)
    transport = PrecisionTransportDouble.new('ns' => error)
    write_api = api
    transport.attach(write_api)

    assert_raises InfluxDB2::InfluxError do
      write_api.write(data: 'h2o,location=west value=33i 15')
    end
    assert_equal 1, transport.calls.length
  end
end
