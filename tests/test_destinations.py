import io
from pathlib import Path

import pytest

from installer._core import FilePlan, ScriptPlan
from installer.destinations import SchemeDictionaryDestination, WheelDestination
from installer.exceptions import WheelInternalCollision
from installer.records import RecordEntry
from installer.scripts import Script
from installer.utils import SCHEME_NAMES


class TestWheelDestination:
    def test_takes_no_arguments(self):
        WheelDestination()

    def test_raises_not_implemented_error(self):
        destination = WheelDestination()

        with pytest.raises(NotImplementedError):
            destination.write_script(name=None, module=None, attr=None, section=None)

        with pytest.raises(NotImplementedError):
            destination.write_file(
                scheme=None, path=None, stream=None, is_executable=False
            )

        with pytest.raises(NotImplementedError):
            destination.finalize_installation(
                scheme=None,
                record_file_path=None,
                records=None,
            )


class TestSchemeDictionaryDestination:
    @pytest.fixture()
    def destination(self, tmp_path):
        scheme_dict = {}
        for scheme in SCHEME_NAMES:
            full_path = tmp_path / scheme
            if not full_path.exists():
                full_path.mkdir()
            scheme_dict[scheme] = str(full_path)
        return SchemeDictionaryDestination(scheme_dict, "/my/python", "posix")

    @pytest.fixture()
    def destination_overwrite_existing(self, tmp_path):
        scheme_dict = {}
        for scheme in SCHEME_NAMES:
            full_path = tmp_path / scheme
            if not full_path.exists():
                full_path.mkdir()
            scheme_dict[scheme] = str(full_path)
        return SchemeDictionaryDestination(
            scheme_dict, "/my/python", "posix", overwrite_existing=True
        )

    @pytest.mark.parametrize(
        ("scheme", "path", "data", "expected"),
        [
            pytest.param(
                "data", "my_data.bin", b"my data", b"my data", id="normal file"
            ),
            pytest.param(
                "data",
                "data_folder/my_data.bin",
                b"my data",
                b"my data",
                id="normal file in subfolder",
            ),
            pytest.param(
                "scripts",
                "my_script.py",
                b"#!python\nmy script",
                b"#!/my/python\nmy script",
                id="script file",
            ),
            pytest.param(
                "scripts",
                "script_folder/my_script.py",
                b"#!python\nmy script",
                b"#!/my/python\nmy script",
                id="script file in subfolder",
            ),
        ],
    )
    def test_write_file(self, destination, scheme, path, data, expected):
        record = destination.write_file(scheme, path, io.BytesIO(data), False)
        file_data = (Path(destination.scheme_dict[scheme]) / path).read_bytes()
        assert file_data == expected
        assert record.path == path

    def test_write_record_duplicate(self, destination):
        destination.write_file("data", "my_data.bin", io.BytesIO(b"my data"), False)
        with pytest.raises(FileExistsError):
            destination.write_file("data", "my_data.bin", io.BytesIO(b"my data"), False)

    def test_write_record_duplicate_with_overwrite_existing(
        self, destination_overwrite_existing
    ):
        destination_overwrite_existing.write_file(
            "data", "my_data.bin", io.BytesIO(b"my data"), False
        )
        destination_overwrite_existing.write_file(
            "data", "my_data.bin", io.BytesIO(b"my data"), False
        )

    def test_write_script(self, destination):
        script_args = ("my_entrypoint", "my_module", "my_function", "console")
        record = destination.write_script(*script_args)
        file_path = Path(destination.scheme_dict["scripts"]) / "my_entrypoint"

        assert file_path.is_file()

        file_data = file_path.read_bytes()
        _, expected_data = Script(*script_args).generate("/my/python", "posix")

        assert file_data == expected_data
        assert record.path == "my_entrypoint"

    def test_finalize_write_record(self, destination):
        records = [
            (
                "data",
                destination.write_file(
                    "data",
                    "my_data1.bin",
                    io.BytesIO(b"my data 1"),
                    is_executable=False,
                ),
            ),
            (
                "data",
                destination.write_file(
                    "data",
                    "my_data2.bin",
                    io.BytesIO(b"my data 2"),
                    is_executable=False,
                ),
            ),
            (
                "data",
                destination.write_file(
                    "data",
                    "my_data3,my_data4.bin",
                    io.BytesIO(b"my data 3"),
                    is_executable=False,
                ),
            ),
            (
                "scripts",
                destination.write_file(
                    "scripts",
                    "my_script",
                    io.BytesIO(b"my script"),
                    is_executable=True,
                ),
            ),
            (
                "scripts",
                destination.write_file(
                    "scripts",
                    "my_script2",
                    io.BytesIO(b"#!python\nmy script"),
                    is_executable=False,
                ),
            ),
            (
                "scripts",
                destination.write_script(
                    "my_entrypoint", "my_module", "my_function", "console"
                ),
            ),
            ("purelib", RecordEntry("RECORD", None, None)),
        ]

        destination.finalize_installation("purelib", "RECORD", records)
        file_path = Path(destination.scheme_dict["purelib"]) / "RECORD"

        data = file_path.read_bytes()
        expected_data = (
            b"RECORD,,\n"
            b"data/my_data1.bin,sha256=NV0A-M4OPuqTsHjeD6Wth_-UqrpAAAdyplcustFZ8s4,9\n"
            b"data/my_data2.bin,sha256=lP7V8oWLqgyXCbdASNiPdsUogzPUZhht_7F8T5bC3eQ,9\n"
            b'data/my_data3,my_data4.bin",sha256=18krruu1gr01x-WM_9ChSASoHv0mfRAV6-B2bd9sxpo,9\n'
            b"scripts/my_entrypoint,sha256=J1B4YfhSpV2wNetnE4L_T_Z3ssyHKC-dZAaZlg_dDsw,164\n"
            b"scripts/my_script,sha256=M60fWvUSMJkPtw2apUvjWWwOcnRPcVy_zO4-4lpH08o,9\n"
            b"scripts/my_script2,sha256=k9_997kTbTYQm7EXFLclVZL1m2N98rU90QX46XeMvjY,22\n"
        )
        assert all(
            real.endswith(expected)
            for real, expected in zip(
                data.split(b"\n"), expected_data.split(b"\n"), strict=True
            )
        )

    def test_blocking_path_traversal(self, destination):
        with pytest.raises(ValueError):
            destination._path_with_destdir("purelib", "subdir/../../outside.txt")


class TestPreflightCollisions:
    @pytest.fixture()
    def shared_scheme_dict(self, tmp_path):
        # purelib and platlib deliberately point at the same directory.
        shared = tmp_path / "shared"
        shared.mkdir()
        return {
            "purelib": str(shared),
            "platlib": str(shared),
            "headers": str(tmp_path / "headers"),
            "scripts": str(tmp_path / "scripts"),
            "data": str(tmp_path / "data"),
        }

    def _destination(self, scheme_dict, **kwargs):
        kwargs.setdefault("interpreter", "/my/python")
        kwargs.setdefault("script_kind", "posix")
        return SchemeDictionaryDestination(scheme_dict, **kwargs)

    def test_reports_two_origins_and_shared_target(self, shared_scheme_dict):
        destination = self._destination(shared_scheme_dict)
        files = (
            FilePlan("a.py", "purelib", "a.py", False),
            FilePlan(
                "fancy-1.0.0.data/platlib/a.py",
                "platlib",
                "a.py",
                False,
            ),
        )

        with pytest.raises(WheelInternalCollision) as ctx:
            destination.preflight(
                root_scheme="purelib",
                record_file_path="fancy-1.0.0.dist-info/RECORD",
                scripts=(),
                files=files,
                additional_metadata={},
            )

        collision = ctx.value.collisions[0]
        assert collision[0] == "a.py"
        assert collision[1] == "fancy-1.0.0.data/platlib/a.py"
        assert collision[2].endswith("a.py")

        # Nothing is created during preflight.
        assert list(Path(shared_scheme_dict["purelib"]).rglob("*")) == []

    def test_preflight_creates_no_files_or_directories(self, shared_scheme_dict):
        destination = self._destination(shared_scheme_dict)
        files = (
            FilePlan("pkg/mod.py", "purelib", "pkg/mod.py", False),
            FilePlan(
                "fancy-1.0.0.data/platlib/pkg/mod.py",
                "platlib",
                "pkg/mod.py",
                False,
            ),
        )

        with pytest.raises(WheelInternalCollision):
            destination.preflight(
                root_scheme="purelib",
                record_file_path="fancy-1.0.0.dist-info/RECORD",
                scripts=(),
                files=files,
                additional_metadata={},
            )

        for root in shared_scheme_dict.values():
            assert list(Path(root).rglob("*")) == []

    def test_distinct_targets_pass_preflight(self, tmp_path):
        scheme_dict = {scheme: str(tmp_path / scheme) for scheme in SCHEME_NAMES}
        for path in scheme_dict.values():
            Path(path).mkdir()
        destination = self._destination(scheme_dict)
        files = (
            FilePlan("a.py", "purelib", "a.py", False),
            FilePlan(
                "fancy-1.0.0.data/platlib/a.py",
                "platlib",
                "a.py",
                False,
            ),
        )

        # Same relative name, different scheme roots -> no collision.
        destination.preflight(
            root_scheme="purelib",
            record_file_path="fancy-1.0.0.dist-info/RECORD",
            scripts=(),
            files=files,
            additional_metadata={},
        )

    def test_collision_independent_of_overwrite_existing(self, shared_scheme_dict):
        destination = self._destination(
            shared_scheme_dict, overwrite_existing=True
        )
        files = (
            FilePlan("a.py", "purelib", "a.py", False),
            FilePlan(
                "fancy-1.0.0.data/platlib/a.py",
                "platlib",
                "a.py",
                False,
            ),
        )

        with pytest.raises(WheelInternalCollision):
            destination.preflight(
                root_scheme="purelib",
                record_file_path="fancy-1.0.0.dist-info/RECORD",
                scripts=(),
                files=files,
                additional_metadata={},
            )

    def test_identical_contents_still_collide(self, shared_scheme_dict):
        destination = self._destination(shared_scheme_dict)
        files = (
            FilePlan("a.py", "purelib", "a.py", False),
            FilePlan(
                "fancy-1.0.0.data/platlib/a.py",
                "platlib",
                "a.py",
                False,
            ),
        )

        # Preflight never inspects bytes, so identical content does not dedupe.
        with pytest.raises(WheelInternalCollision) as ctx:
            destination.preflight(
                root_scheme="purelib",
                record_file_path="fancy-1.0.0.dist-info/RECORD",
                scripts=(),
                files=files,
                additional_metadata={},
            )
        assert len(ctx.value.collisions) == 1

    def test_case_insensitive_target_folds_case(self, tmp_path):
        scheme_dict = {scheme: str(tmp_path / scheme) for scheme in SCHEME_NAMES}
        for path in scheme_dict.values():
            Path(path).mkdir()
        destination = self._destination(scheme_dict, case_sensitive=False)
        files = (
            FilePlan("pkg/a.py", "purelib", "pkg/a.py", False),
            FilePlan("pkg/A.py", "purelib", "pkg/A.py", False),
        )

        with pytest.raises(WheelInternalCollision) as ctx:
            destination.preflight(
                root_scheme="purelib",
                record_file_path="fancy-1.0.0.dist-info/RECORD",
                scripts=(),
                files=files,
                additional_metadata={},
            )
        origins = {ctx.value.collisions[0][0], ctx.value.collisions[0][1]}
        assert origins == {"pkg/a.py", "pkg/A.py"}

    def test_case_sensitive_target_keeps_distinct_names(self, tmp_path):
        scheme_dict = {scheme: str(tmp_path / scheme) for scheme in SCHEME_NAMES}
        for path in scheme_dict.values():
            Path(path).mkdir()
        destination = self._destination(scheme_dict, case_sensitive=True)
        files = (
            FilePlan("pkg/a.py", "purelib", "pkg/a.py", False),
            FilePlan("pkg/A.py", "purelib", "pkg/A.py", False),
        )

        # No exception: the target's explicit convention distinguishes them.
        destination.preflight(
            root_scheme="purelib",
            record_file_path="fancy-1.0.0.dist-info/RECORD",
            scripts=(),
            files=files,
            additional_metadata={},
        )

    def test_generated_script_shares_index_with_files(self, tmp_path):
        scheme_dict = {scheme: str(tmp_path / scheme) for scheme in SCHEME_NAMES}
        for path in scheme_dict.values():
            Path(path).mkdir()
        destination = self._destination(scheme_dict)
        files = (
            FilePlan(
                "fancy-1.0.0.data/scripts/mytool",
                "scripts",
                "mytool",
                True,
            ),
        )
        scripts = (
            ScriptPlan(
                source_path="entry_points.txt:console:mytool",
                name="mytool",
                module="fancy",
                attr="main",
                section="console",
            ),
        )

        with pytest.raises(WheelInternalCollision) as ctx:
            destination.preflight(
                root_scheme="purelib",
                record_file_path="fancy-1.0.0.dist-info/RECORD",
                scripts=scripts,
                files=files,
                additional_metadata={},
            )
        collision = ctx.value.collisions[0]
        assert collision[0] == "fancy-1.0.0.data/scripts/mytool"
        assert collision[1] == "entry_points.txt:console:mytool"

    def test_default_case_sensitivity_matches_platform(self, tmp_path):
        scheme_dict = {scheme: str(tmp_path / scheme) for scheme in SCHEME_NAMES}
        for path in scheme_dict.values():
            Path(path).mkdir()
        destination = self._destination(scheme_dict)
        import os

        assert destination._is_case_sensitive() == (os.name != "nt")

    def test_collects_every_collision_in_one_report(self, tmp_path):
        shared = tmp_path / "shared"
        shared.mkdir()
        scheme_dict = {
            "purelib": str(shared),
            "platlib": str(shared),
            "headers": str(tmp_path / "headers"),
            "scripts": str(tmp_path / "scripts"),
            "data": str(tmp_path / "data"),
        }
        destination = self._destination(scheme_dict)
        files = (
            FilePlan("a.py", "purelib", "a.py", False),
            FilePlan("d.data/platlib/a.py", "platlib", "a.py", False),
            FilePlan("b.py", "purelib", "b.py", False),
            FilePlan("d.data/platlib/b.py", "platlib", "b.py", False),
        )

        with pytest.raises(WheelInternalCollision) as ctx:
            destination.preflight(
                root_scheme="purelib",
                record_file_path="d-1.0.dist-info/RECORD",
                scripts=(),
                files=files,
                additional_metadata={},
            )
        assert len(ctx.value.collisions) == 2

    def test_additional_metadata_participates_in_index(self, tmp_path):
        scheme_dict = {scheme: str(tmp_path / scheme) for scheme in SCHEME_NAMES}
        for path in scheme_dict.values():
            Path(path).mkdir()
        destination = self._destination(scheme_dict)
        files = (
            FilePlan(
                "d-1.0.dist-info/INSTALLER",
                "purelib",
                "d-1.0.dist-info/INSTALLER",
                False,
            ),
        )

        with pytest.raises(WheelInternalCollision):
            destination.preflight(
                root_scheme="purelib",
                record_file_path="d-1.0.dist-info/RECORD",
                scripts=(),
                files=files,
                additional_metadata={"INSTALLER": b"tool"},
            )

    def test_destdir_staging_paths_are_indexed(self, tmp_path):
        staging = tmp_path / "staging"
        staging.mkdir()
        lib = tmp_path / "root" / "lib"
        lib.mkdir(parents=True)
        scheme_dict = {
            "purelib": str(lib),
            "platlib": str(lib),  # same physical lib, staged under destdir
            "headers": str(tmp_path / "headers"),
            "scripts": str(tmp_path / "scripts"),
            "data": str(tmp_path / "data"),
        }
        destination = self._destination(scheme_dict, destdir=str(staging))
        files = (
            FilePlan("a.py", "purelib", "a.py", False),
            FilePlan("d.data/platlib/a.py", "platlib", "a.py", False),
        )

        with pytest.raises(WheelInternalCollision) as ctx:
            destination.preflight(
                root_scheme="purelib",
                record_file_path="d-1.0.dist-info/RECORD",
                scripts=(),
                files=files,
                additional_metadata={},
            )
        assert staging.name in ctx.value.collisions[0][2] or str(
            staging
        ) in ctx.value.collisions[0][2]
