import importlib.util
import io
from pathlib import Path
from unittest import mock

import pytest

from installer.destinations import SchemeDictionaryDestination, WheelDestination
from installer.exceptions import (
    BytecodeCompilationError,
    BytecodeCompilationFailure,
)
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

    def test_strict_bytecode_failure_does_not_write_record(self, destination):
        destination.bytecode_optimization_levels = (0, 1)
        record = destination.write_file(
            "purelib", "mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        records = [
            ("purelib", record),
            ("purelib", RecordEntry("RECORD", None, None)),
        ]
        seen_levels = []

        def compile_file(path, *, optimize, **kwargs):
            if str(path).endswith(".py"):
                seen_levels.append(optimize)
                return optimize != 1
            return True

        with mock.patch("compileall.compile_file", compile_file):
            with pytest.raises(BytecodeCompilationError) as ctx:
                destination.finalize_installation("purelib", "RECORD", records)

        assert seen_levels == [0, 1]
        assert not (Path(destination.scheme_dict["purelib"]) / "RECORD").exists()
        assert ctx.value.diagnostics == (
            BytecodeCompilationFailure(
                "mod.py", 1, "compileall reported a compilation failure"
            ),
        )

    def test_strict_bytecode_success_writes_complete_record(self, destination):
        destination.bytecode_optimization_levels = (0, 1)
        record = destination.write_file(
            "purelib", "mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        records = [
            ("purelib", record),
            ("purelib", RecordEntry("RECORD", None, None)),
        ]

        destination.finalize_installation("purelib", "RECORD", records)

        record_data = (
            Path(destination.scheme_dict["purelib"]) / "RECORD"
        ).read_bytes()
        cache_names = {
            Path(
                importlib.util.cache_from_source("mod.py", optimization=optimization)
            ).name.encode()
            for optimization in ("", "1")
        }
        assert all(name in record_data for name in cache_names)

    def test_strict_bytecode_retry_replaces_partial_attempt(self, destination):
        destination.bytecode_optimization_levels = (0, 1)
        record = destination.write_file(
            "purelib", "mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        records = [
            ("purelib", record),
            ("purelib", RecordEntry("RECORD", None, None)),
        ]
        old_cache = (
            Path(destination.scheme_dict["purelib"])
            / importlib.util.cache_from_source("mod.py", optimization="2")
        )
        old_cache.parent.mkdir()
        old_cache.write_bytes(b"cache from an earlier installation")

        def compile_file(path, *, optimize, **kwargs):
            return optimize != 1

        with mock.patch("compileall.compile_file", compile_file):
            with pytest.raises(BytecodeCompilationError):
                destination.finalize_installation("purelib", "RECORD", records)

        assert not (Path(destination.scheme_dict["purelib"]) / "RECORD").exists()
        assert destination.bytecode_diagnostics == [
            BytecodeCompilationFailure(
                "mod.py", 1, "compileall reported a compilation failure"
            )
        ]

        destination.finalize_installation("purelib", "RECORD", records)

        record_data = (
            Path(destination.scheme_dict["purelib"]) / "RECORD"
        ).read_bytes()
        cache_names = {
            Path(
                importlib.util.cache_from_source("mod.py", optimization=optimization)
            ).name.encode()
            for optimization in ("", "1")
        }
        assert all(name in record_data for name in cache_names)
        assert b"opt-2" not in record_data

    def test_non_strict_bytecode_failure_keeps_record(self, destination):
        destination.bytecode_optimization_levels = (1,)
        destination.strict = False
        record = destination.write_file(
            "purelib", "mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        records = [
            ("purelib", record),
            ("purelib", RecordEntry("RECORD", None, None)),
        ]

        with mock.patch("compileall.compile_file", return_value=False):
            destination.finalize_installation("purelib", "RECORD", records)

        assert (Path(destination.scheme_dict["purelib"]) / "RECORD").is_file()
        assert destination.bytecode_diagnostics == [
            BytecodeCompilationFailure(
                "mod.py", 1, "compileall reported a compilation failure"
            )
        ]

    def test_strict_bytecode_compiler_exception_does_not_write_record(
        self, destination
    ):
        destination.bytecode_optimization_levels = (1,)
        record = destination.write_file(
            "purelib", "mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        records = [
            ("purelib", record),
            ("purelib", RecordEntry("RECORD", None, None)),
        ]

        def compile_file(path, **kwargs):
            raise RuntimeError("compiler crashed")

        with mock.patch("compileall.compile_file", compile_file):
            with pytest.raises(BytecodeCompilationError) as ctx:
                destination.finalize_installation("purelib", "RECORD", records)

        assert not (Path(destination.scheme_dict["purelib"]) / "RECORD").exists()
        assert ctx.value.diagnostics[0].optimization_level == 1
        assert ctx.value.diagnostics[0].source_path == "mod.py"
        assert "compiler crashed" in ctx.value.diagnostics[0].reason

    def test_non_strict_bytecode_compiler_exception_keeps_record(self, destination):
        destination.bytecode_optimization_levels = (1,)
        destination.strict = False
        record = destination.write_file(
            "purelib", "mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        records = [
            ("purelib", record),
            ("purelib", RecordEntry("RECORD", None, None)),
        ]

        def compile_file(path, **kwargs):
            raise RuntimeError("compiler crashed")

        with mock.patch("compileall.compile_file", compile_file):
            with pytest.raises(RuntimeError, match="compiler crashed"):
                destination.finalize_installation("purelib", "RECORD", records)

        assert (Path(destination.scheme_dict["purelib"]) / "RECORD").is_file()
        assert "compiler crashed" in destination.bytecode_diagnostics[0].reason

    def test_strict_bytecode_replacement_error_does_not_write_record(
        self, destination
    ):
        destination.bytecode_optimization_levels = (0,)
        record = destination.write_file(
            "purelib", "mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        records = [
            ("purelib", record),
            ("purelib", RecordEntry("RECORD", None, None)),
        ]

        with mock.patch.object(Path, "unlink", side_effect=OSError("cache is busy")):
            with pytest.raises(BytecodeCompilationError) as ctx:
                destination.finalize_installation("purelib", "RECORD", records)

        assert not (Path(destination.scheme_dict["purelib"]) / "RECORD").exists()
        assert "cache is busy" in ctx.value.diagnostics[0].reason

    def test_strict_bytecode_invalid_cache_does_not_write_record(self, destination):
        destination.bytecode_optimization_levels = (0,)
        record = destination.write_file(
            "purelib", "mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        records = [
            ("purelib", record),
            ("purelib", RecordEntry("RECORD", None, None)),
        ]
        cache_path = (
            Path(destination.scheme_dict["purelib"])
            / importlib.util.cache_from_source("mod.py")
        )

        def compile_file(path, **kwargs):
            cache_path.parent.mkdir(exist_ok=True)
            cache_path.write_bytes(b"not a real cache")
            return True

        with mock.patch("compileall.compile_file", compile_file):
            with mock.patch.object(
                SchemeDictionaryDestination,
                "_validate_bytecode",
                return_value="the generated cache is invalid",
            ):
                with pytest.raises(BytecodeCompilationError) as ctx:
                    destination.finalize_installation("purelib", "RECORD", records)

        assert not (Path(destination.scheme_dict["purelib"]) / "RECORD").exists()
        assert ctx.value.diagnostics[0].reason == "the generated cache is invalid"

    @pytest.mark.parametrize(
        ("data", "reason"),
        [
            (None, "could not read"),
            (b"", "truncated"),
            (b"\0" * 16, "unexpected bytecode magic number"),
            (
                importlib.util.MAGIC_NUMBER + b"\0" * 12 + b"garbage",
                "invalid",
            ),
        ],
    )
    def test_validate_bytecode_rejects_invalid_content(
        self, tmp_path, data, reason
    ):
        cache_path = tmp_path / "mod.cpython.pyc"
        if data is not None:
            cache_path.write_bytes(data)

        result = SchemeDictionaryDestination._validate_bytecode(cache_path)

        assert result is not None
        assert reason in result

    def test_validate_bytecode_accepts_generated_content(self, destination):
        destination.bytecode_optimization_levels = (0,)
        destination.write_file(
            "purelib", "mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        cache_path = (
            Path(destination.scheme_dict["purelib"])
            / importlib.util.cache_from_source("mod.py")
        )
        destination.finalize_installation(
            "purelib",
            "RECORD",
            [
                ("purelib", RecordEntry("mod.py", None, None)),
                ("purelib", RecordEntry("RECORD", None, None)),
            ],
        )

        assert SchemeDictionaryDestination._validate_bytecode(cache_path) is None

    def test_bytecode_uses_write_path_and_embedded_path(self, tmp_path):
        scheme_dict = {}
        for scheme in SCHEME_NAMES:
            full_path = tmp_path / "logical" / scheme
            full_path.mkdir(parents=True)
            scheme_dict[scheme] = str(full_path)
        destination = SchemeDictionaryDestination(
            scheme_dict,
            "/my/python",
            "posix",
            bytecode_optimization_levels=(1,),
            destdir=str(tmp_path / "staging"),
        )
        record = destination.write_file(
            "purelib", "pkg/mod.py", io.BytesIO(b"value = 1\n"), is_executable=False
        )
        captured = {}

        def compile_file(path, *, ddir, **kwargs):
            captured["write_path"] = Path(path)
            captured["embed_path"] = Path(ddir)
            return True

        with mock.patch("compileall.compile_file", compile_file):
            destination.finalize_installation(
                "purelib",
                "RECORD",
                [
                    ("purelib", record),
                    ("purelib", RecordEntry("RECORD", None, None)),
                ],
            )

        assert captured["write_path"].is_relative_to(tmp_path / "staging")
        assert captured["embed_path"] == tmp_path / "logical" / "purelib" / "pkg"
