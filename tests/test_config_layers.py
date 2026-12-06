from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from unittest.mock import Mock

import pytest

import hypercorn
import hypercorn.__main__ as hypercorn_main
from hypercorn.config import Config
from hypercorn.config_layers import (
    CLEAR,
    WITHDRAW,
    ConfigLayer,
    ConfigurationRelease,
    ConfigPreviewError,
    LayeredConfig,
    preview_config,
    publish_preview,
    validate_config,
)

WORK_ROOT = Path(__file__).parent / "_layer_work"


@pytest.fixture
def workdir(request: pytest.FixtureRequest) -> Path:
    path = WORK_ROOT / f"{request.node.name}_{os.getpid()}"
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _write(path: Path, name: str, content: str) -> Path:
    target = path / name
    target.write_text(content, encoding="utf-8")
    return target


BASE_TOML = (
    'server_names = ["base.example.com"]\n'
    'root_path = "/mount/"\n'
)


def test_acceptance_error_preview_then_fixed_comparison(workdir: Path) -> None:
    """Small inputs + stub activator: one rejected preview, then the fixed one."""
    base = _write(workdir, "base.toml", BASE_TOML)
    runtime = _write(workdir, "runtime.toml", "server_names = []\nworkers = 0\n")
    cli_fields = {"use_reloader": True}

    bad = preview_config(base=str(base), runtime=str(runtime), cli=cli_fields)

    # The error preview reports the combined worker-count / reload-mode fault.
    assert isinstance(bad, LayeredConfig)
    assert bad.ok is False
    assert bad.valid is False
    codes = {issue.code for issue in bad.errors}
    assert "reload_without_workers" in codes
    combo = next(issue for issue in bad.errors if issue.code == "reload_without_workers")
    assert combo.message == "Cannot reload without workers"
    assert combo.fields == ("workers", "use_reloader")

    # server_names is explicitly cleared by the runtime layer; the base value
    # is retained as the overridden original and the CLI never mentions it.
    server_names = bad.trace("server_names")
    assert server_names.value == []
    assert server_names.final_value == []
    assert server_names.status == "cleared"
    assert server_names.adopted_layer == "runtime"
    assert server_names.layer == "runtime"
    assert server_names.raw == []
    assert server_names.is_cleared is True
    assert server_names.overridden_value == ["base.example.com"]
    assert server_names.original_value == ["base.example.com"]
    assert [
        (declaration.layer, declaration.state)
        for declaration in server_names.declarations
    ] == [
        ("base", "declared"),
        ("runtime", "cleared"),
        ("cli", "absent"),
    ]
    compared = server_names.compare()
    assert compared["base"]["raw"] == ["base.example.com"]
    assert compared["runtime"]["state"] == "cleared"
    assert compared["cli"]["state"] == "absent"

    # The base mount prefix is normalized (trailing slash removed) and kept.
    root_path = bad.trace("root_path")
    assert root_path.value == "/mount"
    assert root_path.raw == "/mount/"
    assert root_path.adopted_layer == "base"
    assert root_path.status == "declared"
    assert [
        (declaration.layer, declaration.state)
        for declaration in root_path.declarations
    ] == [
        ("base", "declared"),
        ("runtime", "absent"),
        ("cli", "absent"),
    ]

    # The two halves of the combination come from different layers.
    assert bad.trace("workers").value == 0
    assert bad.trace("workers").adopted_layer == "runtime"
    assert bad.trace("use_reloader").value is True
    assert bad.trace("use_reloader").adopted_layer == "cli"

    # The rendered preview and JSON both preserve the explanation.
    report = bad.report()
    assert "adopted by  : runtime (status=cleared)" in report
    assert "overridden  : base=['base.example.com'][declared]" in report
    assert "Cannot reload without workers" in report
    assert "/mount" in report
    serialized = json.loads(bad.to_json())
    assert serialized["ok"] is False
    assert serialized["traces"]["server_names"]["adopted_layer"] == "runtime"

    # The invalid preview is not activated: the local stub is never called and
    # the release keeps no new active configuration.
    activator = Mock()
    release = ConfigurationRelease(activator=activator)
    rejected = release.publish(bad)
    assert rejected.published is False
    assert isinstance(rejected.error, ConfigPreviewError)
    activator.assert_not_called()
    assert release.active_config is None

    direct = publish_preview(bad, activator=Mock())
    assert direct.published is False
    with pytest.raises(ConfigPreviewError):
        publish_preview(bad, activator=Mock(), raise_on_error=True)

    # Fix the same input (worker count) and preview again with identical args.
    runtime.write_text("server_names = []\nworkers = 1\n", encoding="utf-8")
    fixed = preview_config(base=str(base), runtime=str(runtime), cli=cli_fields)

    assert fixed.ok is True
    assert fixed.errors == []
    assert "Verdict: VALID" in fixed.report()

    # The deliberate clear and the base mount prefix survive the fix.
    fixed_names = fixed.trace("server_names")
    assert fixed_names.value == []
    assert fixed_names.status == "cleared"
    assert fixed_names.adopted_layer == "runtime"
    assert fixed_names.overridden_value == ["base.example.com"]
    fixed_root = fixed.trace("root_path")
    assert fixed_root.value == "/mount"
    assert fixed_root.adopted_layer == "base"
    assert fixed.trace("workers").value == 1

    # The corrected preview is published through the stub exactly once and
    # becomes the release's active configuration.
    accepted = release.publish(fixed)
    assert accepted.published is True
    activator.assert_called_once_with(fixed.config)
    assert release.active_config is fixed.config
    activated = activator.call_args.args[0]
    assert isinstance(activated, Config)
    assert activated.server_names == []
    assert activated.root_path == "/mount"
    assert activated.workers == 1
    assert activated.use_reloader is True

    # The preserved before/after contrast.
    assert bad.trace("workers").value == 0
    assert fixed.trace("workers").value == 1
    assert not bad.ok and fixed.ok


def test_clear_withdraw_and_absent_are_distinct() -> None:
    # Explicit empty list clears the inherited list.
    cleared = preview_config(base={"server_names": ["a"]}, runtime={"server_names": []})
    trace = cleared.trace("server_names")
    assert trace.status == "cleared"
    assert trace.value == []
    assert trace.adopted_layer == "runtime"
    assert trace.overridden_value == ["a"]

    # The WITHDRAW marker retracts the runtime override; resolution falls
    # through to the base value while the withdrawal stays visible.
    withdrawn = preview_config(
        base={"server_names": ["a", "b"]},
        runtime={"server_names": WITHDRAW},
    )
    trace = withdrawn.trace("server_names")
    assert trace.value == ["a", "b"]
    assert trace.adopted_layer == "base"
    assert trace.status == "declared"
    assert trace.was_withdrawn is True
    assert {d.layer: d.state for d in trace.declarations} == {
        "base": "declared",
        "runtime": "withdrawn",
        "cli": "absent",
    }

    # The CLEAR sentinel is equivalent to an explicit empty-list declaration.
    sentinel_clear = preview_config(
        base={"server_names": ["a"]}, runtime={"server_names": CLEAR}
    )
    assert sentinel_clear.trace("server_names").value == []
    assert sentinel_clear.trace("server_names").status == "cleared"

    # A field never mentioned by the upper layers is simply absent there and
    # the lower declaration is inherited.
    absent = preview_config(base={"root_path": "/api"}, cli={})
    root = absent.trace("root_path")
    assert root.value == "/api"
    assert root.adopted_layer == "base"
    assert [d.state for d in root.declarations if d.layer != "base"] == [
        "absent",
        "absent",
    ]

    # Withdrawing a layer's override operationally removes the declaration.
    runtime_layer = ConfigLayer.from_mapping(
        {"server_names": ["runtime"], "workers": 3}, name="runtime"
    )
    runtime_layer.withdraw("server_names")
    assert "server_names" not in runtime_layer.declarations
    merged = preview_config(
        layers=[
            ConfigLayer("base", {"server_names": ["base"]}),
            runtime_layer,
            ConfigLayer("cli", {}),
        ]
    )
    assert merged.trace("server_names").adopted_layer == "base"
    assert merged.trace("workers").value == 3


def test_same_field_in_upper_two_layers_is_comparable() -> None:
    preview = preview_config(
        base={"server_names": ["base.example"]},
        runtime={"server_names": ["runtime.example"]},
        cli={"server_names": ["cli.example"]},
    )
    trace = preview.trace("server_names")
    assert trace.value == ["cli.example"]
    assert trace.adopted_layer == "cli"
    assert trace.status == "overridden"
    assert [item.layer for item in trace.overridden_values] == ["base", "runtime"]
    assert trace.overridden_value == ["runtime.example"]
    compared = trace.compare()
    assert compared["base"]["value"] == ["base.example"]
    assert compared["runtime"]["value"] == ["runtime.example"]
    assert compared["cli"]["value"] == ["cli.example"]
    assert preview.fields["server_names"] is trace


def test_validation_flags_invalid_worker_count_and_class() -> None:
    assert validate_config(Config()) == []

    config = Config()
    config.workers = -1
    config.worker_class = "gunicorn"
    issues = validate_config(config)
    codes = {issue.code for issue in issues}
    assert "invalid_workers" in codes
    assert "unknown_worker_class" in codes
    assert any("No worker of class" in issue.message for issue in issues)

    combo = Config()
    combo.workers = 0
    combo.use_reloader = True
    combo_issues = validate_config(combo)
    assert any(issue.code == "reload_without_workers" for issue in combo_issues)


def test_legacy_entry_points_and_exports_remain() -> None:
    toml_path = Path(__file__).parent / "assets" / "config.toml"
    config = Config.from_toml(str(toml_path))
    assert config.access_log_format == "bob"
    assert config.bind == ["127.0.0.1:5555"]
    assert config.h11_max_incomplete_size == 4

    assert hypercorn.Config is Config
    assert hypercorn.preview_config is preview_config
    from hypercorn.config import preview_config as config_module_preview

    assert config_module_preview is preview_config
    import hypercorn.layers as layers_module

    assert layers_module.preview_config is preview_config
    assert layers_module.ConfigLayer is ConfigLayer


def test_cli_preview_reports_error_then_fixed(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _write(workdir, "base.toml", BASE_TOML)
    runtime = _write(workdir, "runtime.toml", "server_names = []\nworkers = 0\n")

    bad_rc = hypercorn_main.main(
        [
            "--preview",
            "--config",
            str(base),
            "--runtime-config",
            str(runtime),
            "--reload",
            "asgi:App",
        ]
    )
    bad_output = capsys.readouterr().out
    assert bad_rc == 1
    assert "Cannot reload without workers" in bad_output
    assert "adopted by  : runtime (status=cleared)" in bad_output
    assert "/mount" in bad_output

    runtime.write_text("server_names = []\nworkers = 1\n", encoding="utf-8")
    good_rc = hypercorn_main.main(
        [
            "--preview",
            "--config",
            str(base),
            "--runtime-config",
            str(runtime),
            "--reload",
            "asgi:App",
        ]
    )
    good_output = capsys.readouterr().out
    assert good_rc == 0
    assert "Verdict: VALID" in good_output
    assert "adopted by  : runtime (status=cleared)" in good_output


def test_cli_preview_json(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _write(workdir, "base.toml", BASE_TOML)
    rc = hypercorn_main.main(
        ["--preview", "--preview-json", "--config", str(base), "asgi:App"]
    )
    output = capsys.readouterr().out
    assert rc == 0
    data = json.loads(output)
    assert data["ok"] is True
    assert data["traces"]["root_path"]["value"] == "/mount"
    assert data["traces"]["root_path"]["adopted_layer"] == "base"


def test_cli_without_preview_still_activates_run(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_mock = Mock(return_value=0)
    monkeypatch.setattr(hypercorn_main, "run", run_mock)
    base = _write(workdir, "base.toml", 'root_path = "/mount"\n')

    rc = hypercorn_main.main(["--config", str(base), "asgi:App"])

    assert rc == 0
    run_mock.assert_called_once()
    config = run_mock.call_args.args[0]
    assert isinstance(config, Config)
    assert config.root_path == "/mount"
    assert config.workers == 1
