"""Tests for source-aware PathSpec explanations."""

import json
import pathlib
from unittest import (
	TestCase)

from pathspec import (
	GitIgnoreSpec,
	PathSpec,
	RuleSource)
from pathspec.explain import (
	BLOCKED,
	OVERRIDDEN,
	WINNER)
from pathspec.util import (
	CheckResult)


ROOT_LINES = ["# root rules", "x"]
"""Root manifest: physical line 2 covers ``x``."""

CHILD_LINES = ["# child rules", "", "!x"]
"""Child manifest: physical line 3 keeps ``x``."""


def make_root():
	return RuleSource(
		ROOT_LINES,
		name="root",
		location=".gitignore",
	)


def make_child():
	return RuleSource(
		CHILD_LINES,
		name="child",
		location="sub/.gitignore",
		prefix="sub",
	)


class SourcePhysicalLineTest(TestCase):

	def test_physical_lines_keep_comments_blanks_and_escapes(self):
		source = RuleSource([
			"# comment",
			"",
			"x",
			r"\#hash",
			r"\!bang",
			"!negated",
		], name="mixed")
		self.assertEqual(source.lines, (
			"# comment",
			"",
			"x",
			r"\#hash",
			r"\!bang",
			"!negated",
		))
		self.assertEqual(source.line_text(2), "")
		self.assertEqual(source.line_text(5), r"\!bang")

	def test_from_text_counts_interior_physical_lines(self):
		source = RuleSource.from_text("# comment\n\nx\n", name="text")
		self.assertEqual(source.lines, ("# comment", "", "x"))
		self.assertEqual(source.line_text(2), "")


class TwoSourceExplanationTest(TestCase):

	def setUp(self):
		self.root = make_root()
		self.child = make_child()
		self.spec = GitIgnoreSpec.from_sources([self.root, self.child])

	def test_sources_map_compiled_index_to_real_physical_line(self):
		self.assertEqual(len(self.spec.patterns), 4)
		origins = self.spec._origins
		self.assertEqual((origins[1].source_name, origins[1].line), ("root", 2))
		self.assertEqual((origins[3].source_name, origins[3].line), ("child", 3))
		self.assertEqual(origins[3].text, "!x")

	def test_check_result_keeps_include_and_index_and_adds_source(self):
		result = self.spec.check_file("sub/x/f.txt")
		self.assertEqual((result.include, result.index), (False, 3))
		self.assertEqual((result.source_name, result.line), ("child", 3))
		self.assertEqual(result.text, "!x")
		self.assertEqual(result, CheckResult("sub/x/f.txt", False, 3))

	def test_explanation_shows_winner_and_override_order(self):
		explanation = self.spec.explain_file("sub/x/f.txt")
		self.assertTrue(explanation.consistent)
		self.assertEqual(
			(explanation.include, explanation.index),
			(False, 3),
		)
		self.assertEqual(
			(explanation.source_name, explanation.line, explanation.text),
			("child", 3, "!x"),
		)

		by_index = {trace.index: trace for trace in explanation.traces}
		self.assertEqual(by_index[1].status, OVERRIDDEN)
		self.assertEqual(
			(by_index[1].source_name, by_index[1].line),
			("root", 2),
		)
		self.assertEqual(by_index[3].status, WINNER)
		self.assertTrue(by_index[3].scope.negated)
		self.assertEqual(
			[source.label for source in explanation.sources],
			["root", "child"],
		)
		self.assertIn("3: !x", explanation.render())
		self.assertIn("2: x", explanation.render())

	def test_swapping_sources_moves_index_but_keeps_origins(self):
		swapped = GitIgnoreSpec.from_sources([self.child, self.root])
		result = swapped.check_file("sub/x/f.txt")
		self.assertEqual((result.include, result.index), (True, 3))
		explanation = swapped.explain_file("sub/x/f.txt")
		self.assertEqual(
			(explanation.source_name, explanation.line, explanation.text),
			("root", 2, "x"),
		)
		self.assertEqual(len(explanation.blocked), 1)
		blocked_rule = explanation.blocked[0]
		self.assertEqual(
			(blocked_rule.source_name, blocked_rule.line, blocked_rule.text),
			("child", 3, "!x"),
		)
		self.assertEqual(blocked_rule.status, BLOCKED)
		self.assertEqual(blocked_rule.blocking_index, 3)


class AncestorAdjudicationTest(TestCase):

	def test_excluded_parent_blocks_the_child_negation(self):
		root = RuleSource(["# root manifest", "a/"], name="root")
		child = RuleSource(
			["# child manifest", "", "!a/b/"],
			name="child",
		)
		spec = GitIgnoreSpec.from_sources([root, child])

		result = spec.check_file("a/b/file.txt")
		self.assertEqual((result.include, result.index), (True, 1))
		self.assertEqual((result.source_name, result.line), ("root", 2))

		explanation = spec.explain_file("a/b/file.txt")
		self.assertTrue(explanation.consistent)
		self.assertEqual(
			(explanation.source_name, explanation.line, explanation.text),
			("root", 2, "a/"),
		)
		self.assertEqual(explanation.decision.role, "ancestor")

		self.assertEqual(len(explanation.blocked), 1)
		blocked_rule = explanation.blocked[0]
		self.assertEqual(
			(blocked_rule.source_name, blocked_rule.line, blocked_rule.text),
			("child", 3, "!a/b/"),
		)
		self.assertEqual(blocked_rule.blocking_index, 1)
		self.assertEqual(
			(
				blocked_rule.blocking_origin.source_name,
				blocked_rule.blocking_origin.line,
			),
			("root", 2),
		)

		self.assertEqual(len(explanation.ancestors), 1)
		level = explanation.ancestors[0]
		self.assertEqual(level.path, "a/")
		self.assertTrue(level.excluded)
		self.assertEqual((level.source_name, level.line), ("root", 2))
		self.assertIn("blocked by ancestor rule #1", explanation.render())
		self.assertIn("EXCLUDED", explanation.render())


class SingleManifestAndReplayTest(TestCase):

	def test_single_manifest_uses_physical_line_numbers(self):
		source = RuleSource([
			"# header",
			"",
			"x",
			r"\#escaped-hash",
			r"\!escaped-bang",
			"!kept",
		], name="only")
		spec = GitIgnoreSpec.from_sources([source])

		self.assertEqual([
			(origin.line, origin.text)
			for origin in spec._origins
		], [
			(1, "# header"),
			(3, "x"),
			(4, r"\#escaped-hash"),
			(5, r"\!escaped-bang"),
			(6, "!kept"),
		])

		hash_explanation = spec.explain_file("#escaped-hash")
		self.assertEqual(hash_explanation.decision.line, 4)
		self.assertFalse(hash_explanation.decision.scope.negated)
		self.assertTrue(hash_explanation.decision.scope.escaped)

		kept_explanation = spec.explain_file("kept")
		self.assertEqual((kept_explanation.include, kept_explanation.index), (False, 4))
		self.assertEqual(kept_explanation.decision.line, 6)
		self.assertTrue(kept_explanation.decision.scope.negated)

	def test_explicit_sources_recover_two_origin_manifests(self):
		plain = GitIgnoreSpec.from_lines([*ROOT_LINES, *CHILD_LINES])
		self.assertEqual(plain._origins[3].line, 5)

		explanation = plain.explain(
			"sub/x/f.txt",
			sources=[make_root(), make_child()],
		)
		self.assertTrue(explanation.consistent)
		self.assertEqual(
			(explanation.source_name, explanation.line, explanation.text),
			("child", 3, "!x"),
		)

	def test_generic_pathspec_from_sources(self):
		spec = PathSpec.from_sources(
			[make_root(), make_child()],
			"gitignore",
			backend="simple",
		)
		result = spec.check_file("sub/x")
		self.assertEqual((result.include, result.index), (False, 3))
		self.assertEqual((result.source_name, result.line), ("child", 3))
		explanation = spec.explain("sub/x")
		self.assertTrue(explanation.consistent)
		self.assertEqual(
			(explanation.source_name, explanation.line),
			("child", 3),
		)

	def test_read_only_rule_selection_keeps_origins(self):
		spec = GitIgnoreSpec.from_sources([make_root(), make_child()])
		last_rule = spec.subset(-1)
		self.assertEqual(last_rule.patterns, [spec.patterns[-1]])
		self.assertEqual(
			(last_rule.origins[0].source_name, last_rule.origins[0].line),
			("child", 3),
		)
		result = last_rule.check_file("sub/x/f.txt")
		self.assertEqual((result.include, result.index), (False, 0))
		self.assertEqual((result.source_name, result.line), ("child", 3))


class FrozenSnapshotTest(TestCase):

	def test_report_is_unaffected_by_a_later_publication(self):
		root = make_root()
		child_v1 = make_child()
		report_v1 = GitIgnoreSpec.from_sources(
			[root, child_v1],
		).explain_file("sub/x/f.txt")
		json_text = report_v1.to_json()
		snapshot_v1 = json.loads(json_text)

		child_v2 = RuleSource(
			["# child rules v2", "", "x"],
			name="child",
			version="v2",
		)
		report_v2 = GitIgnoreSpec.from_sources(
			[root, child_v2],
		).explain_file("sub/x/f.txt")

		self.assertEqual(
			(snapshot_v1["decision"]["text"], snapshot_v1["decision"]["line"]),
			("!x", 3),
		)
		self.assertEqual((report_v2.text, report_v2.line), ("x", 3))
		self.assertEqual(report_v2.sources[1].version, "v2")

	def test_pathlike_input_and_empty_spec(self):
		spec = GitIgnoreSpec.from_sources([make_root(), make_child()])
		explanation = spec.explain_file(pathlib.PurePosixPath("sub/x/f.txt"))
		self.assertEqual(explanation.normalized_file, "sub/x/f.txt")

		empty = GitIgnoreSpec.from_lines([])
		empty_explanation = empty.explain_file("anything.txt")
		self.assertIsNone(empty_explanation.decision)
		self.assertEqual(empty_explanation.traces, ())
		self.assertIn("no rule matched", empty_explanation.render())
