# pyright: strict

from pathspec import (
	PathSpec,
	GitIgnoreSpec)
from pathspec.patterns.gitignore.basic import (
	GitIgnoreBasicPattern)
from pathspec.util import (
	EntryMatch,
	EntryType,
	ScanEntry,
	TreeEntry)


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


def check_ps_5_scan_entries(entries: list[TreeEntry]) -> list[EntryMatch]:
	spec = PathSpec.from_lines('gitignore', ['build/'])
	scan_entries = [
		ScanEntry.directory(entries[0]),
		ScanEntry.link(entries[1]),
		ScanEntry.unknown(entries[2], OSError('unreadable target')),
	]
	matches = list(spec.match_scan_entries(scan_entries))
	for match in matches:
		if match.entry_type is EntryType.unknown:
			assert match.error is not None
	return matches
