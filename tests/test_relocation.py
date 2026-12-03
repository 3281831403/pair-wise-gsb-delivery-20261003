"""Tests for relocatable RECORD paths and multi-anchor install layouts."""

import base64
import hashlib
import io
import os
from pathlib import Path

import pytest

from installer.destinations import SchemeDictionaryDestination
from installer.exceptions import NonRelocatableLayoutError
from installer.records import Hash, RecordEntry, parse_record_file
from installer.utils import SCHEME_NAMES


def _make_destination(base: Path, **kwargs) -> SchemeDictionaryDestination:
    scheme_dict = {
        "purelib": str(base / "lib" / "site-packages"),
        "platlib": str(base / "lib" / "site-packages"),
        "headers": str(base / "include" / "fancy"),
        "scripts": str(base / "bin"),
        "data": str(base / "share" / "fancy"),
    }
    return SchemeDictionaryDestination(
        scheme_dict=scheme_dict,
        interpreter="/my/python",
        script_kind="posix",
        **kwargs,
    )


def _read_record(path: Path) -> dict[str, tuple[str, str]]:
    rows = parse_record_file(path.read_text(encoding="utf-8").splitlines())
    return {row[0]: (row[1], row[2]) for row in rows}


class TestRelocatableSameRoot:
    def test_relative_prefixes_within_one_tree(self, tmp_path):
        destination = _make_destination(tmp_path / "env")

        script_entry = destination.write_file(
            "scripts", "my_script", io.BytesIO(b"my script"), False
        )
        data_entry = destination.write_file(
            "data", "data_folder/my_data.bin", io.BytesIO(b"my data"), False
        )
        destination.finalize_installation(
            "purelib",
            "fancy-1.0.0.dist-info/RECORD",
            [("scripts", script_entry), ("data", data_entry)],
        )

        record_path = (
            Path(destination.scheme_dict["purelib"])
            / "fancy-1.0.0.dist-info"
            / "RECORD"
        )
        record = _read_record(record_path)

        # Same-root schemes are expressed relative to the purelib root (the
        # RECORD's own scheme), never as absolute build-machine paths.
        scripts_prefix = "../../bin/"
        data_prefix = "../../share/fancy/"
        assert f"{scripts_prefix}my_script" in record
        assert f"{data_prefix}data_folder/my_data.bin" in record
        for entry_path in record:
            assert not os.path.isabs(entry_path)

    def test_destdir_is_never_recorded(self, tmp_path):
        # The staging (destdir) tree is a build-machine concern; it must not
        # leak into the RECORD, which describes the runtime target layout.
        destdir = tmp_path / "stage"
        destination = _make_destination(
            tmp_path / "env", destdir=str(destdir)
        )
        destination.write_file("data", "my_data.bin", io.BytesIO(b"x"), False)
        destination.finalize_installation(
            "purelib", "fancy-1.0.0.dist-info/RECORD", []
        )

        record_path = (
            destdir
            / Path(destination.scheme_dict["purelib"]).relative_to(
                Path(destination.scheme_dict["purelib"]).anchor
            )
            / "fancy-1.0.0.dist-info"
            / "RECORD"
        )
        record_text = record_path.read_text(encoding="utf-8")
        # Neither the staging directory nor its absolute location may appear.
        assert str(destdir) not in record_text
        assert os.path.abspath(destdir).replace("\\", "/") not in record_text

    def test_relative_entries_resolve_after_relocation(self, tmp_path):
        """End-to-end: write into a destdir stage, move the tree, then verify.

        Distinguishes the three views:
        - physical write location (inside destdir),
        - runtime interpretation (the scheme_dict target layout),
        - RECORD read-back (relative entries resolved against the new root).
        """
        runtime_root = Path(os.path.abspath(tmp_path / "opt" / "env"))
        stage = tmp_path / "stage"
        scheme_dict = {
            "purelib": str(runtime_root / "lib"),
            "platlib": str(runtime_root / "lib"),
            "headers": str(runtime_root / "include"),
            "scripts": str(runtime_root / "bin"),
            "data": str(runtime_root / "share"),
        }
        destination = SchemeDictionaryDestination(
            scheme_dict=scheme_dict,
            interpreter="/my/python",
            script_kind="posix",
            destdir=str(stage),
        )

        payloads = {
            "purelib": ("fancy/__init__.py", b"# purelib payload\n"),
            "scripts": ("fancy-tool", b"#!/my/python\nprint('hi')\n"),
            "data": ("fancy/data.bin", b"\x00\x01data-bytes\n"),
        }
        written = []
        for scheme, (rel_path, payload) in payloads.items():
            entry = destination.write_file(
                scheme, rel_path, io.BytesIO(payload), False
            )
            written.append((scheme, rel_path, payload, entry))

        records = [
            (
                scheme,
                RecordEntry(
                    rel_path,
                    Hash("sha256", base64_hash(payload)),
                    len(payload),
                ),
            )
            for scheme, rel_path, payload, _ in written
        ]
        destination.finalize_installation(
            "purelib", "fancy-1.0.0.dist-info/RECORD", records
        )

        def _anchor_relative(path_text: str) -> Path:
            anchor = Path(path_text).anchor
            return Path(path_text).relative_to(anchor)

        # Physical view: files landed under the staging tree, mirroring the
        # runtime anchor layout.
        staged_tree = stage / _anchor_relative(str(runtime_root))
        staged_record = (
            staged_tree / "lib" / "fancy-1.0.0.dist-info" / "RECORD"
        )
        assert staged_record.is_file()

        # Relocate the whole staged tree to a brand new root on the machine.
        new_root = tmp_path / "relocated" / "env"
        new_root.parent.mkdir(parents=True, exist_ok=True)
        staged_tree.rename(new_root)

        record_in_new_tree = (
            new_root / "lib" / "fancy-1.0.0.dist-info" / "RECORD"
        )
        # RECORD entries of the record's own scheme are relative to the
        # purelib root, and cross-scheme entries resolve from the same base.
        purelib_root = new_root / "lib"
        record_rows = _read_record(record_in_new_tree)

        # Read-back view: every relative entry resolves inside the new tree
        # and its hash still matches the relocated file's contents.
        for scheme, rel_path, payload, _ in written:
            expected_hash = "sha256=" + base64_hash(payload)
            matching = [
                entry_path
                for entry_path in record_rows
                if entry_path.endswith(rel_path)
            ]
            assert matching, f"no RECORD entry for {rel_path}"
            entry_path = matching[0]
            assert not os.path.isabs(entry_path)

            resolved = (purelib_root / entry_path).resolve()
            assert resolved.is_file()
            assert new_root in resolved.parents
            actual_hash = "sha256=" + base64_hash(resolved.read_bytes())
            assert actual_hash == expected_hash
            assert record_rows[entry_path][0] == expected_hash

    def test_legacy_absolute_mode_kept_opt_in(self, tmp_path):
        destination = _make_destination(
            tmp_path / "env", absolute_record_paths=True
        )
        entry = destination.write_file(
            "scripts", "tool", io.BytesIO(b"x"), False
        )
        destination.finalize_installation(
            "purelib",
            "fancy-1.0.0.dist-info/RECORD",
            [("scripts", entry)],
        )
        record_path = (
            Path(destination.scheme_dict["purelib"])
            / "fancy-1.0.0.dist-info"
            / "RECORD"
        )
        entries = list(_read_record(record_path))
        assert entries
        assert all(os.path.isabs(entry) for entry in entries)


def base64_hash(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode(
        "ascii"
    ).rstrip("=")


class TestRecordPrefixConfiguration:
    def test_prefixes_normalised_to_forward_slashes_and_trailing_slash(
        self, tmp_path
    ):
        destination = _make_destination(
            tmp_path / "env",
            record_prefixes={"data": os.path.join("some", "external", "root")},
        )
        prefix = destination.record_prefixes["data"]
        assert "\\" not in prefix
        assert prefix.endswith("/")
        assert prefix.replace("/", os.sep).rstrip(os.sep).endswith(
            os.path.join("external", "root")
        )

    def test_preflight_is_memoized(self, tmp_path, monkeypatch):
        destination = _make_destination(tmp_path / "env")
        calls = []
        original = destination._validate_scheme_anchor

        def spy(record_scheme, file_scheme):
            calls.append((record_scheme, file_scheme))
            return original(record_scheme, file_scheme)

        monkeypatch.setattr(destination, "_validate_scheme_anchor", spy)
        destination.preflight()
        first_call_count = len(calls)
        # A second preflight must short-circuit for both record schemes.
        destination.preflight()
        assert len(calls) == first_call_count

    def test_unknown_scheme_prefix_rejected_on_any_platform(self, tmp_path):
        destination = _make_destination(
            tmp_path / "env", record_prefixes={"bogus": "x"}
        )
        with pytest.raises(ValueError, match="unknown scheme"):
            destination.validate_layout("purelib")

    def test_validate_layout_idempotent_after_failure(self, tmp_path):
        destination = _make_destination(
            tmp_path / "env", record_prefixes={"bogus": "x"}
        )
        with pytest.raises(ValueError):
            destination.validate_layout("purelib")
        # The failing scheme must not be cached as validated.
        assert "purelib" not in destination._validated_record_schemes


@pytest.mark.skipif(os.name != "nt", reason="drive-anchor semantics are Windows-only")
class TestCrossAnchorWindows:
    def _cross_anchor_schemes(self, tmp_path):
        # purelib + scripts share the C: root; data lives on a separate D:
        # volume. Paths are synthetic -- nothing is ever written to D:.
        return {
            "purelib": str(tmp_path / "C" / "env" / "lib" / "site-packages"),
            "platlib": str(tmp_path / "C" / "env" / "lib" / "site-packages"),
            "headers": str(tmp_path / "C" / "env" / "include" / "fancy"),
            "scripts": str(tmp_path / "C" / "env" / "bin"),
            "data": "D:\\share\\fancy",
        }

    def test_preflight_reports_unmappable_scheme_before_writes(
        self, tmp_path
    ):
        destination = SchemeDictionaryDestination(
            scheme_dict=self._cross_anchor_schemes(tmp_path),
            interpreter="/py",
            script_kind="posix",
        )
        with pytest.raises(NonRelocatableLayoutError) as exc_info:
            destination.preflight()
        message = str(exc_info.value)
        assert "'data'" in message
        assert "D:\\" in message

    def test_write_refuses_before_any_file_is_created(self, tmp_path):
        destination = SchemeDictionaryDestination(
            scheme_dict=self._cross_anchor_schemes(tmp_path),
            interpreter="/py",
            script_kind="posix",
        )
        with pytest.raises(NonRelocatableLayoutError):
            destination.write_file("data", "x.bin", io.BytesIO(b"x"), False)
        # The external volume path must never have been touched.
        assert not Path("D:\\share\\fancy").exists()

    def test_external_anchor_is_used_for_other_volume(self, tmp_path):
        schemes = self._cross_anchor_schemes(tmp_path)
        destination = SchemeDictionaryDestination(
            scheme_dict=schemes,
            interpreter="/py",
            script_kind="posix",
            record_prefixes={"data": "//filer/share/fancy"},
        )
        destination.preflight()  # must not raise
        assert (
            destination._prefix_for_scheme("purelib", "data")
            == "//filer/share/fancy/"
        )
        # Same-root scripts still get a relocatable relative prefix.
        scripts_prefix = destination._prefix_for_scheme(
            "purelib", "scripts"
        )
        assert not os.path.isabs(scripts_prefix)
        assert scripts_prefix.endswith("/")

    def test_legacy_absolute_mode_records_other_volume(self, tmp_path):
        destination = SchemeDictionaryDestination(
            scheme_dict=self._cross_anchor_schemes(tmp_path),
            interpreter="/py",
            script_kind="posix",
            absolute_record_paths=True,
        )
        destination.preflight()  # must not raise
        assert (
            destination._prefix_for_scheme("purelib", "data")
            == "D:/share/fancy/"
        )

    def test_unknown_scheme_prefix_is_rejected(self, tmp_path):
        destination = SchemeDictionaryDestination(
            scheme_dict=self._cross_anchor_schemes(tmp_path),
            interpreter="/py",
            script_kind="posix",
            record_prefixes={"bogus": "x"},
        )
        with pytest.raises(ValueError, match="unknown scheme"):
            destination.validate_layout("purelib")

    def test_no_scheme_dict_key_is_lost(self, tmp_path):
        schemes = self._cross_anchor_schemes(tmp_path)
        destination = SchemeDictionaryDestination(
            scheme_dict=schemes,
            interpreter="/py",
            script_kind="posix",
            record_prefixes={"data": "//filer/share/fancy"},
        )
        assert set(destination.scheme_dict) == set(schemes)
        assert set(SCHEME_NAMES).issubset(destination.scheme_dict)
