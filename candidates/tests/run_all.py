"""Run the full candidate-checker test suite (unit + end-to-end).

::

    python -m candidates.tests.run_all
"""

from __future__ import annotations

import unittest

from . import test_checker, test_midpoint


def build_suite() -> unittest.TestSuite:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromModule(test_checker))
    suite.addTests(loader.loadTestsFromModule(test_midpoint))
    return suite


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(build_suite())
    raise SystemExit(not result.wasSuccessful())
