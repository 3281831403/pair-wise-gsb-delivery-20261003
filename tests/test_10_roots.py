"""
This script tests optional rooted matching provided by :mod:`pathspec.roots`.

The scenarios mirror a release tool that attributes entries from an offline
manifest to one of several build roots before evaluating a per-root
:class:`~pathspec.GitIgnoreSpec`. No host file-system access is performed, so
the expectations are independent of the platform running the tests.
"""
from __future__ import annotations

from itertools import (
	islice)
from random import (
	Random)
from unittest import (
	TestCase)

from pathspec import (
	GitIgnoreSpec,
	RootedCheckResult,
	RootedPathSpec,
	RootSpec)
from pathspec.roots import (
	LexicalPath,
	lex_path)


class LexPathTest(TestCase):
	"""
	The :class:`LexPathTest` class tests host-independent lexical decomposition.
	"""

	def test_drive(self):
		self.assertEqual(
			lex_path("C:/release/pkg/leaf.txt"),
			LexicalPath('drive', 'C:', ('release', 'pkg', 'leaf.txt')),
		)
		self.assertEqual(
			lex_path(r"C:\release\pkg\leaf.txt"),
			LexicalPath('drive', 'C:', ('release', 'pkg', 'leaf.txt')),
		)

	def test_unc_separator_equivalence(self):
		forward = lex_path("//lab/share/pkg/leaf.txt")
		backward = lex_path(r"\\lab\share\pkg\leaf.txt")
		self.assertEqual(forward, backward)
		self.assertEqual(
			forward,
			LexicalPath('unc', '//lab/share', ('pkg', 'leaf.txt')),
		)

	def test_relative(self):
		self.assertEqual(
			lex_path("./stage/keep/a.txt"),
			LexicalPath('relative', None, ('stage', 'keep', 'a.txt')),
		)

	def test_malformed_unc(self):
		with self.assertRaises(ValueError):
			lex_path("//only-host")


class RootedFixture(TestCase):
	"""
	The :class:`RootedFixture` class builds the three-roots release fixture used
	by the remaining tests.
	"""

	PARENT_ROOT = "C:/release/pkg"
	CHILD_ROOT = "C:/release/pkg/vendor"
	SHARE_ROOT = "//lab/share/pkg"

	def make_roots(self, *, inherit: bool) -> list[RootSpec]:
		"""
		Builds the parent, nested vendor, and UNC share roots.

		*inherit* (:class:`bool`) is whether the vendor root inherits the parent
		rules in addition to its own negation rule.

		Returns the roots (:class:`list` of :class:`.RootSpec`).
		"""
		parent = RootSpec(self.PARENT_ROOT, lines=["vendor/"], name="parent")
		vendor = RootSpec(
			self.CHILD_ROOT,
			lines=["!leaf.txt"],
			name="vendor",
			inherit=inherit,
		)
		share = RootSpec(
			self.SHARE_ROOT,
			lines=["*.tmp"],
			name="share",
			case_sensitive=True,
		)
		return [parent, vendor, share]

	def make_spec(self, *, inherit: bool) -> RootedPathSpec:
		"""
		Builds a :class:`.RootedPathSpec` from :meth:`make_roots`.
		"""
		return RootedPathSpec(self.make_roots(inherit=inherit))


class RootSelectionTest(RootedFixture):
	"""
	The :class:`RootSelectionTest` class tests root attribution decisions.
	"""

	def test_deepest_root_wins(self):
		spec = self.make_spec(inherit=False)

		parent_result = spec.check_file(f"{self.PARENT_ROOT}/top.txt")
		self.assertTrue(parent_result.assigned)
		self.assertEqual(parent_result.root, "parent")
		self.assertEqual(parent_result.volume, "C:")
		self.assertEqual(parent_result.relative, "top.txt")

		vendor_result = spec.check_file(f"{self.CHILD_ROOT}/leaf.txt")
		self.assertTrue(vendor_result.assigned)
		self.assertEqual(vendor_result.root, "vendor")
		self.assertEqual(vendor_result.relative, "leaf.txt")

	def test_same_relative_name_uses_owning_root_rule(self):
		# Two entries share the same root-relative name but live under different
		# roots, so they are decided by different GitIgnoreSpec instances.
		spec = self.make_spec(inherit=False)

		vendor_leaf = spec.check_file(f"{self.CHILD_ROOT}/leaf.txt")
		share_leaf = spec.check_file(f"{self.SHARE_ROOT}/leaf.txt")

		self.assertEqual(vendor_leaf.relative, share_leaf.relative)
		self.assertEqual(vendor_leaf.relative, "leaf.txt")
		self.assertEqual(vendor_leaf.root, "vendor")
		self.assertEqual(share_leaf.root, "share")
		self.assertIs(vendor_leaf.include, False)
		self.assertIsNone(share_leaf.include)

	def test_suffix_component_is_not_a_prefix(self):
		spec = self.make_spec(inherit=False)
		result = spec.check_file("C:/release/pkg2/escape.txt")
		self.assertFalse(result.assigned)
		self.assertIsNone(result.root)
		self.assertIsNone(result.relative)

	def test_unassigned_distinguished_from_unaccepted(self):
		spec = self.make_spec(inherit=False)

		# Outside every declared root: unassigned and therefore not evaluated.
		outside = spec.check_file("D:/elsewhere/file.txt")
		self.assertFalse(outside.assigned)
		self.assertIsNone(outside.include)

		# Inside a root but rejected by its rule: assigned, yet not visible.
		ignored = spec.check_file(f"{self.SHARE_ROOT}/scratch.tmp")
		self.assertTrue(ignored.assigned)
		self.assertEqual(ignored.root, "share")
		self.assertIs(ignored.include, True)
		self.assertFalse(ignored.visible)

		# Inside a root with no matching rule: assigned and visible.
		no_rule = spec.check_file(f"{self.PARENT_ROOT}/readme.md")
		self.assertTrue(no_rule.assigned)
		self.assertIsNone(no_rule.include)
		self.assertTrue(no_rule.visible)


class RuleEvaluationTest(RootedFixture):
	"""
	The :class:`RuleEvaluationTest` class tests independent versus inherited
	rule evaluation.
	"""

	LEAF = "C:/release/pkg/vendor/leaf.txt"

	def test_independent_root_uses_only_its_own_rules(self):
		spec = self.make_spec(inherit=False)
		result = spec.check_file(self.LEAF)

		# The vendor negation re-includes the leaf; the parent `vendor/` rule is
		# not consulted because the vendor root is independent.
		self.assertTrue(result.assigned)
		self.assertEqual(result.evaluated, "leaf.txt")
		self.assertIs(result.include, False)
		self.assertEqual(result.rule, "vendor")
		self.assertEqual(result.pattern, "!leaf.txt")
		self.assertEqual(result.rule_index, 0)
		self.assertTrue(result.visible)

	def test_inherited_root_applies_parent_rules_first(self):
		spec = self.make_spec(inherit=True)
		result = spec.check_file(self.LEAF)

		# The combined spec is evaluated relative to the outermost contributing
		# root, so the parent `vendor/` directory exclusion shields the leaf.
		self.assertTrue(result.assigned)
		self.assertEqual(result.relative, "leaf.txt")
		self.assertEqual(result.evaluated, "vendor/leaf.txt")
		self.assertIs(result.include, True)
		self.assertEqual(result.rule, "parent")
		self.assertEqual(result.pattern, "vendor/")
		self.assertEqual(result.rule_index, 0)
		self.assertFalse(result.visible)

	def test_decision_origin_is_reported(self):
		spec = self.make_spec(inherit=False)
		tmp = spec.check_file(f"{self.SHARE_ROOT}/scratch.tmp")
		self.assertEqual(tmp.rule, "share")
		self.assertEqual(tmp.pattern, "*.tmp")
		self.assertEqual(tmp.rule_index, 0)

	def test_noop_patterns_keep_root_local_index(self):
		# The combined spec keeps each contributing root's pattern list, so the
		# reported index still resolves to the deciding root and its local rule.
		parent = RootSpec(self.PARENT_ROOT, lines=["# comment", "", "vendor/"], name="parent")
		child = RootSpec(
			self.CHILD_ROOT,
			lines=["", "!leaf.txt"],
			name="vendor",
			inherit=True,
		)
		spec = RootedPathSpec([parent, child])

		inherited = spec.check_file(f"{self.CHILD_ROOT}/leaf.txt")
		self.assertIs(inherited.include, True)
		self.assertEqual(inherited.rule, "parent")
		self.assertEqual(inherited.rule_index, 1)
		self.assertEqual(inherited.pattern, "vendor/")

		independent = RootedPathSpec([
			RootSpec(self.PARENT_ROOT, lines=["vendor/"], name="parent"),
			RootSpec(self.CHILD_ROOT, lines=["", "!leaf.txt"], name="vendor"),
		])
		own = independent.check_file(f"{self.CHILD_ROOT}/leaf.txt")
		self.assertIs(own.include, False)
		self.assertEqual(own.rule, "vendor")
		self.assertEqual(own.rule_index, 0)
		self.assertEqual(own.pattern, "!leaf.txt")

	def test_null_pattern_in_the_middle_keeps_ownership(self):
		# A lone "/" compiles to a null operation yet stays in the pattern
		# sequence. The backend index must still resolve to the real rule.
		root = RootSpec(
			self.PARENT_ROOT,
			lines=["vendor/", "/", "keep.txt"],
			name="parent",
		)
		spec = RootedPathSpec([root])

		excluded = spec.check_file(f"{self.PARENT_ROOT}/vendor/leaf.txt")
		self.assertEqual(excluded.rule, "parent")
		self.assertEqual(excluded.rule_index, 0)
		self.assertEqual(excluded.pattern, "vendor/")

		kept = spec.check_file(f"{self.PARENT_ROOT}/keep.txt")
		self.assertEqual(kept.rule_index, 2)
		self.assertEqual(kept.pattern, "keep.txt")


class CaseConventionTest(RootedFixture):
	"""
	The :class:`CaseConventionTest` class tests per-root case conventions.
	"""

	def test_unc_root_is_case_sensitive(self):
		spec = self.make_spec(inherit=False)

		matching = spec.check_file(f"{self.SHARE_ROOT}/lower.tmp")
		different_case = spec.check_file(f"{self.SHARE_ROOT}/lower.TMP")

		self.assertIs(matching.include, True)
		self.assertIsNone(different_case.include)
		self.assertTrue(different_case.visible)

	def test_alternative_separator_same_manifest_entry(self):
		spec = self.make_spec(inherit=False)

		forward = spec.check_file("//lab/share/pkg/lower.tmp")
		backward = spec.check_file(r"\\lab\share\pkg\lower.tmp")

		self.assertEqual(forward.relative, backward.relative)
		self.assertEqual(forward.include, backward.include)
		self.assertEqual(forward.root, backward.root)

	def test_case_sensitive_relative_names_differ(self):
		spec = self.make_spec(inherit=False)
		upper = spec.check_file(f"{self.SHARE_ROOT}/Name.txt")
		lower = spec.check_file(f"{self.SHARE_ROOT}/name.txt")
		self.assertEqual(upper.relative, "Name.txt")
		self.assertEqual(lower.relative, "name.txt")
		self.assertEqual(upper.relative.casefold(), lower.relative.casefold())

	def test_drive_root_defaults_to_case_insensitive(self):
		root = RootSpec("C:/case", lines=["readme.md"], name="case")
		spec = RootedPathSpec([root])

		# The root's case convention governs volume and path attribution: a
		# differently-cased drive and directory still resolve to this root.
		result = spec.check_file("c:/CASE/readme.md")
		self.assertTrue(result.assigned)
		self.assertEqual(result.root, "case")
		self.assertEqual(result.relative, "readme.md")
		self.assertIs(result.include, True)

		# Pattern evaluation keeps the GitIgnoreSpec's own (case-sensitive)
		# behavior; the root convention does not rewrite the relative name.
		mixed = spec.check_file("C:/case/README.md")
		self.assertTrue(mixed.assigned)
		self.assertIsNone(mixed.include)


class RelativeBaseTest(TestCase):
	"""
	The :class:`RelativeBaseTest` class tests root-relative inputs and bases.
	"""

	def test_named_relative_base(self):
		base = RootSpec("stage", lines=["keep/"], name="stage", case_sensitive=False)
		spec = RootedPathSpec([], base=base)

		inside = spec.check_file("stage/keep/a.txt")
		self.assertTrue(inside.assigned)
		self.assertEqual(inside.relative, "keep/a.txt")
		self.assertIs(inside.include, True)

		outside = spec.check_file("other/b.txt")
		self.assertFalse(outside.assigned)

	def test_empty_base_claims_every_relative_input(self):
		spec = RootedPathSpec([], base="")
		result = spec.check_file("any/nested/file.txt")
		self.assertTrue(result.assigned)
		self.assertEqual(result.root, "base")
		self.assertEqual(result.relative, "any/nested/file.txt")
		self.assertTrue(result.visible)

	def test_parent_segment_is_retained(self):
		spec = RootedPathSpec([], base="")
		result = spec.check_file("a/../b.txt")
		self.assertTrue(result.assigned)
		self.assertEqual(result.relative, "a/../b.txt")


class ManifestTest(RootedFixture):
	"""
	The :class:`ManifestTest` class tests a shuffled, one-off manifest that can
	be consumed in batches and contains records sharing a leaf name across two
	rule sets.
	"""

	def test_shuffled_manifest_batch_consumption(self):
		records = [
			("C:/release/pkg/vendor/leaf.txt", "vendor", "leaf.txt"),
			("//lab/share/pkg/leaf.txt", "share", "leaf.txt"),
			(r"\\lab\share\pkg\dump.tmp", "share", "dump.tmp"),
			("C:/release/pkg/top.txt", "parent", "top.txt"),
			("C:/release/pkg2/stranger.txt", None, None),
		]

		order = list(range(len(records)))
		Random(20261207).shuffle(order)
		shuffled = [records[index][0] for index in order]

		spec = self.make_spec(inherit=False)
		iterator = spec.check_files(iter(shuffled))

		consumed: list[RootedCheckResult] = []
		consumed.extend(islice(iterator, 2))
		consumed.extend(iterator)

		self.assertEqual(len(consumed), len(records))

		by_file = {result.file: result for result in consumed}
		for file, expected_root, expected_relative in records:
			result = by_file[file]
			self.assertIsInstance(result, RootedCheckResult)
			self.assertEqual(result.file, file)
			self.assertEqual(result.root, expected_root)
			self.assertEqual(result.relative, expected_relative)
			if expected_root is None:
				self.assertFalse(result.assigned)
				self.assertIsNone(result.volume)
			else:
				self.assertTrue(result.assigned)
				self.assertIsNotNone(result.volume)

	def test_two_rule_sets_share_record_name(self):
		# The same leaf name is decided differently depending on the owning root.
		spec = self.make_spec(inherit=False)

		vendor = spec.check_file("C:/release/pkg/vendor/leaf.txt")
		share = spec.check_file("//lab/share/pkg/leaf.txt")

		self.assertEqual(vendor.relative, share.relative)
		self.assertNotEqual(vendor.root, share.root)
		self.assertIs(vendor.include, False)
		self.assertIsNone(share.include)

	def test_original_entry_is_preserved(self):
		spec = self.make_spec(inherit=False)
		original = r"C:\release\pkg\top.txt"
		result = spec.check_file(original)
		self.assertIs(result.file, original)
		self.assertEqual(result.relative, "top.txt")


class ConstructionTest(TestCase):
	"""
	The :class:`ConstructionTest` class tests root and matcher construction.
	"""

	def test_accepts_precompiled_spec(self):
		compiled = GitIgnoreSpec.from_lines(["*.lock"])
		root = RootSpec("C:/pre", compiled, name="pre")
		spec = RootedPathSpec([root])
		result = spec.check_file("C:/pre/policies.lock")
		self.assertIs(result.include, True)
		self.assertEqual(result.pattern, "*.lock")

	def test_rejects_spec_and_lines_together(self):
		with self.assertRaises(ValueError):
			RootSpec("C:/both", GitIgnoreSpec.from_lines([]), lines=["x"])

	def test_rejects_non_root(self):
		with self.assertRaises(TypeError):
			RootedPathSpec(["not-a-root"])

	def test_rejects_absolute_base(self):
		with self.assertRaises(ValueError):
			RootedPathSpec([], base="C:/absolute")

	def test_check_files_requires_iterable(self):
		spec = RootedPathSpec([RootSpec("C:/x", lines=[])])
		with self.assertRaises(TypeError):
			list(spec.check_files("C:/x/a.txt"))
