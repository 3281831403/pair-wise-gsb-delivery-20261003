"""
This module defines the necessary classes and type hints for exposing the bare
minimum of the internal implementations for the pattern (regular expression)
matching backends. The exact structure of the backends is not solidified and is
subject to change.
"""

from collections.abc import (
	Sequence)
from typing import (
	Callable,  # Replaced by `collections.abc.Callable` in 3.9.2.
	Literal,
	Optional)  # Replaced by `X | None` in 3.10.

from .pattern import (
	Pattern)

BackendNamesHint = Literal['best', 'hyperscan', 're2', 'simple']
"""
The supported backend values.
"""

_TestBackendFactoryHint = Optional[Callable[[Sequence[Pattern]], '_Backend']]
"""
Type hint for the test backend factory argument.
"""


class _PatternRejectedError(ValueError):
	"""
	.. warning:: This class is not part of the public API. It is subject to
		change.

	The :class:`_PatternRejectedError` class is raised by a backend when it
	cannot accept the pattern at :attr:`pattern_index`, even though the pattern
	was expected to be compatible. The hybrid backend demotes only that pattern
	to the simple backend and retries construction with the remaining patterns.
	"""

	def __init__(self, pattern_index: int, message: str) -> None:
		"""
		Initialize the :class:`_PatternRejectedError` instance.

		*pattern_index* (:class:`int`) is the index of the rejected pattern.

		*message* (:class:`str`) is the error message.
		"""
		super().__init__(message)

		self.pattern_index = pattern_index
		"""
		*pattern_index* (:class:`int`) is the index of the rejected pattern.
		"""


class _Backend(object):
	"""
	.. warning:: This class is not part of the public API. It is subject to
		change.

	The :class:`_Backend` class is the abstract base class defining how to match
	files against patterns.
	"""

	def match_file(self, file: str) -> tuple[Optional[bool], Optional[int]]:
		"""
		Check the file against the patterns.

		*file* (:class:`str`) is the normalized file path to check.

		Returns a :class:`tuple` containing whether to include *file* (:class:`bool`
		or :data:`None`), and the index of the last matched pattern (:class:`int` or
		:data:`None`).
		"""
		raise NotImplementedError((
			f"{self.__class__.__module__}.{self.__class__.__qualname__}.match_file() "
			f"must be implemented."
		))  # NotImplementedError
