"""Handles all file writing and post-installation processing."""

import io
import os
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    BinaryIO,
    Union,
)

from installer.exceptions import NonRelocatableLayoutError
from installer.records import Hash, RecordEntry
from installer.scripts import Script
from installer.utils import (
    SCHEME_NAMES,
    _WINDOWS,
    Scheme,
    construct_record_file,
    copyfileobj_with_hashing,
    fix_shebang,
    make_file_executable,
)

if TYPE_CHECKING:
    from installer.scripts import LauncherKind, ScriptSection


def _normalise_record_prefix(prefix: str) -> str:
    """Normalise a RECORD path prefix to forward slashes, ending in ``/``."""
    prefix = prefix.replace("\\", "/")
    if not prefix.endswith("/"):
        prefix += "/"
    return prefix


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

    record_prefixes: dict[str, str] = field(default_factory=dict)
    """
    Explicit external anchors for schemes that do not share a filesystem root
    with the scheme the ``RECORD`` file is written to.

    This maps a scheme name to the path prefix that should be used for that
    scheme's entries in the ``RECORD`` file. It is required when a scheme lives
    under a different anchor (on Windows, a different drive) than the record
    scheme, since a relative path cannot cross filesystem anchors.

    Prefixes are interpreted as the location at runtime on the target machine,
    so they never include :attr:`destdir`.
    """

    absolute_record_paths: bool = False
    """
    Write absolute, non-relocatable paths in the ``RECORD`` file, matching the
    historical Windows behaviour.

    When disabled (the default), entries for schemes sharing a filesystem
    anchor with the record scheme are written as relative paths, so the
    installation can be relocated as a single tree. Schemes under a different
    anchor must be declared in :attr:`record_prefixes`.
    """

    _validated_record_schemes: set[str] = field(default_factory=set, init=False)
    """Record schemes whose layout preflight has already been performed."""

    def __post_init__(self) -> None:
        # Normalise the externally provided anchors once, up front.
        self.record_prefixes = {
            scheme: _normalise_record_prefix(prefix)
            for scheme, prefix in self.record_prefixes.items()
        }

    def _scheme_path(self, scheme: Scheme) -> Path:
        """The runtime (post-relocation) absolute path of a scheme."""
        return Path(os.path.abspath(self.scheme_dict[scheme]))  # noqa: PTH100

    def _record_scheme_path(self, record_scheme: Scheme) -> Path:
        return self._scheme_path(record_scheme)

    def _validate_scheme_anchor(
        self, record_scheme: Scheme, file_scheme: Scheme
    ) -> None:
        """Check that one scheme can be expressed relative to the record one."""
        record_anchor = self._record_scheme_path(record_scheme).anchor
        scheme_anchor = self._scheme_path(file_scheme).anchor
        if scheme_anchor == record_anchor:
            return
        if _WINDOWS:  # pragma: no cover
            if self.absolute_record_paths or file_scheme in self.record_prefixes:
                return
            raise NonRelocatableLayoutError(
                f"The {file_scheme!r} scheme is installed under "
                f"{scheme_anchor!r}, which is a different filesystem anchor "
                f"than the {record_scheme!r} scheme ({record_anchor!r}). "
                "A relative RECORD path cannot cross filesystem anchors. "
                f"Provide an explicit target for {file_scheme!r} via "
                "`record_prefixes`, or opt into the historical absolute "
                "behaviour with `absolute_record_paths=True`."
            )
        # On non-Windows platforms every absolute path shares one anchor, so
        # a genuinely different anchor cannot occur; treat it as non-relocatable.
        raise NonRelocatableLayoutError(  # pragma: no cover
            f"The {file_scheme!r} scheme is under a different filesystem "
            "anchor than the RECORD scheme and has no explicit external anchor."
        )

    def validate_layout(self, record_scheme: Scheme) -> None:
        """Verify the configured layout can be represented in a ``RECORD``.

        Entries belonging to the same filesystem anchor as ``record_scheme`` are
        expressed as relocatable relative paths. Entries under any other
        anchor require an explicit external anchor in
        :attr:`record_prefixes`, unless :attr:`absolute_record_paths` is set
        to preserve the historical absolute-path behaviour.

        :param record_scheme: the scheme the ``RECORD`` file is written in.
        :raises NonRelocatableLayoutError: if a scheme cannot be relocated and
            no external anchor was provided.
        """
        if record_scheme in self._validated_record_schemes:
            return

        for scheme in self.record_prefixes:
            if scheme not in SCHEME_NAMES or scheme not in self.scheme_dict:
                raise ValueError(
                    f"record_prefixes references unknown scheme {scheme!r}"
                )

        # Only the wheel install schemes can appear in a RECORD; extra keys
        # that sysconfig-style dictionaries may carry are irrelevant here.
        for scheme in SCHEME_NAMES:
            if scheme in self.scheme_dict:
                self._validate_scheme_anchor(record_scheme, Scheme(scheme))

        self._validated_record_schemes.add(record_scheme)

    def preflight(self) -> None:
        """Run the layout preflight before any file is written.

        The record scheme is only known once installation finalises, so both
        possible record schemes are checked. This is invoked automatically on
        the first write, and may be called explicitly to fail even earlier.
        """
        self.validate_layout(Scheme("purelib"))
        self.validate_layout(Scheme("platlib"))

    def _prefix_for_scheme(
        self, record_scheme: Scheme, file_scheme: Scheme
    ) -> str | None:
        """Compute the RECORD path prefix for entries of ``file_scheme``."""
        if file_scheme == record_scheme:
            return None

        record_path = self._record_scheme_path(record_scheme)
        file_path = self._scheme_path(file_scheme)

        if _WINDOWS and file_path.anchor != record_path.anchor:  # pragma: no cover
            if self.absolute_record_paths:
                return _normalise_record_prefix(str(file_path))
            # validate_layout() guarantees the anchor is declared explicitly.
            return self.record_prefixes[file_scheme]

        if self.absolute_record_paths:
            # Historical Windows behaviour: always record absolute paths.
            return _normalise_record_prefix(str(file_path))

        relative = os.path.relpath(file_path, start=record_path)
        return _normalise_record_prefix(relative)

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
        target_dir = self._scheme_path(scheme)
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
        # Refuse before touching the filesystem when the layout cannot be
        # expressed as relocatable record paths.
        self.preflight()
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

    def _compile_bytecode(self, scheme: Scheme, record: RecordEntry) -> None:
        """Compile bytecode for a single .py file."""
        if not self.bytecode_optimization_levels or scheme not in (
            "purelib",
            "platlib",
        ):
            return

        import compileall

        target_path = self._path_with_destdir(scheme, record.path)
        dir_path_to_embed = (Path(self.scheme_dict[scheme]) / record.path).parent

        for level in self.bytecode_optimization_levels:
            compileall.compile_file(
                target_path, optimize=level, quiet=1, ddir=dir_path_to_embed
            )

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
        # Full preflight before the RECORD itself is written.
        self.validate_layout(scheme)

        def prefix_for_scheme(file_scheme: str) -> str | None:
            return self._prefix_for_scheme(scheme, Scheme(file_scheme))

        record_list = list(records)
        with construct_record_file(record_list, prefix_for_scheme) as record_stream:
            self.write_to_fs(
                scheme, record_file_path, record_stream, is_executable=False
            )

        for scheme_, record in record_list:
            self._compile_bytecode(scheme_, record)
