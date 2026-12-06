# frozen_string_literal: true
require 'test/unit'
require 'ipaddr'

class TC_IPAddrReversePlan < Test::Unit::TestCase
  FIRST_64 = "0.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2.ip6.arpa"
  SECOND_64 = "1.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2.ip6.arpa"
  THIRD_64 = "2.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2.ip6.arpa"
  FOURTH_64 = "3.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2.ip6.arpa"

  def test_reverse_network_is_exact_at_label_boundaries
    assert_equal(
      FIRST_64,
      IPAddr.new("2001:db8::/64").reverse_network,
    )
    assert_equal(
      "2.168.192.in-addr.arpa",
      IPAddr.new("192.168.2.0/24").reverse_network,
    )
    assert_equal(
      [FIRST_64, SECOND_64, THIRD_64, FOURTH_64],
      IPAddr.new("2001:db8::/62").reverse_network,
    )
    assert_equal(
      [FIRST_64, SECOND_64, THIRD_64, FOURTH_64],
      IPAddr.new("2001:db8::/62").reverse_zones,
    )
    assert_equal(
      ["2001:db8::/64", "2001:db8:0:1::/64",
       "2001:db8:0:2::/64", "2001:db8:0:3::/64"],
      IPAddr.new("2001:db8::/62").reverse_zones.map(&:cidr),
    )
  end

  def test_reverse_domain_readback_is_case_insensitive
    domain = "0.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2.ip6.arpa"
    assert_equal("2001:db8::/64", IPAddr.from_reverse(domain).cidr)
    assert_equal("2001:db8::/64", IPAddr.from_reverse(domain.upcase + ".").cidr)
    assert_equal("2001:db8::/64", IPAddr.new(domain.upcase + ".").cidr)
    assert_equal("192.168.2.0/24",
                 IPAddr.from_reverse("2.168.192.in-addr.arpa").cidr)
  end

  def test_plan_preserves_existing_delegation
    delegation = IPAddr.new("2001:db8:0:2::/64")
    plan = IPAddr.reverse_plan(
      "2001:db8::/62",
      [["2001:db8:0:2::/64", "other group"]],
    )

    assert_equal([FIRST_64, SECOND_64, FOURTH_64], plan.publish)
    assert_equal(3, plan.publish.length)
    assert_equal(1, plan.delegated.length)
    assert_equal("2001:db8:0:2::/64", plan.delegated.first.network.cidr)
    assert_equal("other group", plan.delegated.first.owner)
    assert_equal(delegation.cidr, plan.delegated.first.network.cidr)
    assert_equal(["2001:db8::/62"], plan.delegated.first.source_ids)
    assert_true(plan.verified?)
    assert_true(plan.complete?)
  end

  def test_removing_delegation_publishes_every_64
    plan = IPAddr.reverse_plan("2001:db8::/62")
    assert_equal([FIRST_64, SECOND_64, THIRD_64, FOURTH_64], plan.publish)
    assert_equal(
      ["2001:db8::/64", "2001:db8:0:1::/64",
       "2001:db8:0:2::/64", "2001:db8:0:3::/64"],
      plan.readback.map(&:cidr),
    )
    assert_empty(plan.delegated)
    assert_true(plan.complete?)
  end

  def test_adjacent_65_requests_are_coalesced
    left = IPAddr.new("2001:db8::/65")
    right = IPAddr.new("2001:db8:0:0:8000::/65")
    plan = IPAddr.reverse_plan([left, right])

    assert_equal([FIRST_64], plan.publish)
    assert_equal(["2001:db8::/64"], plan.readback.map(&:cidr))
    assert_equal(64, plan.readback.first.prefix)
    assert_equal([left.cidr, right.cidr].sort,
                 plan.publish.first.source_ids.sort)
    assert_true(plan.complete?)
  end

  def test_duplicate_and_partial_overlap_are_unioned
    requests = [
      ["2001:DB8:0:0::/64", "full"],
      ["2001:db8::/65", "first-half"],
      ["2001:db8:0:0:8000::/65", "second-half"],
      ["2001:0db8:0000:0000:0000:0000:0000:0000/64", "duplicate-full"],
    ]
    plan = IPAddr.reverse_plan(requests)

    assert_equal([FIRST_64], plan.publish)
    assert_equal(
      ["duplicate-full", "first-half", "full", "second-half"],
      plan.publish.first.source_ids,
    )
    assert_equal("2001:db8::/64", plan.readback.first.cidr)
  end

  def test_request_order_and_spelling_do_not_change_report
    left = "2001:db8::/65"
    right = "2001:db8:0:0:8000::/65"
    one = IPAddr.reverse_plan([left, right])
    two = IPAddr.reverse_plan([right, left])
    three = IPAddr.reverse_plan(["2001:0db8:0000:0000::/65",
                                 "2001:DB8:0:0:8000::/65"])

    assert_equal(one.report, two.report)
    assert_equal(one.report, three.report)
  end

  def test_fully_delegated_request_is_reported
    request = "2001:db8:0:2::/64"
    plan = IPAddr.reverse_plan(
      request,
      [[request, "other group"]],
    )

    assert_equal([], plan.publish)
    assert_equal(1, plan.delegated.length)
    assert_true(plan.request_report.first[:fully_delegated])
    assert_equal("other group", plan.delegated.first.owner)
  end
end
