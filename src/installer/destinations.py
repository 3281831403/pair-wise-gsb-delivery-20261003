"""Handles all file writing and post-installation processing."""

from __future__ import annotations

import io
import os
import shutil
import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    BinaryIO,
    Union,
)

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


@dataclass(frozen=True)
class InstalledFile:
    """A single file that is part of a confirmed installation.

    The same logical file is described on both the filesystem (via
    ``scheme`` and the path within that scheme) and in the wheel
    :pep:`376` ``RECORD`` (via the :class:`~installer.records.RecordEntry`).

    :param scheme: scheme that the file was written into.
    :param path: path of the file, relative to ``scheme``'s base directory.
    :param existed: whether the destination already held a file before this
        installation committed it. ``True`` means the previous contents were
        replaced; ``False`` means the file was newly deployed.
    """

    scheme: Scheme
    path: str
    existed: bool


@dataclass
class InstallationResult:
    """The confirmed boundary of a successfully committed installation.

    This object only describes files that were swapped in by
    :meth:`StagedSchemeDestination.commit`. Files that already existed on disk
    but were not touched by the installation are deliberately absent, so
    readers, cleanup jobs and subsequent installs never mistake a
    pre-existing resource for one owned by this deployment.

    :param files: every file deployed by the installation, in commit order.
    :param records: the ``(scheme, RecordEntry)`` pairs written to ``RECORD``.
    """

    files: list[InstalledFile]
    records: list[tuple[Scheme, RecordEntry]]

    @property
    def newly_deployed(self) -> list[InstalledFile]:
        """Files that did not exist before this installation committed."""
        return [installed for installed in self.files if not installed.existed]

    @property
    def replaced(self) -> list[InstalledFile]:
        """Files whose previous contents were replaced by this installation."""
        return [installed for installed in self.files if installed.existed]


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
        with construct_record_file(record_list, prefix_for_scheme) as record_stream:
            self.write_to_fs(
                scheme, record_file_path, record_stream, is_executable=False
            )

        for scheme_, record in record_list:
            self._compile_bytecode(scheme_, record)


class StagedSchemeDestination(SchemeDictionaryDestination):
    """A destination that stages writes and swaps them in on explicit commit.

    Unlike :class:`SchemeDictionaryDestination`, which mutates the target
    tree immediately, this destination writes every file (including the
    freshly generated ``RECORD``) into a per-scheme staging directory. Nothing
    reaches the real target tree until :meth:`commit` is called.

    ``commit`` performs an explicit, all-or-nothing switch:

    - every staged file is moved onto its destination with
      :func:`os.replace` (an atomic, same-filesystem rename), with the
      ``RECORD`` file always switched last;
    - if any single replacement fails, every replacement already made is
      rolled back, restoring the previous bytes (or removing files that did
      not previously exist), and the original error is re-raised;
    - on success it returns an :class:`InstallationResult` describing exactly
      which files this deployment confirmed, including which ones already
      existed.

    Because each scheme may live on a different base directory (or even a
    different filesystem), staging directories are created next to their
    corresponding scheme roots and files are swapped individually; two whole
    directories are never renamed as a single operation.

    The class is also a context manager, which simply guarantees the staging
    directories are removed once they are no longer needed. An uncommitted
    destination leaving the ``with`` block leaves the target tree untouched.

    Target trees known to be empty can keep using
    :class:`SchemeDictionaryDestination` directly, which writes files in place
    without the staging indirection.
    """

    def __init__(
        self,
        scheme_dict: dict[str, str],
        interpreter: str,
        script_kind: "LauncherKind",
        hash_algorithm: str = "sha256",
        bytecode_optimization_levels: Collection[int] = (),
    ) -> None:
        super().__init__(
            scheme_dict=scheme_dict,
            interpreter=interpreter,
            script_kind=script_kind,
            hash_algorithm=hash_algorithm,
            bytecode_optimization_levels=bytecode_optimization_levels,
            # Staging writes never touch the real tree, so overwriting there
            # is irrelevant; the commit step controls replacement instead.
            overwrite_existing=True,
        )
        # Keep the token short: staging directories and backup files embed it
        # in otherwise long paths, which must stay under Windows' MAX_PATH.
        self._token = f".is-{uuid.uuid4().hex[:12]}"
        self._staging_roots: dict[Scheme, Path] = {}
        self._record_paths: set[tuple[Scheme, str]] = set()
        self._records: list[tuple[Scheme, RecordEntry]] = []
        self._committed = False

    def _staging_root_for(self, scheme: Scheme) -> Path:
        """Return (creating once) the staging directory for ``scheme``."""
        root = self._staging_roots.get(scheme)
        if root is None:
            # Place the staging tree next to the scheme's real root, so that
            # every os.replace below stays within one filesystem.
            root = Path(os.path.abspath(self.scheme_dict[scheme])) / self._token
            root.mkdir(parents=True, exist_ok=True)
            self._staging_roots[scheme] = root
        return root

    def _path_with_destdir(self, scheme: Scheme, path: str) -> Path:
        target = super()._path_with_destdir(scheme, path)
        root = self._staging_root_for(scheme)
        scheme_root = Path(os.path.abspath(self.scheme_dict[scheme]))
        return root / target.relative_to(scheme_root)

    def finalize_installation(
        self,
        scheme: Scheme,
        record_file_path: str,
        records: Iterable[tuple[Scheme, RecordEntry]],
    ) -> None:
        """Write ``RECORD`` into staging, remembering its logical location."""
        record_list = list(records)
        self._records = record_list
        self._record_paths.add((scheme, record_file_path))
        super().finalize_installation(scheme, record_file_path, record_list)

    def _staged_files(self) -> list[tuple[Scheme, str, Path]]:
        """Collect every staged file as ``(scheme, relative_path, path)``."""
        staged: list[tuple[Scheme, str, Path]] = []
        for scheme, root in self._staging_roots.items():
            for staged_path in sorted(root.rglob("*")):
                if not staged_path.is_file():
                    continue
                relative = staged_path.relative_to(root).as_posix()
                staged.append((scheme, relative, staged_path))
        return staged

    def _commit_order(
        self, staged: list[tuple[Scheme, str, Path]]
    ) -> list[tuple[Scheme, str, Path]]:
        # Regular files first, the RECORD marker last. A reader therefore only
        # ever observes the new RECORD once all the bytes it describes are in
        # place, and never a RECORD describing half-switched files.
        regular = [
            item for item in staged if (item[0], item[1]) not in self._record_paths
        ]
        records = [
            item for item in staged if (item[0], item[1]) in self._record_paths
        ]
        return regular + records

    def _real_target(self, scheme: Scheme, relative_path: str) -> Path:
        return Path(os.path.abspath(self.scheme_dict[scheme])) / relative_path

    def _swap_file(self, staged_path: Path, target_path: Path) -> None:
        """Replace ``target_path`` with ``staged_path``.

        Indirection exists so tests can simulate a failing replacement.
        """
        os.replace(staged_path, target_path)  # noqa: PTH105

    def commit(self) -> InstallationResult:
        """Atomically switch the staged files into the target tree.

        :raises Exception: re-raises the first replacement failure after
            rolling back every replacement already performed.
        :return: the confirmed boundary of this installation.
        """
        if self._committed:
            msg = "This installation has already been committed."
            raise RuntimeError(msg)

        ordered = self._commit_order(self._staged_files())
        deployed: list[InstalledFile] = []
        backups: list[tuple[Path, Path | None, bool, Scheme]] = []

        try:
            for scheme, relative_path, staged_path in ordered:
                target_path = self._real_target(scheme, relative_path)
                target_path.parent.mkdir(parents=True, exist_ok=True)

                existed = target_path.exists()
                backup_path: Path | None = None
                if existed:
                    backup_path = (
                        target_path.parent
                        / f"{target_path.name}{self._token}.bak"
                    )
                    # Move the current bytes aside first; the target slot is
                    # then empty for the atomic replacement.
                    os.replace(target_path, backup_path)  # noqa: PTH105

                try:
                    self._swap_file(staged_path, target_path)
                except BaseException:
                    # Nothing was deployed at this slot; put the original
                    # bytes back before unwinding the earlier replacements.
                    if backup_path is not None:
                        os.replace(backup_path, target_path)  # noqa: PTH105
                    raise

                backups.append((target_path, backup_path, existed, scheme))
                deployed.append(InstalledFile(scheme, relative_path, existed))
        except BaseException:
            self._rollback(backups)
            raise

        # Everything switched. Drop the backups and the now-empty staging
        # trees; the previous version is no longer reachable by design.
        for _target_path, backup_path, _existed, _scheme in reversed(backups):
            if backup_path is not None:
                backup_path.unlink()
        self._cleanup_staging()
        self._committed = True
        return InstallationResult(files=deployed, records=list(self._records))

    def _rollback(
        self,
        backups: list[tuple[Path, Path | None, bool, Scheme]],
    ) -> None:
        """Undo every performed replacement, in reverse order."""
        for target_path, backup_path, existed, scheme in reversed(backups):
            # Remove the freshly deployed file, then restore prior contents.
            target_path.unlink(missing_ok=True)
            if backup_path is not None and backup_path.exists():
                os.replace(backup_path, target_path)  # noqa: PTH105
            elif not existed:
                # Remove directories that this deployment had to create, so
                # the tree looks exactly as it did before commit began.
                parent = target_path.parent
                scheme_root = Path(os.path.abspath(self.scheme_dict[scheme]))
                while parent != scheme_root and not any(parent.iterdir()):
                    empty_parent = parent
                    parent = parent.parent
                    empty_parent.rmdir()
        self._cleanup_staging()

    def _cleanup_staging(self) -> None:
        for root in self._staging_roots.values():
            shutil.rmtree(root, ignore_errors=True)

    def __enter__(self) -> "StagedSchemeDestination":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        # On a clean exit without commit the target tree was never touched;
        # just make sure no staging data lingers.
        self._cleanup_staging()
