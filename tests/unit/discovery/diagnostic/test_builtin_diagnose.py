from __future__ import annotations

import os
import sys
from argparse import Namespace

from virtualenv.discovery.builtin import Builtin
from virtualenv.discovery.diagnostic import ProbeStatus


def test_builtin_diagnose_reports_selection_for_current_interpreter(session_app_data) -> None:
    options = Namespace(
        app_data=session_app_data,
        try_first_with=[],
        python=[sys.executable],
        env=os.environ,
    )
    builtin = Builtin(options)

    reports = builtin.diagnose()

    assert len(reports) == 1
    report = reports[0]
    assert report.spec == sys.executable
    assert report.selected is not None
    assert report.selected.status is ProbeStatus.SELECTED
    assert report.selected.sources == ("explicit",)

    # the diagnostic selection agrees with the real discovery result on the executable it would launch
    chosen = builtin.run()
    assert chosen is not None
    assert os.path.normcase(report.selected.executable) == os.path.normcase(os.path.abspath(chosen.executable))


def test_builtin_diagnose_one_report_per_spec(session_app_data) -> None:
    options = Namespace(
        app_data=session_app_data,
        try_first_with=[],
        python=["missing-interpreter-xyz", sys.executable],
        env=os.environ,
    )
    builtin = Builtin(options)

    reports = builtin.diagnose()

    assert [report.spec for report in reports] == ["missing-interpreter-xyz", sys.executable]
    assert reports[0].selected is None
    assert reports[1].selected is not None
