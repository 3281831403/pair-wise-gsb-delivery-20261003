# frozen_string_literal: true

require "test/unit"
require "ipaddr"

class TC_InterfaceScope < Test::Unit::TestCase
  def setup
    @network = IPAddr.new("fe80::%west/126")
    @declarations = IPAddr::InterfaceDeclarations.new(7 => "west")
    @scope = @network.interface_scope(@declarations)
  end

  def test_legacy_to_range_keeps_zone_but_keeps_numeric_semantics
    range = @network.to_range

    assert_equal("%west", range.begin.zone_id)
    assert_equal("%west", range.end.zone_id)
    assert(range.cover?(IPAddr.new("fe80::2%east")))
    assert(range.cover?(IPAddr.new("fe80::2")))
    assert_equal(true, @network.include?(IPAddr.new("fe80::2%east")))
    assert_equal(true, @network.include?(IPAddr.new("fe80::2")))
    assert_equal(0, IPAddr.new("fe80::%west") <=> IPAddr.new("fe80::%east"))
    assert_equal(true, IPAddr.new("fe80::2%west") == IPAddr.new("fe80::2%east"))
  end

  def test_scope_accepts_declared_name_and_numeric_index
    class_scope = IPAddr.interface_scope("fe80::%west/126", @declarations)
    assert_equal(IPAddr::InterfaceScope, IPAddr::ZoneRange)
    assert_equal(:matched, class_scope.check("fe80::2%7").status)

    named = @scope.check("fe80::2%west")
    numbered = @scope.check("fe80::2%7")

    assert_equal(:matched, named.status)
    assert_equal(true, named.matched)
    assert_equal(:alias_name, named.resolution.input_kind)
    assert_equal("%west", named.resolution.requested_zone)
    assert_equal(7, named.resolution.interface_index)

    assert_equal(:matched, numbered.status)
    assert_equal(true, numbered.matched)
    assert_equal(:numeric_index, numbered.resolution.input_kind)
    assert_equal("%7", numbered.resolution.requested_zone)
    assert_equal("west", numbered.resolution.alias_name)
    assert_equal("%west", numbered.resolution.canonical_zone)
    assert_equal(true, @scope.include?(IPAddr.new("fe80::2%7")))
  end

  def test_missing_zone_unknown_alias_and_ambiguous_alias_are_distinct
    missing = @scope.check("fe80::2")
    unknown = @scope.check("fe80::2%east")

    assert_equal(:missing_zone, missing.status)
    assert_equal(false, missing.matched)
    assert_equal(:missing_zone, missing.resolution.status)

    assert_equal(:unknown_alias, unknown.status)
    assert_equal(false, unknown.matched)
    assert_equal(:alias_name, unknown.resolution.input_kind)

    conflict = IPAddr::InterfaceScope.new(@network, 7 => "west", 8 => "west")
    assert_equal(:ambiguous_alias, conflict.target.status)
    assert_equal([7, 8], conflict.target.candidate_indexes)

    ambiguous = conflict.check("fe80::2%west")
    assert_equal(:ambiguous_alias, ambiguous.status)
    assert_equal(false, ambiguous.matched)
    assert_equal(false, conflict.include?("fe80::2%west"))

    assert_equal(:matched, @scope.check!("fe80::2%7").status)
    assert_raise(IPAddr::MissingInterfaceZoneError) do
      @scope.check!("fe80::2")
    end
    assert_raise(IPAddr::UnknownInterfaceAliasError) do
      @scope.check!("fe80::2%east")
    end
    assert_raise(IPAddr::AmbiguousInterfaceAliasError) do
      conflict.check!("fe80::2%west")
    end
  end

  def test_subrange_uses_the_same_zone_interpretation
    lower, upper = @scope.split

    assert_equal("fe80::%west", lower.begin.to_s)
    assert_equal("fe80::1%west", lower.end.to_s)
    assert_equal("fe80::2%west", upper.begin.to_s)
    assert_equal("fe80::3%west", upper.end.to_s)
    assert_equal(["fe80::2%west", "fe80::3%west"], upper.to_a.map(&:to_s))
    assert_same(@declarations, upper.declarations)
    assert_equal(:matched, upper.check("fe80::3%7").status)
    assert_equal(:out_of_range, upper.check("fe80::1%west").status)
  end

  def test_checkpoint_keeps_old_snapshot_after_new_publication
    registry = IPAddr::InterfaceAliasRegistry.new(7 => "west")
    old_scope = IPAddr::InterfaceScope.new(@network, registry.current)
    checkpoint = old_scope.upper_half.checkpoint_at_offset(0, "saved")
    old_snapshot = checkpoint.scope.declarations

    registry.publish(7 => "east")
    continuation = checkpoint.resume

    assert_same(old_snapshot, checkpoint.scope.declarations)
    assert_equal({ 7 => "west" }, checkpoint.scope.declarations.to_h)
    assert_equal(["fe80::2%west", "fe80::3%west"], continuation.to_a.map(&:to_s))
    assert_equal(:matched, continuation.check("fe80::2%7").status)
    assert_equal(:unknown_alias, continuation.check("fe80::2%east").status)
    assert_equal("fe80::3%west", continuation.next.to_s)

    new_scope = IPAddr::InterfaceScope.new(
      IPAddr.new("fe80::%east/126"), registry.current
    )
    assert_equal({ 7 => "east" }, registry.current.to_h)
    assert_equal(:matched, new_scope.check("fe80::2%east").status)
    assert_equal(:matched, new_scope.check("fe80::2%7").status)
    assert_equal(:unknown_alias, new_scope.check("fe80::2%west").status)
  end

  def test_original_ipaddr_parameter_is_not_rewritten
    original = IPAddr.new("fe80::%west/126")
    before = [original.to_s, original.zone_id, original.prefix, original.to_i]

    scope = original.interface_scope(7 => "west")
    scope.check("fe80::2%7")
    scope.upper_half
    scope.checkpoint
    scope.begin.zone_id = "%changed"

    after = [original.to_s, original.zone_id, original.prefix, original.to_i]
    assert_equal(before, after)
    assert_equal("%west", original.zone_id)
    assert_not_same(original, scope.begin)
  end

  def test_declaration_input_forms_and_immutable_snapshot
    assert_equal({ 7 => "west" }, IPAddr::InterfaceDeclarations.new("7" => "west").to_h)
    assert_equal({ 7 => "west" }, IPAddr::InterfaceDeclarations.new([[7, "west"]]).to_h)
    assert_equal({ 7 => "west" }, IPAddr::InterfaceDeclarations.new("west" => 7).to_h)

    declarations = IPAddr::InterfaceDeclarations.new(7 => "west")
    assert_equal(true, declarations.index_names.frozen?)
    assert_raise(FrozenError) { declarations.index_names[8] = "east" }
    assert_raise(IPAddr::InterfaceScopeError) do
      IPAddr::InterfaceDeclarations.new([[7, "west"], [7, "east"]])
    end
  end

  def test_scope_without_declarations_matches_explicit_zone_only
    scope = IPAddr::InterfaceScope.new("fe80::%west/126")

    assert_equal(:ok, scope.target.status)
    assert_equal(true, scope.member?("fe80::2%west"))
    assert_equal(:interface_mismatch, scope.check("fe80::2%7").status)
    assert_equal(:missing_zone, scope.check("fe80::2").status)
  end
end
