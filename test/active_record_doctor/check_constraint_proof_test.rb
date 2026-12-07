# frozen_string_literal: true

require "minitest/autorun"
require "active_record_doctor/check_constraint_proof"

class ActiveRecordDoctor::CheckConstraintProofTest < Minitest::Test
  def test_simple_is_not_null_is_proven
    assert_proven("name IS NOT NULL")
  end

  def test_quoted_and_qualified_column_is_proven
    assert_proven('"name" IS NOT NULL')
    assert_proven("`name` IS NOT NULL")
    assert_proven("[name] IS NOT NULL")
    assert_proven("public.users.name IS NOT NULL")
  end

  def test_and_with_another_condition_is_proven
    assert_proven("name IS NOT NULL AND id > 0")
    assert_proven("id > 0 AND name IS NOT NULL")
  end

  def test_or_branch_that_allows_null_is_not_proven
    refute_proven("name IS NOT NULL OR id > 0")
    refute_proven("id > 0 OR name IS NOT NULL")
    refute_proven("name IS NOT NULL OR status = 'active'")
  end

  def test_parenthesized_or_still_allows_null
    refute_proven("(name IS NOT NULL OR id > 0)")
    assert_proven("(name IS NOT NULL OR id > 0) AND name IS NOT NULL")
  end

  def test_not_is_null_is_proven
    assert_proven("NOT (name IS NULL)")
  end

  def test_is_null_alone_allows_null
    refute_proven("name IS NULL")
  end

  def test_double_negation
    assert_proven("NOT (NOT (name IS NOT NULL))")
  end

  def test_merely_mentioning_the_column_is_not_enough
    refute_proven("COALESCE(name, 'x') IS NOT NULL")
    refute_proven("LENGTH(name) > 0")
    refute_proven("name <> name")
  end

  def test_unrelated_column_does_not_protect
    refute_proven("id > 0")
    refute_proven("other IS NOT NULL")
  end

  def test_unknown_inside_not_cannot_be_proven
    # The inner expression can be TRUE, so NOT(inner) can be TRUE as well.
    refute_proven("NOT (name IS NOT NULL OR id > 0)")
  end

  def test_unknown_is_distinct_from_true_and_still_rejects_null
    # A CHECK accepts a row only when the expression is TRUE. UNKNOWN from an
    # unrecognized expression therefore rejects NULL on its own, as long as no
    # combination can produce TRUE.
    values = possible_values("LENGTH(name) > 0")
    assert_equal(
      [
        ActiveRecordDoctor::CheckConstraintProof::TRUE,
        ActiveRecordDoctor::CheckConstraintProof::FALSE,
        ActiveRecordDoctor::CheckConstraintProof::UNKNOWN
      ],
      values
    )
    refute_proven("LENGTH(name) > 0")

    # FALSE dominates AND, so the proven predicate still rejects NULL.
    assert_proven("name IS NOT NULL AND LENGTH(name) > 0")
  end

  def test_string_literal_containing_the_column_name_is_ignored
    refute_proven("status = 'name IS NOT NULL'")
  end

  def test_unparseable_expression_returns_nil
    assert_nil(possible_values("garbage ((("))
    refute(ActiveRecordDoctor::CheckConstraintProof.provably_rejects_null?("garble (((", "name"))
  end

  def test_mentions_column
    proof = ActiveRecordDoctor::CheckConstraintProof
    assert(proof.mentions_column?("LENGTH(name) > 0", "name"))
    assert(proof.mentions_column?("COALESCE(name, 'x') IS NOT NULL", "name"))
    refute(proof.mentions_column?("id > 0", "name"))
    refute(proof.mentions_column?("status = 'name'", "name"))
  end

  private

  def assert_proven(expression)
    assert(
      ActiveRecordDoctor::CheckConstraintProof.provably_rejects_null?(expression, "name"),
      "expected #{expression.inspect} to provably reject NULL for name"
    )
  end

  def refute_proven(expression)
    refute(
      ActiveRecordDoctor::CheckConstraintProof.provably_rejects_null?(expression, "name"),
      "expected #{expression.inspect} NOT to provably reject NULL for name"
    )
  end

  def possible_values(expression)
    ActiveRecordDoctor::CheckConstraintProof.possible_values_when_column_null(expression, "name")
  end
end
