import base64
import hashlib
import zipfile
from pathlib import Path

import pytest

import installer
from installer.destinations import (
    InstallationResult,
    InstalledFile,
    StagedSchemeDestination,
)
from installer.sources import WheelFile
from installer.utils import SCHEME_NAMES


def _hash(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _build_wheel(
    wheel_path: Path,
    *,
    name: str = "fancy",
    version: str = "1.0.0",
    a_bytes: bytes,
    b_bytes: bytes,
    with_entrypoint: bool = False,
) -> Path:
    """Build a minimal wheel whose only package files are a.py and b.py."""
    dist_info = f"{name}-{version}.dist-info"
    files: dict[str, bytes] = {
        f"{name}/a.py": a_bytes,
        f"{name}/b.py": b_bytes,
        f"{dist_info}/WHEEL": (
            b"Wheel-Version: 1.0\n"
            b"Generator: magic (1.0.0)\n"
            b"Root-Is-Purelib: true\n"
            b"Tag: py3-none-any\n"
        ),
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n".encode()
        ),
        f"{dist_info}/top_level.txt": f"{name}\n".encode(),
    }
    if with_entrypoint:
        files[f"{dist_info}/entry_points.txt"] = (
            b"[console_scripts]\nfancy = fancy:main\n"
        )

    record_lines = [
        f"{path},{_hash(data)},{len(data)}" for path, data in files.items()
    ]
    record_lines.append(f"{dist_info}/RECORD,,")
    files[f"{dist_info}/RECORD"] = ("\n".join(record_lines) + "\n").encode()

    with zipfile.ZipFile(wheel_path, "w") as archive:
        for arcname, data in files.items():
            archive.writestr(arcname, data)
    return wheel_path


@pytest.fixture()
def scheme_dirs(tmp_path):
    scheme_dict = {}
    for scheme in SCHEME_NAMES:
        directory = tmp_path / scheme
        directory.mkdir()
        scheme_dict[scheme] = str(directory)
    return scheme_dict


def _make_destination(scheme_dict):
    return StagedSchemeDestination(scheme_dict, "/my/python", "posix")


def _purelib(scheme_dict, *parts):
    return Path(scheme_dict["purelib"]).joinpath(*parts)


class TestStagedCommit:
    def test_commit_switches_all_files_together(self, scheme_dirs, tmp_path):
        old_a, old_b = b"old a\n", b"old b\n"
        new_a, new_b = b"new a\n", b"new b\n"

        # A previous version is already installed in the target tree.
        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl",
            a_bytes=old_a,
            b_bytes=old_b,
        )
        destination = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, destination, {})
        destination.commit()

        assert _purelib(scheme_dirs, "fancy", "a.py").read_bytes() == old_a
        assert _purelib(scheme_dirs, "fancy", "b.py").read_bytes() == old_b

        # Build and stage the upgraded version, but do not commit yet.
        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl",
            a_bytes=new_a,
            b_bytes=new_b,
        )
        upgrade = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, upgrade, {})

        # While staged (uncommitted), the real tree still holds the old bytes.
        assert _purelib(scheme_dirs, "fancy", "a.py").read_bytes() == old_a
        assert _purelib(scheme_dirs, "fancy", "b.py").read_bytes() == old_b

        result = upgrade.commit()

        assert isinstance(result, InstallationResult)
        assert _purelib(scheme_dirs, "fancy", "a.py").read_bytes() == new_a
        assert _purelib(scheme_dirs, "fancy", "b.py").read_bytes() == new_b
        record_bytes = _purelib(
            scheme_dirs, "fancy-1.0.0.dist-info", "RECORD"
        ).read_bytes()
        # The committed RECORD hashes the new, not the old, contents.
        assert _hash(new_a).split("=", 1)[1] in record_bytes.decode()
        assert _hash(old_a).split("=", 1)[1] not in record_bytes.decode()

    def test_failed_commit_rolls_back_and_retry_succeeds(
        self, scheme_dirs, tmp_path, monkeypatch
    ):
        old_a, old_b = b"old a\n", b"old b\n"
        new_a, new_b = b"new a\n", b"new b\n"

        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl",
            a_bytes=old_a,
            b_bytes=old_b,
        )
        first = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, first, {})
        first.commit()
        old_record = _purelib(
            scheme_dirs, "fancy-1.0.0.dist-info", "RECORD"
        ).read_bytes()

        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl",
            a_bytes=new_a,
            b_bytes=new_b,
        )

        # First attempt: only the first target may be replaced; the second
        # replacement is refused.
        failing = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, failing, {})

        real_swap = failing._swap_file
        attempts = {"count": 0}

        def flaky_swap(staged_path, target_path):
            attempts["count"] += 1
            if attempts["count"] == 2:
                raise PermissionError("simulated disk error")
            return real_swap(staged_path, target_path)

        monkeypatch.setattr(failing, "_swap_file", flaky_swap)

        with pytest.raises(PermissionError, match="simulated disk error"):
            failing.commit()

        # Both files and the RECORD keep their original bytes after rollback.
        assert _purelib(scheme_dirs, "fancy", "a.py").read_bytes() == old_a
        assert _purelib(scheme_dirs, "fancy", "b.py").read_bytes() == old_b
        assert (
            _purelib(
                scheme_dirs, "fancy-1.0.0.dist-info", "RECORD"
            ).read_bytes()
            == old_record
        )
        # No backup or staging leftovers remain in the target tree.
        leftovers = [
            path
            for path in Path(scheme_dirs["purelib"]).rglob("*")
            if path.name.startswith(".is-") or path.name.endswith(".bak")
        ]
        assert leftovers == []

        # A fresh attempt against a writable target commits the whole upgrade.
        retry = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, retry, {})
        result = retry.commit()

        assert _purelib(scheme_dirs, "fancy", "a.py").read_bytes() == new_a
        assert _purelib(scheme_dirs, "fancy", "b.py").read_bytes() == new_b
        assert all(installed.existed for installed in result.replaced)

    def test_failed_commit_on_fresh_tree_leaves_nothing_behind(
        self, scheme_dirs, tmp_path, monkeypatch
    ):
        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl",
            a_bytes=b"a\n",
            b_bytes=b"b\n",
        )
        destination = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, destination, {})

        real_swap = destination._swap_file
        attempts = {"count": 0}

        def fail_after_first(staged_path, target_path):
            attempts["count"] += 1
            if attempts["count"] == 2:
                raise OSError("fresh tree failure")
            return real_swap(staged_path, target_path)

        monkeypatch.setattr(destination, "_swap_file", fail_after_first)
        with pytest.raises(OSError, match="fresh tree failure"):
            destination.commit()

        purelib = Path(scheme_dirs["purelib"])
        # Nothing this deployment created survives the rollback.
        assert not (purelib / "fancy").exists()
        assert not list(purelib.glob("*.bak"))
        assert not any(p.name.startswith(".is-") for p in purelib.rglob("*"))

    def test_result_marks_only_this_installations_boundary(
        self, scheme_dirs, tmp_path
    ):
        # A pre-existing, unrelated resource that this wheel does not manage.
        unrelated = _purelib(scheme_dirs, "other_package", "keep.py")
        unrelated.parent.mkdir(parents=True)
        unrelated.write_bytes(b"not mine\n")

        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl", a_bytes=b"a\n", b_bytes=b"b\n"
        )
        destination = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, destination, {})
        result = destination.commit()

        deployed_paths = {
            (installed.scheme, installed.path) for installed in result.files
        }
        assert ("purelib", "fancy/a.py") in deployed_paths
        assert ("purelib", "fancy/b.py") in deployed_paths
        # The unrelated file is not claimed as part of this deployment.
        assert all(
            installed.path != "other_package/keep.py" for installed in result.files
        )
        assert unrelated.read_bytes() == b"not mine\n"
        assert result.newly_deployed and not result.replaced

    def test_replace_boundary_is_reported_on_upgrade(self, scheme_dirs, tmp_path):
        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl",
            a_bytes=b"old a\n",
            b_bytes=b"old b\n",
        )
        old_destination = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, old_destination, {})
        old_destination.commit()

        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl",
            a_bytes=b"new a\n",
            b_bytes=b"new b\n",
        )
        new_destination = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, new_destination, {})
        result = new_destination.commit()

        replaced_paths = {installed.path for installed in result.replaced}
        assert "fancy/a.py" in replaced_paths
        assert "fancy/b.py" in replaced_paths
        assert all(isinstance(item, InstalledFile) for item in result.files)
        assert result.records

    def test_uncommitted_context_leaves_tree_untouched(self, scheme_dirs, tmp_path):
        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl",
            a_bytes=b"a\n",
            b_bytes=b"b\n",
        )
        with _make_destination(scheme_dirs) as destination:
            with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
                installer.install(source, destination, {})
            purelib = Path(scheme_dirs["purelib"])
            # Staging data exists while inside the context.
            assert any(part.name.startswith(".is-") for part in purelib.rglob("*"))

        purelib = Path(scheme_dirs["purelib"])
        assert not any(purelib.rglob("fancy"))
        assert not any(
            path.name.startswith(".is-") for path in purelib.rglob("*")
        )

    def test_double_commit_is_rejected(self, scheme_dirs, tmp_path):
        _build_wheel(
            tmp_path / "fancy-1.0.0-py3-none-any.whl",
            a_bytes=b"a\n",
            b_bytes=b"b\n",
        )
        destination = _make_destination(scheme_dirs)
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, destination, {})
        destination.commit()
        with pytest.raises(RuntimeError):
            destination.commit()

    def test_commit_and_rollback_across_distinct_scheme_roots(
        self, tmp_path, monkeypatch
    ):
        # Two schemes backed by completely separate base directories (the
        # situation where renaming two directories as one commit is impossible).
        purelib_root = tmp_path / "site-packages"
        scripts_root = tmp_path / "bin"
        purelib_root.mkdir()
        scripts_root.mkdir()
        scheme_dict = {scheme: str(tmp_path / scheme) for scheme in SCHEME_NAMES}
        scheme_dict["purelib"] = str(purelib_root)
        scheme_dict["scripts"] = str(scripts_root)

        # Seed an old install in both roots.
        _build_wheel(tmp_path / "fancy-1.0.0-py3-none-any.whl",
                     a_bytes=b"old a\n", b_bytes=b"old b\n",
                     with_entrypoint=True)
        seeded = StagedSchemeDestination(scheme_dict, "/my/python", "posix")
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, seeded, {})
        seeded.commit()
        script_target = scripts_root / "fancy"
        old_script = script_target.read_bytes()

        _build_wheel(tmp_path / "fancy-1.0.0-py3-none-any.whl",
                     a_bytes=b"new a\n", b_bytes=b"new b\n",
                     with_entrypoint=True)
        upgrade = StagedSchemeDestination(scheme_dict, "/my/python", "posix")
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, upgrade, {})

        # Let the scripts switch and the first purelib switch succeed, then
        # refuse a later purelib replacement. This proves a failure that
        # happens after some roots already changed still rolls everything back.
        real_swap = upgrade._swap_file
        attempts = {"count": 0}

        def fail_midway(staged_path, target_path):
            attempts["count"] += 1
            if attempts["count"] == 3:
                raise PermissionError("purelib root not writable")
            return real_swap(staged_path, target_path)

        monkeypatch.setattr(upgrade, "_swap_file", fail_midway)
        with pytest.raises(PermissionError, match="purelib root not writable"):
            upgrade.commit()

        # Both roots are restored to the previous deployment, independently.
        assert (purelib_root / "fancy" / "a.py").read_bytes() == b"old a\n"
        assert (purelib_root / "fancy" / "b.py").read_bytes() == b"old b\n"
        assert script_target.read_bytes() == old_script

        # A writable retry commits both roots together.
        retry = StagedSchemeDestination(scheme_dict, "/my/python", "posix")
        with WheelFile.open(tmp_path / "fancy-1.0.0-py3-none-any.whl") as source:
            installer.install(source, retry, {})
        retry.commit()
        assert (purelib_root / "fancy" / "a.py").read_bytes() == b"new a\n"
        assert (purelib_root / "fancy" / "b.py").read_bytes() == b"new b\n"

