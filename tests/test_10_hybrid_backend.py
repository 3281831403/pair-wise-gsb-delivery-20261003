"""
This script tests the hybrid backend which lets the "best" backend match the
patterns a native backend supports with that backend, and the remaining
patterns with the simple backend, without changing the match results. The
tests use recording stand-ins for the native backends so they do not depend on
a particular acceleration library being installed.
"""

import re
import unittest
import warnings
from functools import (
	partial)
from unittest.mock import (
	patch)

from pathspec import (
	GitIgnoreSpec,
	PathSpec,
	RegexPattern)
from pathspec._backends import (
	agg)
from pathspec._backends.hybrid import (
	HybridGiBackend,
	HybridPsBackend)
from pathspec._backends.simple.gitignore import (
	SimpleGiBackend)
from pathspec._backends.simple.pathspec import (
	SimplePsBackend)
from pathspec.backend import (
	_PatternRejectedError)
from pathspec.pattern import (
	Pattern,
	RegexMatchResult)
from pathspec.patterns.gitignore.basic import (
	GitIgnoreBasicPattern)
from pathspec.patterns.gitignore.spec import (
	GitIgnoreSpecPattern)


class RecordingPsBackend(SimplePsBackend):
	"""
	Stands in for a native backend. Records the indices of the patterns it
	accepted, and can simulate a temporary compile failure.
	"""

	def __init__(self, patterns, reject=()):
		self.accepted = [
			__index for __index, __pat in enumerate(patterns)
			if __pat.include is not None
		]
		for index in reject:
			if patterns[index].include is not None:
				raise _PatternRejectedError(
					index, f"simulated temporary failure for patterns[{index}]",
				)

		super().__init__(patterns)


class RecordingGiBackend(SimpleGiBackend):
	"""
	Stands in for a native gitignore backend. Records the indices of the
	patterns it accepted, and can simulate a temporary compile failure.
	"""

	def __init__(self, patterns, reject=()):
		self.accepted = [
			__index for __index, __pat in enumerate(patterns)
			if __pat.include is not None
		]
		for index in reject:
			if patterns[index].include is not None:
				raise _PatternRejectedError(
					index, f"simulated temporary failure for patterns[{index}]",
				)

		super().__init__(patterns)


class SuffixPattern(Pattern):
	"""
	A custom matcher which cannot be translated to a regular expression.
	"""

	def __init__(self, suffix, include):
		super().__init__(include)
		self.suffix = suffix

	def match_file(self, file):
		if file.endswith(self.suffix):
			return RegexMatchResult(re.compile(r'.*').match(file))

		return None


class ExactPattern(Pattern):
	"""
	A custom matcher for one exact path.
	"""

	def __init__(self, path, include):
		super().__init__(include)
		self.path = path

	def match_file(self, file):
		if file == self.path:
			return RegexMatchResult(re.compile(r'.*').match(file))

		return None


def make_native(
	ps_backend=RecordingPsBackend,
	gi_backend=RecordingGiBackend,
):
	"""
	Pretend the "re2" backend is the best backend, implemented by the recording
	stand-ins.
	"""
	return patch.multiple(
		agg,
		_BEST_BACKEND='re2',
		Re2PsBackend=ps_backend,
		Re2GiBackend=gi_backend,
	)


class HybridBackendTest(unittest.TestCase):
	"""
	The :class:`HybridBackendTest` class tests the hybrid backend.
	"""

	@staticmethod
	def _check(spec, file):
		"""
		Check the file against the spec.

		Returns a :class:`tuple` of the include decision and pattern index.
		"""
		result = spec.check_file(file)
		return (result.include, result.index)

	def test_01_pathspec_split(self):
		"""
		Only the custom rule is matched by the simple backend.
		"""
		patterns = [
			GitIgnoreBasicPattern('*.txt'),  # 0: native.
			RegexPattern(None),  # 1: null pattern.
			SuffixPattern('.log', include=True),  # 2: custom, simple only.
			GitIgnoreBasicPattern('!secret.txt'),  # 3: native.
		]
		with make_native():
			with self.assertWarnsRegex(UserWarning, 'custom pattern'):
				spec = PathSpec(patterns, backend='best')

		# Find which backend handles each group.
		backend = spec._backend
		self.assertIsInstance(backend, HybridPsBackend)
		self.assertIsInstance(backend._native, RecordingPsBackend)
		self.assertEqual(backend._native.accepted, [0, 3])
		self.assertIsInstance(backend._simple, SimplePsBackend)
		self.assertEqual([__i for __i, __p in backend._simple._patterns], [2])
		self.assertEqual(set(backend.fallback_reasons), {2})

		# The verdicts and original indices match one full simple run.
		ref = PathSpec(patterns, backend='simple')
		for file in ('a.txt', 'a.log', 'secret.txt', 'a.bin'):
			self.assertEqual(self._check(spec, file), self._check(ref, file), file)

		self.assertEqual(self._check(spec, 'a.txt'), (True, 0))
		self.assertEqual(self._check(spec, 'a.log'), (True, 2))
		self.assertEqual(self._check(spec, 'secret.txt'), (False, 3))
		self.assertEqual(self._check(spec, 'a.bin'), (None, None))

	def test_02_pathspec_precedence_across_backends(self):
		"""
		The later rule wins regardless of which backend handles it.
		"""
		for patterns, expected in (
			(
				[GitIgnoreBasicPattern('*.txt'), SuffixPattern('.txt', include=False)],
				(False, 1),
			),
			(
				[SuffixPattern('.txt', include=False), GitIgnoreBasicPattern('*.txt')],
				(True, 1),
			),
		):
			with self.subTest(patterns=patterns):
				with make_native():
					with self.assertWarnsRegex(UserWarning, 'custom pattern'):
						spec = PathSpec(patterns, backend='best')

				ref = PathSpec(patterns, backend='simple')
				self.assertEqual(self._check(spec, 'a.txt'), expected)
				self.assertEqual(self._check(spec, 'a.txt'), self._check(ref, 'a.txt'))

	def test_03_gitignore_excluded_parent_wins(self):
		"""
		A custom rule re-allows a child file but not its excluded parent
		directory, so the child stays excluded.
		"""
		patterns = [
			GitIgnoreSpecPattern('build[0-9]/'),  # 0: native, excludes the parent.
			ExactPattern('build1/keep.txt', include=False),  # 1: custom, child only.
		]
		with make_native():
			with self.assertWarnsRegex(UserWarning, 'custom pattern'):
				spec = GitIgnoreSpec(patterns, backend='best')

		# Find which backend handles each group.
		backend = spec._backend
		self.assertIsInstance(backend, HybridGiBackend)
		self.assertIsInstance(backend._native, RecordingGiBackend)
		self.assertEqual(backend._native.accepted, [0])
		self.assertIsInstance(backend._simple, SimpleGiBackend)
		self.assertEqual([__i for __i, __p in backend._simple._patterns], [1])

		# The verdicts and original indices match one full simple run.
		ref = GitIgnoreSpec(patterns, backend='simple')
		files = (
			'build1/',
			'build1/keep.txt',
			'build1/other.txt',
			'build2/keep.txt',
			'other/keep.txt',
		)
		for file in files:
			self.assertEqual(self._check(spec, file), self._check(ref, file), file)

		# The parent directory is still excluded, so the child file is too.
		self.assertEqual(self._check(spec, 'build1/'), (True, 0))
		self.assertEqual(self._check(spec, 'build1/keep.txt'), (True, 0))
		self.assertEqual(self._check(spec, 'other/keep.txt'), (None, None))

	def test_04_gitignore_reincluded_parent(self):
		"""
		Truly un-excluding the parent lets the custom child rule take effect.
		"""
		patterns = [
			GitIgnoreSpecPattern('build[0-9]/'),  # 0: native, excludes the parent.
			ExactPattern('build1/keep.txt', include=False),  # 1: custom, child only.
			GitIgnoreSpecPattern('!build1/'),  # 2: native, un-excludes the parent.
		]
		with make_native():
			with self.assertWarnsRegex(UserWarning, 'custom pattern'):
				spec = GitIgnoreSpec(patterns, backend='best')

		self.assertIsInstance(spec._backend, HybridGiBackend)
		self.assertEqual(spec._backend._native.accepted, [0, 2])

		# The verdicts and original indices match one full simple run.
		ref = GitIgnoreSpec(patterns, backend='simple')
		files = (
			'build1/',
			'build1/keep.txt',
			'build1/other.txt',
			'build2/keep.txt',
		)
		for file in files:
			self.assertEqual(self._check(spec, file), self._check(ref, file), file)

		# The child file is now re-included by the custom rule.
		self.assertEqual(self._check(spec, 'build1/keep.txt'), (False, 1))
		self.assertEqual(self._check(spec, 'build1/other.txt'), (False, 2))
		self.assertEqual(self._check(spec, 'build2/keep.txt'), (True, 0))

	def test_05_gitignore_custom_rule_decides_ancestor(self):
		"""
		The custom rule decides the ancestor directory while the native rules
		decide the leaf.
		"""
		patterns = [
			ExactPattern('data/', include=True),  # 0: custom, excludes the directory.
			GitIgnoreSpecPattern('*.txt'),  # 1: native.
		]
		with make_native():
			with self.assertWarnsRegex(UserWarning, 'custom pattern'):
				spec = GitIgnoreSpec(patterns, backend='best')

		backend = spec._backend
		self.assertIsInstance(backend, HybridGiBackend)
		self.assertEqual(backend._native.accepted, [1])
		self.assertEqual([__i for __i, __p in backend._simple._patterns], [0])

		# The verdicts and original indices match one full simple run.
		ref = GitIgnoreSpec(patterns, backend='simple')
		files = ('data/', 'data/a.txt', 'other/a.txt', 'other/a.bin')
		for file in files:
			self.assertEqual(self._check(spec, file), self._check(ref, file), file)

		# The excluded ancestor comes from the custom rule.
		self.assertEqual(self._check(spec, 'data/a.txt'), (True, 0))
		self.assertEqual(self._check(spec, 'other/a.txt'), (True, 1))

	def test_06_temporary_failure_demotes_only_one(self):
		"""
		A compilable rule which temporarily fails moves to the simple backend
		without invalidating the other rules.
		"""
		patterns = [
			GitIgnoreBasicPattern('*.txt'),  # 0: native.
			GitIgnoreBasicPattern('*.md'),  # 1: native, temporarily fails.
			SuffixPattern('.log', include=True),  # 2: custom, simple only.
		]
		native_factory = partial(RecordingPsBackend, reject=[1])
		with make_native(ps_backend=native_factory):
			with self.assertWarnsRegex(UserWarning, 'temporary failure'):
				spec = PathSpec(patterns, backend='best')

		# The failed rule joined the simple group; the rest stayed native.
		backend = spec._backend
		self.assertIsInstance(backend, HybridPsBackend)
		self.assertEqual(backend._native.accepted, [0])
		self.assertEqual(sorted(__i for __i, __p in backend._simple._patterns), [1, 2])
		self.assertEqual(set(backend.fallback_reasons), {1, 2})

		# The verdicts and original indices match one full simple run.
		ref = PathSpec(patterns, backend='simple')
		for file in ('a.txt', 'a.md', 'a.log', 'a.bin'):
			self.assertEqual(self._check(spec, file), self._check(ref, file), file)

		self.assertEqual(self._check(spec, 'a.md'), (True, 1))

	def test_07_native_failure_keeps_all_rules(self):
		"""
		A total native backend failure falls back to the simple backend without
		losing any rule.
		"""
		class BrokenBackend:
			def __init__(self, patterns):
				raise RuntimeError("native library unavailable")

		patterns = [
			GitIgnoreBasicPattern('*.txt'),
			SuffixPattern('.log', include=True),
		]
		with make_native(ps_backend=BrokenBackend):
			with self.assertWarnsRegex(UserWarning, 'custom pattern'):
				spec = PathSpec(patterns, backend='best')

		self.assertIsInstance(spec._backend, SimplePsBackend)
		ref = PathSpec(patterns, backend='simple')
		for file in ('a.txt', 'a.log', 'a.bin'):
			self.assertEqual(self._check(spec, file), self._check(ref, file), file)

	def test_08_diagnostics_for_untranslatable(self):
		"""
		Case flags and custom matchers which cannot be translated are reported.
		"""
		patterns = [
			RegexPattern(re.compile('s e c r e t', re.VERBOSE), include=True),  # 0.
			RegexPattern(re.compile('[a-z]+', re.ASCII | re.IGNORECASE), include=True),  # 1.
			SuffixPattern('.log', include=True),  # 2: custom.
			GitIgnoreBasicPattern('*.txt'),  # 3: native.
		]
		with make_native():
			with self.assertWarnsRegex(UserWarning, 're.VERBOSE') as caught:
				spec = PathSpec(patterns, backend='best')

		message = str(caught.warning)
		self.assertIn('re.ASCII', message)
		self.assertIn('re.IGNORECASE', message)
		self.assertIn('custom pattern', message)
		self.assertIn('simple backend', message)

		backend = spec._backend
		self.assertIsInstance(backend, HybridPsBackend)
		self.assertEqual(set(backend.fallback_reasons), {0, 1, 2})
		self.assertIn('re.VERBOSE', backend.fallback_reasons[0])
		self.assertIn('re.ASCII', backend.fallback_reasons[1])
		self.assertEqual(backend._native.accepted, [3])

		# The verdicts match one full simple run.
		ref = PathSpec(patterns, backend='simple')
		for file in ('secret', 'SECRET', 'a.log', 'a.txt'):
			self.assertEqual(self._check(spec, file), self._check(ref, file), file)

	def test_09_explicit_simple_backend_is_quiet(self):
		"""
		Explicitly selecting the simple backend is unchanged.
		"""
		with make_native():
			with warnings.catch_warnings(record=True) as caught:
				warnings.simplefilter('always')
				spec = PathSpec(
					[GitIgnoreBasicPattern('*.txt'), SuffixPattern('.log', include=True)],
					backend='simple',
				)
				gi_spec = GitIgnoreSpec(
					[GitIgnoreSpecPattern('*.txt'), ExactPattern('a.log', include=True)],
					backend='simple',
				)

		self.assertEqual(caught, [])
		self.assertIsInstance(spec._backend, SimplePsBackend)
		self.assertIsInstance(gi_spec._backend, SimpleGiBackend)
		self.assertEqual(self._check(spec, 'a.log'), (True, 1))
		self.assertEqual(self._check(gi_spec, 'a.log'), (True, 1))

	def test_10_no_native_library_is_unchanged(self):
		"""
		Without an acceleration library, "best" stays on the simple backend.
		"""
		patterns = [
			GitIgnoreBasicPattern('*.txt'),
			SuffixPattern('.log', include=True),
		]
		with patch.object(agg, '_BEST_BACKEND', 'simple'):
			with warnings.catch_warnings(record=True) as caught:
				warnings.simplefilter('always')
				spec = PathSpec(patterns, backend='best')

		self.assertEqual(caught, [])
		self.assertIsInstance(spec._backend, SimplePsBackend)
		self.assertEqual(self._check(spec, 'a.log'), (True, 1))

	def test_11_all_custom_patterns_use_simple(self):
		"""
		When no rule can use the native backend, the simple backend is used
		directly.
		"""
		patterns = [
			SuffixPattern('.log', include=True),
			SuffixPattern('.tmp', include=False),
		]
		with make_native():
			with self.assertWarnsRegex(UserWarning, 'custom pattern'):
				spec = PathSpec(patterns, backend='best')

		self.assertIsInstance(spec._backend, SimplePsBackend)
		self.assertNotIsInstance(spec._backend, HybridPsBackend)
		self.assertEqual(self._check(spec, 'a.log'), (True, 0))
		self.assertEqual(self._check(spec, 'a.tmp'), (False, 1))


if __name__ == '__main__':
	unittest.main()
