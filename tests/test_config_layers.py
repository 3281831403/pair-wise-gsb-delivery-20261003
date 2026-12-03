# SPDX-License-Identifier: MIT

from __future__ import annotations

import os
import shutil
import tempfile
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_mock

import build
import build.__main__ as build_main


PROBE_JSON = '{"list":["a","b"],"optional":null}'
PROBE_CLI = ['list=c', 'list=d']


def _resolve(config_json: Any, config_settings: Any, **kwargs: Any) -> dict[str, Any]:
    args = SimpleNamespace(
        config_json=config_json,
        config_settings=config_settings,
        layered_config=kwargs.pop('layered_config', None),
        config_merge_policies=kwargs.pop('config_merge_policies', None),
    )
    return dict(build_main._resolve_config_settings(args))


def test_acceptance_scenario_appends_cli_values_and_keeps_null() -> None:
    result = _resolve(PROBE_JSON, PROBE_CLI)

    assert result == {'list': ['a', 'b', 'c', 'd'], 'optional': None}
    assert isinstance(result['list'], list)
    assert all(isinstance(item, str) for item in result['list'])
    # An explicit null is present and distinguishable from a key that was never provided.
    assert 'optional' in result
    assert result['optional'] is None
    assert 'absent' not in result


def test_probe_style_call_without_new_attributes_merges() -> None:
    # The pinned acceptance probe builds a bare SimpleNamespace with only the two sources.
    args = SimpleNamespace(config_json=PROBE_JSON, config_settings=PROBE_CLI)
    assert dict(build_main._resolve_config_settings(args)) == {
        'list': ['a', 'b', 'c', 'd'],
        'optional': None,
    }


def test_json_value_types_are_not_stringified() -> None:
    result = _resolve(
        '{"count": 2, "enabled": true, "nothing": null, "nested": {"values": [1, true, null]}}',
        ['plain=value'],
    )

    assert result['count'] is 2
    assert isinstance(result['count'], int)
    assert result['enabled'] is True
    assert isinstance(result['enabled'], bool)
    assert result['nothing'] is None
    assert result['nested'] == {'values': [1, True, None]}
    assert result['plain'] == 'value'


def test_plan_is_a_snapshot_independent_of_later_baseline_mutation() -> None:
    baseline = {'list': ['a', 'b'], 'optional': None}
    plan = build_main.build_config_plan(config_json=baseline, config_settings=PROBE_CLI)

    # The caller mutates the shared baseline after the plan was generated.
    baseline['list'].append('mutated')
    baseline['optional'] = 'changed'
    baseline['added_after_plan'] = True

    assert plan.as_dict() == {'list': ['a', 'b', 'c', 'd'], 'optional': None}

    snapshot = plan.as_dict()
    snapshot['list'].append('caller-mutation')
    assert plan.as_dict()['list'] == ['a', 'b', 'c', 'd']


def test_conflict_list_to_scalar_locates_layer_and_key() -> None:
    with pytest.raises(build.ConfigSettingsMergeError) as exc_info:
        build_main.build_config_plan(
            config_json='{"tags": ["a", "b"]}',
            config_settings=['tags=single'],
        )

    error = exc_info.value
    assert error.key == 'tags'
    assert error.layers == ('config-json', 'config-setting')
    message = str(error)
    assert "'tags'" in message
    assert 'config-json' in message
    assert 'config-setting' in message


def test_scalar_to_list_shape_conflict_is_reported() -> None:
    with pytest.raises(build.ConfigSettingsMergeError) as exc_info:
        build_main.build_config_plan(
            config_json='{"tags": "baseline"}',
            config_settings=['tags=a', 'tags=b'],
        )
    assert exc_info.value.key == 'tags'
    assert 'config-json' in str(exc_info.value)
    assert 'config-setting' in str(exc_info.value)


def test_replace_policy_lets_higher_layer_win_over_list() -> None:
    plan = build_main.build_config_plan(
        config_json='{"tags": ["a", "b"], "keep": "x"}',
        config_settings=['tags=single'],
        merge_policies={'tags': 'replace'},
    )
    assert plan.as_dict() == {'tags': 'single', 'keep': 'x'}


def test_append_policy_concatenates_scalar_and_list() -> None:
    plan = build_main.build_config_plan(
        config_json='{"tags": "base"}',
        config_settings=['tags=c', 'tags=d'],
        merge_policies=['tags=append'],
    )
    assert plan.as_dict() == {'tags': ['base', 'c', 'd']}


def test_append_policy_for_list_matches_default_order() -> None:
    plan = build_main.build_config_plan(
        config_json=PROBE_JSON,
        config_settings=PROBE_CLI,
        merge_policies=['list=append'],
    )
    assert plan.as_dict() == {'list': ['a', 'b', 'c', 'd'], 'optional': None}


@pytest.mark.parametrize('policies', [{'tags': 'bogus'}, ['tags=maybe'], ['no-equals']])
def test_invalid_policy_declaration_rejected(policies: object) -> None:
    with pytest.raises(build.ConfigSettingsMergeError):
        build_main.build_config_plan(config_settings=['tags=1'], merge_policies=policies)  # type: ignore[arg-type]


def test_single_json_keeps_original_rules() -> None:
    result = _resolve('{"one": 1, "nothing": null}', None)
    assert result == {'one': 1, 'nothing': None}


def test_single_cli_keeps_repeated_values_as_list() -> None:
    result = _resolve(None, ['--flag=a', '--flag=b'])
    assert result == {'--flag': ['a', 'b']}


def test_no_sources_returns_empty_mapping() -> None:
    assert _resolve(None, None) == {}


def test_combined_sources_without_cli_flag_still_errors(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        build_main.main(['-Cone=1', '--config-json={"two": 2}'])
    assert 'not allowed with argument' in capsys.readouterr().err


def test_layered_cli_forwards_merged_snapshot(
    mocker: pytest_mock.MockerFixture,
) -> None:
    captured: dict[str, Any] = {}

    def fake_via_sdist(srcdir: str, outdir: str, **kwargs: Any) -> list[str]:
        captured.update(kwargs)
        return ['demo-1.0.0-py3-none-any.whl']

    mocker.patch('build.__main__.build_package_via_sdist', side_effect=fake_via_sdist)
    mocker.patch('build.__main__.build_package', return_value=['demo-1.0.0.tar.gz'])

    build_main.main(
        [
            '--layered-config',
            f'--config-json={PROBE_JSON}',
            '-Clist=c',
            '-Clist=d',
            '--config-merge-policy=list=append',
            '--no-isolation',
            '--skip-dependency-check',
        ]
    )

    assert captured['config_settings'] == {'list': ['a', 'b', 'c', 'd'], 'optional': None}
    assert isinstance(captured['config_settings']['list'], list)


def test_same_snapshot_reaches_dependency_check_and_build(
    mocker: pytest_mock.MockerFixture,
) -> None:
    snapshot = build_main.build_config_plan(config_json=PROBE_JSON, config_settings=PROBE_CLI).as_dict()
    check_dependencies = mocker.patch('build.ProjectBuilder.check_dependencies', return_value=[])
    build = mocker.patch(
        'build.ProjectBuilder.build',
        return_value='demo-1.0.0-py3-none-any.whl',
    )
    out_dir = tempfile.mkdtemp(prefix='build-config-snapshot-')
    package_test_flit = os.path.join(
        os.path.dirname(__file__),
        'packages',
        'test-flit',
    )

    try:
        built = build_main.build_package(
            package_test_flit,
            out_dir,
            ['wheel'],
            config_settings=snapshot,
            isolation=False,
            skip_dependency_check=False,
        )

        assert built == ['demo-1.0.0-py3-none-any.whl']
        dependency_settings = check_dependencies.call_args.args[1]
        build_settings = build.call_args.args[2]
        assert dependency_settings is snapshot
        assert build_settings is snapshot
        assert dependency_settings == {'list': ['a', 'b', 'c', 'd'], 'optional': None}
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def test_merge_error_is_public_build_exception() -> None:
    assert issubclass(build.ConfigSettingsMergeError, build.BuildException)
