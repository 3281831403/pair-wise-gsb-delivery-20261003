# frozen_string_literal: true

require "test_helper"

class TestHotSwapResource < Minitest::Test
  def setup
    destroy_all_semian_resources
  end

  def teardown
    destroy_all_semian_resources
  end

  def test_replace_keeps_old_generation_for_in_flight_requests
    old_options = circuit_breaker_options(error_threshold: 1)
    old_resource = Semian.register(:hot_swap_stock, **old_options)
    old_client = HotSwapClient.new(old_options)

    assert_equal(old_resource, old_client.semian_resource)
    assert_equal(0, old_resource.generation)

    entered = Queue.new
    release = Queue.new
    in_flight = Thread.new do
      old_resource.acquire do
        entered << true
        release.pop
      end
    end
    entered.pop

    new_options = circuit_breaker_options(error_threshold: 3)
    new_resource = Semian.replace(:hot_swap_stock, **new_options)

    assert_equal(old_resource.name, new_resource.name)
    assert_equal(1, new_resource.generation)
    assert_equal(new_resource, Semian[:hot_swap_stock])
    assert_equal(new_resource, old_client.semian_resource)
    refute_equal(old_resource, new_resource)

    old_resource.circuit_breaker.mark_failed(StandardError.new("old request failure"))
    assert_predicate(old_resource, :open?)
    refute_predicate(new_resource, :open?)

    new_client = HotSwapClient.new(new_options)
    assert_equal(new_resource, new_client.semian_resource)
    3.times { |i| new_resource.circuit_breaker.mark_failed(StandardError.new("new failure #{i}")) }
    assert_predicate(new_resource, :open?)

    release << true
    in_flight.join
    Semian.destroy(old_resource)
    assert_equal(new_resource, Semian[:hot_swap_stock])
  ensure
    release << true if release
    in_flight&.join
  end

  def test_invalid_replacement_keeps_current_registration
    options = circuit_breaker_options(error_threshold: 1)
    resource = Semian.register(:hot_swap_invalid, **options)

    assert_raises(ArgumentError) do
      Semian.replace(
        :hot_swap_invalid,
        **options.merge(error_threshold: 0, force_config_validation: true),
      )
    end

    assert_equal(resource, Semian[:hot_swap_invalid])
  end

  def test_retrieve_or_register_reuses_existing_resource
    options = circuit_breaker_options(error_threshold: 1)
    resource = Semian.register(:hot_swap_reuse, **options)

    assert_equal(resource, Semian.retrieve_or_register(:hot_swap_reuse, **options))
  end

  def test_stale_retrieve_does_not_revert_current_generation
    old_options = circuit_breaker_options(error_threshold: 1)
    Semian.register(:hot_swap_stale, **old_options)

    new_resource = Semian.replace(:hot_swap_stale, **circuit_breaker_options(error_threshold: 3))

    assert_equal(new_resource, Semian.retrieve_or_register(:hot_swap_stale, **old_options))
  end

  def test_register_with_same_name_refreshes_cached_adapter_resource
    old_options = circuit_breaker_options(error_threshold: 1)
    old_resource = Semian.register(:hot_swap_stock, **old_options)
    client = HotSwapClient.new(old_options)

    assert_equal(old_resource, client.semian_resource)

    new_resource = Semian.register(:hot_swap_stock, **circuit_breaker_options(error_threshold: 3))

    assert_equal(new_resource, Semian[:hot_swap_stock])
    assert_equal(new_resource, client.semian_resource)
  end

  def test_changed_adapter_configuration_replaces_and_does_not_revert
    old_options = circuit_breaker_options(error_threshold: 1)
    old_resource = Semian.register(:hot_swap_stock, **old_options)
    old_client = HotSwapClient.new(old_options)

    assert_equal(old_resource, old_client.semian_resource)

    new_options = circuit_breaker_options(error_threshold: 3)
    new_resource = HotSwapClient.new(new_options).semian_resource

    refute_equal(old_resource, new_resource)
    assert_equal(new_resource, Semian[:hot_swap_stock])
    assert_equal(3, new_resource.configuration[:error_threshold])

    assert_equal(new_resource, old_client.semian_resource)
    assert_equal(new_resource, Semian[:hot_swap_stock])
  end

  private

  def circuit_breaker_options(error_threshold:)
    {
      bulkhead: false,
      error_threshold: error_threshold,
      error_timeout: 1,
      success_threshold: 1,
    }
  end

  class HotSwapClient
    include Semian::Adapter

    def initialize(options)
      @options = options
    end

    def semian_identifier
      :hot_swap_stock
    end

    def raw_semian_options
      @options
    end

    def resource_exceptions
      []
    end
  end
end
