"""Handles all file writing and post-installation processing."""

import importlib.util
import io
import marshal
import os
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    BinaryIO,
    Union,
)

from installer.exceptions import BytecodeCompilationError, BytecodeCompilationFailure
from installer.records import Hash, RecordEntry
from installer.scripts import Script
from installer.utils import (
    _WINDOWS,
    Scheme,
    construct_record_file,
    copyfileobj_with_hashing,
    fix_shebang,
    make_file_executable,
)

if TYPE_CHECKING:
    from installer.scripts import LauncherKind, ScriptSection


class WheelDestination:
    """Handles writing the unpacked files, script generation and ``RECORD`` generation.

    Subclasses provide the concrete script generation logic, as well as the RECORD file
    (re)writing.
    """

    def write_script(
        self, name: str, module: str, attr: str, section: "ScriptSection"
    ) -> RecordEntry:
        """Write a script in the correct location to invoke given entry point.

        :param name: name of the script
        :param module: module path, to load the entry point from
        :param attr: final attribute access, for the entry point
        :param section: Denotes the "entry point section" where this was specified.
            Valid values are ``"gui"`` and ``"console"``.
        :type section: str

        Example usage/behaviour::

            >>> dest.write_script("pip", "pip._internal.cli", "main", "console")

        """
        raise NotImplementedError

    def write_file(
        self,
        scheme: Scheme,
        path: Union[str, "os.PathLike[str]"],
        stream: BinaryIO,
        is_executable: bool,
    ) -> RecordEntry:
        """Write a file to correct ``path`` within the ``scheme``.

        :param scheme: scheme to write the file in (like "purelib", "platlib" etc).
        :param path: path within that scheme
        :param stream: contents of the file
        :param is_executable: whether the file should be made executable

        The stream would be closed by the caller, after this call.

        Example usage/behaviour::

            >>> with open("__init__.py") as stream:
            ...     dest.write_file("purelib", "pkg/__init__.py", stream)

        """
        raise NotImplementedError

    def finalize_installation(
        self,
        scheme: Scheme,
        record_file_path: str,
        records: Iterable[tuple[Scheme, RecordEntry]],
    ) -> None:
        """Finalize installation, after all the files are written.

        Handles (re)writing of the ``RECORD`` file.

        :param scheme: scheme to write the ``RECORD`` file in
        :param record_file_path: path of the ``RECORD`` file with that scheme
        :param records: entries to write to the ``RECORD`` file

        Example usage/behaviour::

            >>> dest.finalize_installation("purelib")

        """
        raise NotImplementedError


@dataclass
class SchemeDictionaryDestination(WheelDestination):
    """Destination, based on a mapping of {scheme: file-system-path}."""

    scheme_dict: dict[str, str]
    """A mapping of {scheme: file-system-path}"""

    interpreter: str
    """The interpreter to use for generating scripts."""

    script_kind: "LauncherKind"
    """The "kind" of launcher script to use."""

    hash_algorithm: str = "sha256"
    """
    The hashing algorithm to use, which is a member of
    :any:`hashlib.algorithms_available` (ideally from
    :any:`hashlib.algorithms_guaranteed`).
    """

    bytecode_optimization_levels: Collection[int] = ()
    """
    Compile cached bytecode for installed .py files with these optimization
    levels. The bytecode is specific to the minor version of Python (e.g. 3.10)
    used to generate it.
    """

    destdir: str | None = None
    """
    A staging directory in which to write all files. This is expected to be the
    filesystem root at runtime, so embedded paths will be written as though
    this was the root.
    """

    overwrite_existing: bool = False
    """Silently overwrite existing files."""

    strict: bool = True
    """
    Require every requested bytecode cache to be produced before the RECORD
    file is written. If compilation fails, the installation is not finalized
    and :py:class:`installer.exceptions.BytecodeCompilationError` is raised.

    Set this to false to preserve the legacy best-effort behavior, where
    source files remain installed even if bytecode compilation fails.
    """

    bytecode_diagnostics: list[BytecodeCompilationFailure] = field(
        default_factory=list, init=False, repr=False, compare=False
    )
    """Diagnostics for bytecode caches that could not be produced this run."""

    bytecode_records: list[tuple[Scheme, RecordEntry]] = field(
        default_factory=list, init=False, repr=False, compare=False
    )
    """Bytecode caches successfully produced this run, as RECORD entries."""

    def _path_with_destdir(self, scheme: Scheme, path: str) -> Path:
        # See https://docs.python.org/3/library/zipfile.html#zipfile.Path:
        #  When handling untrusted archives,
        #  consider resolving filenames using os.path.abspath()
        #  and checking against the target directory with os.path.commonpath().
        #
        # Attention: Path.absolute() is not sufficient because it does not
        #  normalize, i.e. does not remove "..".
        #
        # We want to avoid Path.resolve() because it is significantly slower
        # than os.path.abspath()!
        target_dir = Path(os.path.abspath(self.scheme_dict[scheme]))  # noqa: PTH100
        file = Path(os.path.abspath(target_dir / path))  # noqa: PTH100

        if not file.is_relative_to(target_dir):
            raise ValueError(
                f"Attempting to write {path} outside of the target directory"
            )

        if self.destdir is not None:
            rel_path = file.relative_to(file.anchor)
            return Path(self.destdir) / rel_path
        return file

    def write_to_fs(
        self,
        scheme: Scheme,
        path: str,
        stream: BinaryIO,
        is_executable: bool,
    ) -> RecordEntry:
        """Write contents of ``stream`` to the correct location on the filesystem.

        :param scheme: scheme to write the file in (like "purelib", "platlib" etc).
        :param path: path within that scheme
        :param stream: contents of the file
        :param is_executable: whether the file should be made executable

        - Ensures that an existing file is not being overwritten.
        - Hashes the written content, to determine the entry in the ``RECORD`` file.
        """
        target_path = self._path_with_destdir(scheme, path)
        if not self.overwrite_existing and target_path.exists():
            message = f"File already exists: {target_path!s}"
            raise FileExistsError(message)

        parent_folder = target_path.parent
        if not parent_folder.exists():
            parent_folder.mkdir(parents=True)

        with target_path.open("wb") as f:
            hash_, size = copyfileobj_with_hashing(stream, f, self.hash_algorithm)

        if is_executable:
            make_file_executable(target_path)

        return RecordEntry(path, Hash(self.hash_algorithm, hash_), size)

    def write_file(
        self,
        scheme: Scheme,
        path: Union[str, "os.PathLike[str]"],
        stream: BinaryIO,
        is_executable: bool,
    ) -> RecordEntry:
        """Write a file to correct ``path`` within the ``scheme``.

        :param scheme: scheme to write the file in (like "purelib", "platlib" etc).
        :param path: path within that scheme
        :param stream: contents of the file
        :param is_executable: whether the file should be made executable

        - Changes the shebang for files in the "scripts" scheme.
        - Uses :py:meth:`SchemeDictionaryDestination.write_to_fs` for the
          filesystem interaction.
        """
        path_ = os.fspath(path)

        if scheme == "scripts":
            with fix_shebang(stream, self.interpreter) as stream_with_different_shebang:
                return self.write_to_fs(
                    scheme, path_, stream_with_different_shebang, is_executable
                )

        return self.write_to_fs(scheme, path_, stream, is_executable)

    def write_script(
        self, name: str, module: str, attr: str, section: "ScriptSection"
    ) -> RecordEntry:
        """Write a script to invoke an entrypoint.

        :param name: name of the script
        :param module: module path, to load the entry point from
        :param attr: final attribute access, for the entry point
        :param section: Denotes the "entry point section" where this was specified.
            Valid values are ``"gui"`` and ``"console"``.
        :type section: str

        - Generates a launcher using :any:`Script.generate`.
        - Writes to the "scripts" scheme.
        - Uses :py:meth:`SchemeDictionaryDestination.write_to_fs` for the
          filesystem interaction.
        """
        script = Script(name, module, attr, section)
        script_name, data = script.generate(self.interpreter, self.script_kind)

        with io.BytesIO(data) as stream:
            entry = self.write_to_fs(
                Scheme("scripts"), script_name, stream, is_executable=True
            )

            path = self._path_with_destdir(Scheme("scripts"), script_name)
            mode = path.stat().st_mode
            mode |= (mode & 0o444) >> 2
            path.chmod(mode)

            return entry

    def _bytecode_cache_path(
        self, scheme: Scheme, source_path: str, level: int
    ) -> tuple[Path, str]:
        """Return the on-disk cache path and its path within the scheme."""
        target_path = self._path_with_destdir(scheme, source_path)
        optimization = str(level) if level > 0 else ""
        target_cache_path = Path(
            importlib.util.cache_from_source(
                os.fspath(target_path), optimization=optimization
            )
        )

        scheme_path = Path(os.path.abspath(self.scheme_dict[scheme]))  # noqa: PTH100
        logical_cache_path = Path(
            importlib.util.cache_from_source(
                os.fspath(scheme_path / source_path), optimization=optimization
            )
        )
        try:
            record_path = logical_cache_path.relative_to(scheme_path).as_posix()
        except ValueError:  # pragma: no cover - defensive fallback
            record_path = logical_cache_path.as_posix()
        return target_cache_path, record_path

    @staticmethod
    def _validate_bytecode(cache_path: Path) -> str | None:
        """Validate a generated cache without relying on its modification time."""
        try:
            data = cache_path.read_bytes()
        except OSError as exc:
            return f"could not read the generated cache: {exc}"

        if len(data) < 16:
            return "the generated cache is truncated"
        if data[:4] != importlib.util.MAGIC_NUMBER:
            return "the generated cache has an unexpected bytecode magic number"
        try:
            marshal.loads(data[16:])
        except (EOFError, TypeError, ValueError) as exc:
            return f"the generated cache is invalid: {exc}"
        return None

    def _record_bytecode(
        self, scheme: Scheme, path: str, cache_path: Path
    ) -> RecordEntry:
        """Build a RECORD entry for a verified bytecode cache."""
        with cache_path.open("rb") as stream, io.BytesIO() as sink:
            hash_value, size = copyfileobj_with_hashing(
                stream, sink, self.hash_algorithm
            )
        return RecordEntry(path, Hash(self.hash_algorithm, hash_value), size)

    def _compile_bytecode(
        self, scheme: Scheme, record: RecordEntry, *, strict: bool
    ) -> list[tuple[Scheme, RecordEntry]]:
        """Compile bytecode for a single .py file."""
        if (
            not self.bytecode_optimization_levels
            or scheme not in ("purelib", "platlib")
            or not record.path.endswith(".py")
        ):
            return []

        import compileall

        target_path = self._path_with_destdir(scheme, record.path)
        dir_path_to_embed = (Path(self.scheme_dict[scheme]) / record.path).parent
        generated: list[tuple[Scheme, RecordEntry]] = []

        def report_failure(level: int, reason: str) -> None:
            self.bytecode_diagnostics.append(
                BytecodeCompilationFailure(record.path, level, reason)
            )

        for level in self.bytecode_optimization_levels:
            cache_path, cache_record_path = self._bytecode_cache_path(
                scheme, record.path, level
            )
            if strict:
                try:
                    cache_path.unlink(missing_ok=True)
                except OSError as exc:
                    report_failure(level, f"could not replace an existing cache: {exc}")
                    continue

            try:
                success = compileall.compile_file(
                    target_path,
                    optimize=level,
                    quiet=1,
                    ddir=dir_path_to_embed,
                    force=strict,
                )
            except Exception as exc:
                report_failure(level, f"compiler raised {type(exc).__name__}: {exc}")
                if not strict:
                    raise
                continue

            if not success:
                report_failure(level, "compileall reported a compilation failure")
                continue

            if not cache_path.is_file():
                # compileall reports success only after writing the cache.  Do
                # not treat this as an installed cache if a caller replaced the
                # compiler and did not actually produce one.
                continue

            validation_error = self._validate_bytecode(cache_path)
            if validation_error is not None:
                report_failure(level, validation_error)
                continue

            if strict:
                generated.append(
                    (
                        scheme,
                        self._record_bytecode(scheme, cache_record_path, cache_path),
                    )
                )

        return generated

    def finalize_installation(
        self,
        scheme: Scheme,
        record_file_path: str,
        records: Iterable[tuple[Scheme, RecordEntry]],
    ) -> None:
        """Finalize installation, by writing the ``RECORD`` file & compiling bytecode.

        :param scheme: scheme to write the ``RECORD`` file in
        :param record_file_path: path of the ``RECORD`` file with that scheme
        :param records: entries to write to the ``RECORD`` file
        """

        def prefix_for_scheme(file_scheme: str) -> str | None:
            if file_scheme == scheme:
                return None
            if _WINDOWS:  # pragma: no cover
                path = os.path.abspath(self.scheme_dict[file_scheme])  # noqa: PTH100
            else:  # pragma: no cover
                path = os.path.relpath(
                    self.scheme_dict[file_scheme],
                    start=self.scheme_dict[scheme],
                )
            return path + "/"

        record_list = list(records)
        self.bytecode_diagnostics.clear()
        self.bytecode_records.clear()

        if self.strict:
            for scheme_, record in record_list:
                self.bytecode_records.extend(
                    self._compile_bytecode(scheme_, record, strict=True)
                )
            if self.bytecode_diagnostics:
                raise BytecodeCompilationError(self.bytecode_diagnostics)
            record_list.extend(self.bytecode_records)

        with construct_record_file(record_list, prefix_for_scheme) as record_stream:
            self.write_to_fs(
                scheme, record_file_path, record_stream, is_executable=False
            )

        if not self.strict:
            for scheme_, record in record_list:
                self._compile_bytecode(scheme_, record, strict=False)
