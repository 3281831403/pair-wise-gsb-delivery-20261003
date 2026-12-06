# frozen_string_literal: true

require_relative "../lib/ipaddr"
require "json"

network_west = IPAddr.new("fe80::%west/126")
registry = IPAddr::InterfaceAliasRegistry.new(7 => "west")
declarations_v1 = registry.current
west_view = network_west.interface_scope(declarations_v1)

first_round = {
  view: west_view.to_h,
  checks: %w[
    fe80::2%west
    fe80::2%7
    fe80::2%east
    fe80::2
  ].map { |input| west_view.check(input).to_h }
}

back_half = west_view.upper_half
checkpoint = back_half.checkpoint_at_offset(0, "upper-half-checkpoint")

declarations_v2 = registry.publish(7 => "east")
continuation = checkpoint.resume
remaining_before_advance = continuation.to_a.map(&:to_s)
current_before_advance = continuation.current.to_s
advanced_address = continuation.next.to_s
current_after_advance = continuation.current.to_s

old_continuation_round = {
  publication: {
    previous_declaration: declarations_v1.to_h,
    published_declaration: declarations_v2.to_h
  },
  checkpoint: checkpoint.to_h,
  declaration_snapshot: checkpoint.scope.declarations.to_h,
  declaration_object_unchanged: checkpoint.scope.declarations.equal?(declarations_v1),
  remaining_from_checkpoint: remaining_before_advance,
  current_before_advance: current_before_advance,
  advanced_to: advanced_address,
  current_after_advance: current_after_advance,
  checks: {
    name_west: continuation.check("fe80::2%west").to_h,
    numeric_index_7: continuation.check("fe80::2%7").to_h,
    name_east: continuation.check("fe80::2%east").to_h,
    zoneless: continuation.check("fe80::2").to_h
  }
}

east_view = IPAddr::InterfaceScope.new(IPAddr.new("fe80::%east/126"), declarations_v2)
new_independent_round = {
  registry_current_declarations: registry.current.to_h,
  view: east_view.to_h,
  checks: {
    name_east: east_view.check("fe80::2%east").to_h,
    numeric_index_7: east_view.check("fe80::2%7").to_h,
    name_west: east_view.check("fe80::2%west").to_h,
    zoneless: east_view.check("fe80::2").to_h
  },
  west_input_under_new_declaration:
    IPAddr::InterfaceScope.new(network_west, declarations_v2).target.to_h
}

conflict_declarations = IPAddr::InterfaceDeclarations.new(
  7 => "west",
  8 => "west"
)
conflict_view = IPAddr::InterfaceScope.new(network_west, conflict_declarations)
conflict_round = {
  declarations: conflict_declarations.to_h,
  target: conflict_view.target.to_h,
  endpoint_reports: conflict_view.endpoint_reports,
  checks: {
    name_west: conflict_view.check("fe80::2%west").to_h,
    numeric_index_7: conflict_view.check("fe80::2%7").to_h,
    zoneless: conflict_view.check("fe80::2").to_h
  }
}

legacy_numeric_range = network_west.to_range
legacy_round = {
  range: "#{legacy_numeric_range.begin}..#{legacy_numeric_range.end}",
  endpoint_zones: [legacy_numeric_range.begin.zone_id, legacy_numeric_range.end.zone_id],
  east_same_numeric_value_covered_by_numeric_range:
    legacy_numeric_range.cover?(IPAddr.new("fe80::2%east")),
  zoneless_on_link_covered_by_numeric_range:
    legacy_numeric_range.cover?(IPAddr.new("fe80::2")),
  numeric_comparison_ignores_zone:
    (IPAddr.new("fe80::%west") <=> IPAddr.new("fe80::%east")),
  numeric_equality_ignores_zone:
    IPAddr.new("fe80::2%west") == IPAddr.new("fe80::2%east")
}

raise "west name must match first view" unless west_view.member?("fe80::2%west")
raise "numeric index 7 must match first view" unless west_view.member?("fe80::2%7")
raise "east must be unknown to first declaration" unless
  west_view.check("fe80::2%east").status == :unknown_alias
raise "zoneless address must not match strict interface view" if west_view.member?("fe80::2")
raise "upper half must be fe80::2/127" unless back_half.to_a.map(&:to_s) == [
  "fe80::2%west", "fe80::3%west"
]
raise "checkpoint must retain v1 declarations" unless checkpoint.scope.declarations.equal?(declarations_v1)
raise "old checkpoint must still resolve 7 as west" unless continuation.member?("fe80::2%7")
raise "old checkpoint must reject east" unless continuation.check("fe80::2%east").status == :unknown_alias
raise "new east view must use v2 declaration" unless east_view.member?("fe80::2%east")
raise "new east view must resolve numeric 7 as east" unless east_view.member?("fe80::2%7")
raise "new east view must reject west" unless east_view.check("fe80::2%west").status == :unknown_alias
raise "conflicting west alias must be ambiguous" unless conflict_view.target.status == :ambiguous_alias
raise "conflict view must not claim membership" if conflict_view.member?("fe80::2%west")
raise "legacy numeric range must still accept same value across zones" unless legacy_round[:east_same_numeric_value_covered_by_numeric_range]
raise "legacy numeric range must accept zoneless on-link value" unless legacy_round[:zoneless_on_link_covered_by_numeric_range]

output = {
  first_round: first_round,
  old_continuation_round: old_continuation_round,
  new_independent_round: new_independent_round,
  conflict_round: conflict_round,
  legacy_numeric_round: legacy_round
}

puts JSON.pretty_generate(output)
