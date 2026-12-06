# frozen_string_literal: true
require 'test/unit'
require 'ipaddr'

class TC_IPAddrCoverage < Test::Unit::TestCase
  Declaration = Struct.new(:network, :target, :priority, :source)

  def base_declarations
    [
      {network: "192.0.2.0/24", target: :default, priority: 0,
       source: "base"},
      {network: "192.0.2.128/25", target: :left, priority: 0,
       source: "rule-left"},
      {network: "192.0.2.128/25", target: :right, priority: 0,
       source: "rule-right"}
    ]
  end

  def test_reports_effective_boundaries_and_same_prefix_conflict
    report = IPAddr.new("192.0.2.0/24").route_coverage(base_declarations)

    assert_equal 2, report.size
    assert_equal true, report.conflict?
    assert_equal false, report.uncovered?

    first, second = report.segments
    assert_equal "192.0.2.0", first.begin_addr.to_s
    assert_equal "192.0.2.127", first.end_addr.to_s
    assert_equal :resolved, first.state
    assert_equal :default, first.target
    assert_equal ["base"], first.sources

    assert_equal "192.0.2.128", second.begin_addr.to_s
    assert_equal "192.0.2.255", second.end_addr.to_s
    assert_equal :conflict, second.state
    assert_nil second.target
    assert_nil second.selected
    assert_equal ["rule-left", "rule-right"], second.sources
    assert_equal [:left, :right], second.candidates.map(&:target)
  end

  def test_priority_breaks_the_same_prefix_conflict
    declarations = base_declarations
    declarations[2] = declarations[2].merge(priority: 1)
    report = IPAddr.new("192.0.2.0/24").coverage_report(declarations)

    first, second = report.segments
    assert_equal :default, first.target
    assert_equal :resolved, second.state
    assert_equal :right, second.target
    assert_equal ["rule-right"], second.sources
    assert_equal [], report.conflicts
  end

  def test_merge_option_only_changes_presentation
    declarations = [
      {network: "198.51.100.0/25", target: :edge, source: "one"},
      {network: "198.51.100.128/25", target: :edge, source: "two"}
    ]
    base = IPAddr.new("198.51.100.0/24")

    exact = base.coverage_report(declarations)
    merged = base.route_coverage(declarations, merge: true)

    assert_equal 2, exact.size
    assert_equal 1, merged.size
    assert_equal "198.51.100.0..198.51.100.255", merged.segments.first.range.to_s
    assert_equal ["one", "two"], merged.segments.first.sources
    assert_equal 2, merged.segments.first.parts.size
    assert_equal 2, merged.unmerged_segments.size
    assert_equal 2, merged.declarations.size

    assert_equal ["one"], merged.at("198.51.100.10").sources
    assert_equal ["two"], merged.at("198.51.100.200").sources
  end

  def test_conflict_is_independent_of_declaration_order
    forward = IPAddr.new("192.0.2.0/24").coverage_report(base_declarations)
    reverse = IPAddr.new("192.0.2.0/24").coverage_report(base_declarations.reverse)

    assert_equal conflict_signature(forward), conflict_signature(reverse)
  end

  def test_distinct_declarations_with_the_same_name_are_retained
    name = {label: "same-name"}
    declarations = [
      {network: "203.0.113.0/25", target: :edge, name: name,
       source: "first"},
      {network: "203.0.113.128/25", target: :edge, name: name,
       source: "second"}
    ]
    report = IPAddr.new("203.0.113.0/24").coverage_report(
      declarations,
      merge: true
    )

    segment = report.segments.first
    assert_equal 1, report.size
    assert_equal 2, segment.declarations.size
    assert_equal ["first", "second"], segment.sources
    refute_equal segment.declarations[0].original.object_id,
                 segment.declarations[1].original.object_id
  end

  def test_uncovered_and_object_declarations
    declarations = [
      Declaration.new("2001:db8::/126", :first, 0, "ipv6"),
    ]
    report = IPAddr.coverage_report(
      IPAddr.new("2001:db8::/125").to_range,
      declarations
    )

    assert_equal 2, report.size
    assert_equal :resolved, report.segments[0].state
    assert_equal :first, report.segments[0].target
    assert_equal :uncovered, report.segments[1].state
    assert_equal [], report.segments[1].sources
    assert_equal true, report.uncovered?
  end

  def test_include_query_remains_a_single_network_check
    assert_equal true,
      IPAddr.new("192.0.2.0/24").include?(IPAddr.new("192.0.2.128/25"))
    assert_equal false,
      IPAddr.new("192.0.2.128/25").include?(IPAddr.new("192.0.2.0/24"))
  end

  private

  def conflict_signature(report)
    report.segments.map do |segment|
      [
        segment.begin_addr.to_i,
        segment.end_addr.to_i,
        segment.state,
        segment.target,
        segment.candidates.map { |declaration|
          [declaration.source, declaration.target]
        }
      ]
    end
  end
end
