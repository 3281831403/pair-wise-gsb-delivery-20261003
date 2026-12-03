# SPDX-License-Identifier: MIT

from __future__ import annotations

import hashlib
import json
import pathlib
import textwrap

import pytest

import build
import build.__main__ as build_main


FAIL_AFTER_FIRST_WHEEL = textwrap.dedent("""\
    import io
    from pathlib import Path
    import tarfile

    def build_sdist(sdist_directory, config_settings=None):
        root = Path(__file__).parent
        name = 'demo-1.0.0.tar.gz'
        with tarfile.open(Path(sdist_directory) / name, 'w:gz') as archive:
            for member, data in {
                'demo-1.0.0/PKG-INFO': b'Metadata-Version: 2.2\\nName: demo\\nVersion: 1.0.0\\n',
                'demo-1.0.0/pyproject.toml': (root / 'pyproject.toml').read_bytes(),
                'demo-1.0.0/backend.py': (root / 'backend.py').read_bytes(),
            }.items():
                info = tarfile.TarInfo(member)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        return name

    def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
        counter = Path(__file__).with_name('wheel-count')
        count = int(counter.read_text()) + 1 if counter.is_file() else 1
        counter.write_text(str(count))
        if count == 1:
            name = 'a-1.0.0-py3-none-any.whl'
            (Path(wheel_directory) / name).write_bytes(b'current a')
            return name
        raise RuntimeError('b build failed')
""")

RETURN_STALE_WHEEL = textwrap.dedent("""\
    from pathlib import Path

    def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
        return 'b.whl'
""")


def write_project(path: pathlib.Path, backend: str) -> pathlib.Path:
    path.mkdir()
    path.joinpath('pyproject.toml').write_text(
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n',
        encoding='utf-8',
    )
    path.joinpath('backend.py').write_text(backend, encoding='utf-8')
    return path


def test_failed_stage_receipt_excludes_stale_artifact(tmp_path: pathlib.Path) -> None:
    project = write_project(tmp_path / 'project', FAIL_AFTER_FIRST_WHEEL)
    outdir = tmp_path / 'dist'
    outdir.mkdir()
    outdir.joinpath('b.whl').write_bytes(b'old b')
    report = tmp_path / 'report.json'

    with pytest.raises(build.BuildBackendException):
        build_main.build_package_via_sdist(
            project,
            outdir,
            ['wheel', 'wheel'],
            isolation=False,
            skip_dependency_check=True,
            sdist_extract_dir=tmp_path / 'extract',
            report=report,
        )

    assert not report.exists()
    receipt_path = pathlib.Path(build_main._stage_receipt_path(report))
    receipt = json.loads(receipt_path.read_text(encoding='utf-8'))

    assert receipt['complete'] is False
    assert [artifact['name'] for artifact in receipt['artifacts']] == [
        'demo-1.0.0.tar.gz',
        'a-1.0.0-py3-none-any.whl',
    ]
    assert [artifact['status'] for artifact in receipt['artifacts']] == ['ready', 'ready']
    assert [stage['status'] for stage in receipt['stages']] == ['ready', 'ready', 'failed']

    sdist = receipt['artifacts'][0]
    wheel = receipt['artifacts'][1]
    assert wheel['input']['id'] == sdist['id']
    assert wheel['input']['hashes']['sha256'] == sdist['hashes']['sha256']
    assert outdir.joinpath('b.whl').read_bytes() == b'old b'


def test_successful_build_publishes_verified_artifacts(tmp_path: pathlib.Path) -> None:
    backend = FAIL_AFTER_FIRST_WHEEL.replace(
        "    raise RuntimeError('b build failed')",
        "    name = 'b-1.0.0-py3-none-any.whl'\n"
        "    (Path(wheel_directory) / name).write_bytes(b'current b')\n"
        "    return name",
    )
    project = write_project(tmp_path / 'project', backend)
    outdir = tmp_path / 'dist'
    outdir.mkdir()
    outdir.joinpath('b.whl').write_bytes(b'old b')
    report = tmp_path / 'report.json'

    built = build_main.build_package_via_sdist(
        project,
        outdir,
        ['wheel', 'wheel'],
        isolation=False,
        skip_dependency_check=True,
        sdist_extract_dir=tmp_path / 'extract',
        report=report,
    )

    assert built == ['demo-1.0.0.tar.gz', 'a-1.0.0-py3-none-any.whl', 'b-1.0.0-py3-none-any.whl']
    payload = json.loads(report.read_text(encoding='utf-8'))
    assert payload['complete'] is True
    assert [artifact['status'] for artifact in payload['artifacts']] == ['published', 'published', 'published']
    receipt = json.loads(
        pathlib.Path(build_main._stage_receipt_path(report)).read_text(encoding='utf-8')
    )
    assert receipt['complete'] is True


def test_rerun_tracks_confirmed_sdist_input(tmp_path: pathlib.Path) -> None:
    project = write_project(tmp_path / 'project', FAIL_AFTER_FIRST_WHEEL)
    outdir = tmp_path / 'dist'
    outdir.mkdir()
    first_report = tmp_path / 'first.json'

    with pytest.raises(build.BuildBackendException):
        build_main.build_package_via_sdist(
            project,
            outdir,
            ['wheel', 'wheel'],
            isolation=False,
            skip_dependency_check=True,
            sdist_extract_dir=tmp_path / 'extract-first',
            report=first_report,
        )

    sdist = outdir / 'demo-1.0.0.tar.gz'
    rerun_report = tmp_path / 'rerun.json'
    built = build_main.build_package_via_sdist(
        project,
        outdir,
        ['wheel'],
        isolation=False,
        skip_dependency_check=True,
        sdist_extract_dir=tmp_path / 'extract-rerun',
        sdist=sdist,
        report=rerun_report,
    )

    assert built == ['demo-1.0.0.tar.gz', 'a-1.0.0-py3-none-any.whl']
    payload = json.loads(rerun_report.read_text(encoding='utf-8'))
    assert payload['complete'] is True
    assert payload['inputs'][0]['name'] == sdist.name
    assert payload['artifacts'][-1]['input']['id'] == payload['inputs'][0]['id']
    assert payload['artifacts'][-1]['input']['hashes']['sha256'] == payload['inputs'][0]['hashes']['sha256']


def test_backend_cannot_claim_unchanged_pre_existing_file(tmp_path: pathlib.Path) -> None:
    project = write_project(tmp_path / 'project', RETURN_STALE_WHEEL)
    outdir = tmp_path / 'dist'
    outdir.mkdir()
    outdir.joinpath('b.whl').write_bytes(b'old b')
    report = tmp_path / 'report.json'

    with pytest.raises(build.BuildException, match='pre-existing artifact'):
        build_main.build_package(
            project,
            outdir,
            ['wheel'],
            isolation=False,
            skip_dependency_check=True,
            report=report,
        )

    assert not report.exists()
    receipt = json.loads(
        pathlib.Path(build_main._stage_receipt_path(report)).read_text(encoding='utf-8')
    )
    assert receipt['artifacts'] == []
    assert receipt['stages'][-1]['status'] == 'failed'
    assert outdir.joinpath('b.whl').read_bytes() == b'old b'


def test_same_name_in_later_stage_keeps_earlier_record(tmp_path: pathlib.Path) -> None:
    outdir = tmp_path / 'dist'
    outdir.mkdir()
    report = tmp_path / 'report.json'
    artifact = outdir / 'same.whl'
    journal = build_main._BuildJournal(report, outdir, tmp_path)

    first = journal.begin('wheel', source=tmp_path)
    artifact.write_bytes(b'first contents')
    journal.ready(first, artifact)

    second = journal.begin('wheel', source=tmp_path)
    artifact.write_bytes(b'second contents')
    journal.ready(second, artifact)
    journal.publish()

    payload = json.loads(report.read_text(encoding='utf-8'))
    assert len(payload['artifacts']) == 2
    assert payload['artifacts'][0]['superseded'] is True
    assert payload['artifacts'][0]['hashes']['sha256'] == hashlib.sha256(b'first contents').hexdigest()
    assert payload['artifacts'][1]['status'] == 'published'
    assert payload['artifacts'][1]['hashes']['sha256'] == hashlib.sha256(b'second contents').hexdigest()
    assert len(payload['stages']) == 2
    assert payload['stages'][0]['superseded'] is True
