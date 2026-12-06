# frozen_string_literal: true
require 'test/unit'
require 'ipaddr'

class TC_IPAddr_CIDRSet < Test::Unit::TestCase
  def build_set
    set = IPAddr::CIDRSet.new
    set.register("net-a", "192.0.2.0/24")
    set.register("net-b", "192.0.2.128/25")
    set.register("net-c", "192.0.2.128/25")
    set.exclude("res-1", "192.0.2.0/26")
    set.exclude("res-2", "192.0.2.128/27")
    set.exclude("res-3", "203.0.113.0/24")
    set.exclude("res-4", "192.0.2.128/27")
    set
  end

  def build_set_reordered
    set = IPAddr::CIDRSet.new
    set.exclude("res-4", "192.0.2.128/27")
    set.exclude("res-3", "203.0.113.0/24")
    set.exclude("res-2", "192.0.2.128/27")
    set.exclude("res-1", "192.0.2.0/26")
    set.register("net-c", "192.0.2.128/25")
    set.register("net-b", "192.0.2.128/25")
    set.register("net-a", "192.0.2.0/24")
    set
  end

  def test_minimal_coverage_after_subtraction
    coverage = build_set.coverage
    assert_equal(["192.0.2.64/26", "192.0.2.160/27", "192.0.2.192/26"], coverage.cidrs)
    assert_equal(false, coverage.empty?)
  end

  def test_coverage_is_order_independent
    assert_equal(build_set.coverage.cidrs, build_set_reordered.coverage.cidrs)
    assert_equal(build_set.coverage.sources, build_set_reordered.coverage.sources)
  end

  def test_block_sources
    coverage = build_set.coverage
    assert_equal(["net-a"], coverage.sources["192.0.2.64/26"])
    assert_equal(["net-a", "net-b", "net-c"], coverage.sources["192.0.2.160/27"])
    assert_equal(["net-a", "net-b", "net-c"], coverage.sources["192.0.2.192/26"])
  end

  def test_explain_covered_address
    explanation = build_set.coverage.explain("192.0.2.160")
    assert_equal(:covered, explanation.status)
    assert_equal(true, explanation.covered?)
    assert_equal(false, explanation.excluded?)
    assert_equal(["net-a", "net-b", "net-c"], explanation.registration_ids)
    assert_equal([], explanation.exclusion_ids)
  end

  def test_explain_excluded_address_keeps_all_exclusion_sources
    explanation = build_set.coverage.explain("192.0.2.129")
    assert_equal(:excluded, explanation.status)
    assert_equal(true, explanation.excluded?)
    assert_equal(["net-a", "net-b", "net-c"], explanation.registration_ids)
    assert_equal(["res-2", "res-4"], explanation.exclusion_ids)
  end

  def test_explain_unregistered_address
    explanation = build_set.coverage.explain("198.51.100.7")
    assert_equal(:unregistered, explanation.status)
    assert_equal(true, explanation.unregistered?)
    assert_equal([], explanation.registration_ids)
    assert_equal([], explanation.exclusion_ids)
  end

  def test_missed_exclusions
    missed = build_set.coverage.missed_exclusions
    assert_equal(["res-3"], missed.map(&:id))
    assert_equal("203.0.113.0/24", missed.first.cidr)
  end

  def test_ipv6_minimal_coverage_merges_adjacent_registrations
    set = IPAddr::CIDRSet.new
    set.register("v6-a", "2001:db8::/64")
    set.register("v6-b", "2001:db8:0:1::/64")
    coverage = set.coverage
    assert_equal(["2001:db8::/63"], coverage.cidrs)
    assert_equal(["v6-a", "v6-b"], coverage.sources["2001:db8::/63"])
    assert_equal([], coverage.missed_exclusions)

    first_half = coverage.explain("2001:db8::1")
    assert_equal(:covered, first_half.status)
    assert_equal(["v6-a"], first_half.registration_ids)

    second_half = coverage.explain("2001:db8:0:1::1")
    assert_equal(:covered, second_half.status)
    assert_equal(["v6-b"], second_half.registration_ids)
  end

  def test_family_with_no_registrations_explains_as_unregistered
    set = IPAddr::CIDRSet.new
    set.register("v6-a", "2001:db8::/64")
    set.register("v6-b", "2001:db8:0:1::/64")
    coverage = set.coverage
    assert(coverage.blocks.all?(&:ipv6?))

    explanation = coverage.explain("192.0.2.1")
    assert_equal(:unregistered, explanation.status)
    assert_equal([], explanation.registration_ids)
    assert_equal([], explanation.exclusion_ids)
  end

  def test_exclusions_do_not_convert_across_families
    set = IPAddr::CIDRSet.new
    set.register("net-a", "192.0.2.0/24")
    set.exclude("v6-res", "2001:db8::/64")
    coverage = set.coverage
    assert_equal(["192.0.2.0/24"], coverage.cidrs)
    assert_equal(["v6-res"], coverage.missed_exclusions.map(&:id))
  end

  def test_include_is_unaffected
    net = IPAddr.new("192.0.2.0/24")
    assert_equal(true, net.include?(IPAddr.new("192.0.2.5")))
    assert_equal(false, net.include?(IPAddr.new("192.0.3.5")))
  end
end
