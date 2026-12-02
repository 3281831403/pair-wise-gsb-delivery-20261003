"""Tests for three-valued partial-environment marker pre-review."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from packaging.markers import (
    Marker,
    PartialMarkerResult,
    UndefinedComparison,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from collections.abc import Set as AbstractSet


KNOWN_WIN32: dict[str, str] = {"sys_platform": "win32"}

HOST_SOURCES = [
    'sys_platform == "win32" or platform_machine == "arm64"',
    'sys_platform == "win32" and platform_machine == "arm64"',
    '((platform_machine == "arm64") or (os_name == "nt")) and python_version >= "3.10"',
]

FULL_ENVIRONMENT: dict[str, Any] = {
    "implementation_name": "cpython",
    "implementation_version": "3.12.4",
    "os_name": "nt",
    "platform_machine": "ARM64",
    "platform_release": "10.0",
    "platform_system": "Windows",
    "platform_version": "10.0.22631",
    "python_full_version": "3.12.4",
    "platform_python_implementation": "CPython",
    "python_version": "3.12",
    "sys_platform": "win32",
    "extra": "docs",
    "extras": frozenset({"docs", "gpu"}),
    "dependency_groups": frozenset({"dev"}),
}


class TestEvaluatePartialAcceptanceCase:
    """The decisive scenario from the task statement."""

    def test_or_with_one_known_side_is_determined_match(self) -> None:
        marker = Marker('sys_platform == "win32" or platform_machine == "arm64"')

        result = marker.evaluate_partial(KNOWN_WIN32)

        assert result == PartialMarkerResult("match", ())
        assert result.status == "match"
        assert result.missing == ()
        assert result.is_match is True
        assert result.is_excluded is False
        assert result.is_unresolved is False
        assert result.value is True

    def test_and_with_one_missing_side_is_unresolved(self) -> None:
        marker = Marker('sys_platform == "win32" and platform_machine == "arm64"')

        result = marker.evaluate_partial(KNOWN_WIN32)

        assert result.status == "unresolved"
        assert result.missing == ("platform_machine",)
        assert result.is_unresolved is True
        assert result.value is None
        assert result.as_dict() == {
            "status": "unresolved",
            "missing": ["platform_machine"],
        }

    def test_same_expression_becomes_determined_after_architecture_is_given(
        self,
    ) -> None:
        marker = Marker('sys_platform == "win32" and platform_machine == "arm64"')

        matched = marker.evaluate_partial(
            {"sys_platform": "win32", "platform_machine": "arm64"}
        )
        excluded = marker.evaluate_partial(
            {"sys_platform": "win32", "platform_machine": "AMD64"}
        )

        assert matched.status == "match"
        assert matched.missing == ()
        assert matched.value is True
        assert excluded.status == "excluded"
        assert excluded.missing == ()
        assert excluded.value is False

    def test_probe_style_observable_shape(self) -> None:
        or_marker = Marker('sys_platform == "win32" or platform_machine == "arm64"')
        and_marker = Marker('sys_platform == "win32" and platform_machine == "arm64"')

        or_result = or_marker.evaluate_partial(KNOWN_WIN32)
        and_result = and_marker.evaluate_partial(KNOWN_WIN32)
        observed = [
            [or_result.status, list(or_result.missing)],
            [and_result.status, list(and_result.missing)],
        ]

        assert observed == [["match", []], ["unresolved", ["platform_machine"]]]


@pytest.mark.parametrize(
    ("source", "environment", "status", "missing"),
    [
        # Redundant parentheses must not change the three-valued answer.
        (
            '(((sys_platform == "win32") or (platform_machine == "arm64")))',
            KNOWN_WIN32,
            "match",
            (),
        ),
        # A known false conjunct decides the whole AND; the other missing
        # key cannot change the conclusion and is not reported.
        (
            'sys_platform == "linux" and platform_machine == "arm64"',
            KNOWN_WIN32,
            "excluded",
            (),
        ),
        # A fully determined OR exclusion needs no missing keys.
        (
            'sys_platform == "linux" or platform_machine == "amd64"',
            {"sys_platform": "win32", "platform_machine": "x86_64"},
            "excluded",
            (),
        ),
        # Two live missing keys sitting in different branches are both listed,
        # sorted and de-duplicated.
        (
            '((platform_machine == "arm64")) or ((os_name == "nt"))',
            {},
            "unresolved",
            ("os_name", "platform_machine"),
        ),
        # The missing os_name lives in a branch already ruled out by the known
        # false sys_platform comparison, so only the deciding missing key is
        # reported.
        (
            '((sys_platform == "win32" and platform_machine == "arm64") '
            'or (sys_platform == "linux" and os_name == "linux"))',
            KNOWN_WIN32,
            "unresolved",
            ("platform_machine",),
        ),
        # Every still-live missing key across both branches is collected.
        (
            '(platform_machine == "arm64" and sys_platform == "win32") '
            'or (os_name == "nt" and platform_system == "Windows")',
            {},
            "unresolved",
            ("os_name", "platform_machine", "platform_system", "sys_platform"),
        ),
        # A missing key repeated in several branches is reported once.
        (
            '(platform_machine == "arm64" or platform_machine == "amd64") '
            'and sys_platform == "win32"',
            KNOWN_WIN32,
            "unresolved",
            ("platform_machine",),
        ),
        # No environment at all: every referenced key is needed for an AND.
        (
            'sys_platform == "win32" and platform_machine == "arm64"',
            None,
            "unresolved",
            ("platform_machine", "sys_platform"),
        ),
    ],
)
def test_partial_outcomes_and_decisive_missing(
    source: str,
    environment: Mapping[str, str | AbstractSet[str]] | None,
    status: str,
    missing: tuple[str, ...],
) -> None:
    result = Marker(source).evaluate_partial(environment)

    assert result.status == status
    assert result.missing == missing
    assert tuple(result) == (status, missing)
    # Diagnostics are deterministic across repeated evaluations.
    assert Marker(source).evaluate_partial(environment) == result


def test_result_as_dict_is_json_friendly() -> None:
    result = Marker('os_name == "nt"').evaluate_partial({})

    assert result.as_dict() == {"status": "unresolved", "missing": ["os_name"]}
    assert result._asdict() == {
        "status": "unresolved",
        "missing": ("os_name",),
    }


class TestHostIndependence:
    def test_same_partial_inputs_agree_under_two_hosts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def forbidden_host_environment() -> dict[str, str]:
            raise AssertionError("partial evaluation must not read the host")

        monkeypatch.setattr(
            "packaging.markers.default_environment", forbidden_host_environment
        )
        partial = KNOWN_WIN32

        monkeypatch.setattr("packaging.markers.platform.machine", lambda: "ARM64")
        monkeypatch.setattr("packaging.markers.sys.platform", "win32")
        monkeypatch.setattr("packaging.markers.os.name", "nt")
        first_host = [
            Marker(source).evaluate_partial(partial).as_dict()
            for source in HOST_SOURCES
        ]

        monkeypatch.setattr("packaging.markers.platform.machine", lambda: "x86_64")
        monkeypatch.setattr("packaging.markers.sys.platform", "linux")
        monkeypatch.setattr("packaging.markers.os.name", "posix")
        second_host = [
            Marker(source).evaluate_partial(partial).as_dict()
            for source in HOST_SOURCES
        ]

        assert first_host == second_host
        assert first_host == [
            {"status": "match", "missing": []},
            {"status": "unresolved", "missing": ["platform_machine"]},
            {
                "status": "unresolved",
                "missing": ["os_name", "platform_machine", "python_version"],
            },
        ]

    def test_legacy_evaluate_still_uses_host_defaults(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host_environment = {
            "implementation_name": "cpython",
            "implementation_version": "3.12.0",
            "os_name": "nt",
            "platform_machine": "arm64",
            "platform_release": "10",
            "platform_system": "Windows",
            "platform_version": "10.0",
            "python_full_version": "3.12.0",
            "platform_python_implementation": "CPython",
            "python_version": "3.12",
            "sys_platform": "win32",
        }
        monkeypatch.setattr(
            "packaging.markers.default_environment", lambda: dict(host_environment)
        )

        # No override: the host defaults still answer ordinary evaluate().
        assert Marker('platform_machine == "arm64"').evaluate() is True
        # A partial override still merges over the host defaults.
        assert (
            Marker('sys_platform == "win32" and platform_machine == "arm64"').evaluate(
                {"sys_platform": "win32"}
            )
            is True
        )


class TestPartialExtras:
    @pytest.mark.parametrize(
        ("expression", "environment", "expected"),
        [
            ('extra == "Fancy.Feature"', {"extra": "Fancy.Feature"}, "match"),
            ('extra == "fancy-feature"', {"extra": "Fancy.Feature"}, "match"),
            ('extra == "docs"', {"extra": "gpu"}, "excluded"),
            ('extra != "gpu"', {"extra": "docs"}, "match"),
            ('extra == "gpu"', {"extra": {"GPU", "Docs"}}, "match"),
            ('extra != "gpu"', {"extra": {"gpu"}}, "excluded"),
            ('extra == ""', {"extra": None}, "match"),
            ('"docs" in extras', {"extras": {"Docs"}}, "match"),
            (
                '"dev" in dependency_groups',
                {"dependency_groups": frozenset({"docs"})},
                "excluded",
            ),
            (
                '"Fancy.Feature" in extras',
                {"extras": frozenset({"fancy-feature"})},
                "match",
            ),
        ],
    )
    def test_extra_comparison_and_normalization_are_reused(
        self,
        expression: str,
        environment: dict[str, Any],
        expected: str,
    ) -> None:
        result = Marker(expression).evaluate_partial(
            cast("Mapping[str, str | AbstractSet[str]]", environment)
        )

        assert result.status == expected
        assert result.missing == ()

    def test_missing_extra_is_unresolved_not_empty_string(self) -> None:
        result = Marker('extra == "docs"').evaluate_partial({})

        assert result.status == "unresolved"
        assert result.missing == ("extra",)

    @pytest.mark.parametrize(
        "expression",
        [
            'extra ~= "gpu"',
            'extra < "gpu"',
            '"gpu" in extra',
        ],
    )
    def test_undefined_extra_comparison_still_raises(self, expression: str) -> None:
        with pytest.raises(UndefinedComparison):
            Marker(expression).evaluate_partial({"extra": frozenset({"gpu"})})


class TestPartialCompositionAndParity:
    def test_programmatically_combined_markers_keep_logic(self) -> None:
        windows = Marker('sys_platform == "win32"')
        arm = Marker('platform_machine == "arm64"')

        both = windows & arm
        either = windows | arm

        assert str(both) == 'sys_platform == "win32" and platform_machine == "arm64"'
        assert str(either) == 'sys_platform == "win32" or platform_machine == "arm64"'
        assert both.evaluate_partial(KNOWN_WIN32).is_unresolved
        assert either.evaluate_partial(KNOWN_WIN32).is_match
        assert both.evaluate_partial(
            {"sys_platform": "win32", "platform_machine": "arm64"}
        ).is_match

    @pytest.mark.parametrize(
        "source",
        [
            'sys_platform == "win32"',
            'sys_platform != "linux"',
            'platform_machine == "arm64"',
            'python_version >= "3.10"',
            'python_full_version == "3.12.4"',
            'os_name == "nt" and platform_system == "Windows"',
            'sys_platform == "linux" or platform_machine == "ARM64"',
            'sys_platform == "win32" and platform_machine == "arm64"',
            'extra == "docs"',
            'extra == "Fancy.Feature"',
            'extra != "gpu"',
            'extra == "gpu" and "docs" in extras',
            '"docs" in extras',
            '"dev" in dependency_groups',
            '(sys_platform == "win32" or os_name == "posix") and python_version < "4"',
        ],
    )
    def test_complete_partial_environment_matches_evaluate(self, source: str) -> None:
        marker = Marker(source)
        result = marker.evaluate_partial(
            cast("Mapping[str, str | AbstractSet[str]]", FULL_ENVIRONMENT)
        )
        ordinary = marker.evaluate(FULL_ENVIRONMENT)

        assert result.missing == ()
        assert result.value is ordinary
        assert result.status == ("match" if ordinary else "excluded")
