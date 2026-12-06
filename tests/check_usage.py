# pyright: strict

from pathspec import (
	PathSpec,
	GitIgnoreSpec)
from pathspec.prune import (
	TreePruner)
from pathspec.patterns.gitignore.basic import (
	GitIgnoreBasicPattern)


def check_gi_1():
	spec = GitIgnoreSpec.from_lines(['**'])
	return spec


def check_gi_2():
	pattern = 'gitignore'
	spec = GitIgnoreSpec.from_lines(pattern, ['**'])
	return spec


def check_gi_3():
	pattern = 'gitignore'
	spec = GitIgnoreSpec.from_lines(['**'], pattern)
	return spec


def check_ps_1():
	spec = PathSpec.from_lines('gitignore', ['**'])
	return spec


def check_ps_2():
	pat_type = 'gitignore'
	spec = PathSpec.from_lines(pat_type, ['**'])
	return spec


def check_ps_3():
	spec = PathSpec.from_lines(GitIgnoreBasicPattern, ['**'])
	return spec


def check_ps_4():
	from typing import AnyStr
	def pattern_factory(pattern: AnyStr) -> GitIgnoreBasicPattern:
		return GitIgnoreBasicPattern(pattern)

	spec = PathSpec.from_lines(pattern_factory, ['**'])
	return spec


def check_gi_prune_1():
	spec = GitIgnoreSpec.from_lines(['build/'])
	pruner = TreePruner(spec, ['!build/keep.txt'])
	return pruner


def check_gi_prune_2():
	spec = GitIgnoreSpec.from_lines(['build/'])
	pruned: list[str] = []
	return list(spec.prune_tree_files('.', ['!build/keep.txt'], on_prune=pruned.append))
