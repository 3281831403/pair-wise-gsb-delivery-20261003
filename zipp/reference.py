"""Saveable identities for ZIP archives, generations, and members.

The :class:`Reference` objects defined here are explicit, serializable
identities for the member-level manifest described by the ``zipp``
archive processor use case.  Unlike :class:`zipp.Path`, a reference does
not hold an active :class:`zipfile.ZipFile` root: it records three
independent identity layers so that a job can resume across reopened
handles without confusing a replaced archive with the previous version.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import pathlib
import zipfile


class ReferenceError(Exception):
    """Base class for invalid or unverifiable member references."""


class ReferenceMismatch(ReferenceError):
    """A saved reference does not match the supplied archive or member."""


class ArchiveVersionChanged(ReferenceMismatch):
    """The source archive now has a different generation."""


class MemberReferenceNotFound(ReferenceMismatch, KeyError):
    """The referenced member cannot be located in the supplied archive."""


def _optional_int(value, name):
    if value is None or isinstance(value, int):
        return value
    raise TypeError(f"{name} must be an integer or None")


def _fingerprint_value(value):
    """Reduce ZipInfo-derived values to JSON-safe, deterministic data."""
    if isinstance(value, bytes):
        return {
            "bytes_sha256": hashlib.sha256(value).hexdigest(),
            "length": len(value),
        }
    if isinstance(value, (tuple, list)):
        return [_fingerprint_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _fingerprint_value(item) for key, item in value.items()}
    return value


def archive_fingerprint(root):
    """
    Build a stable generation fingerprint from an archive's central directory.

    The fingerprint covers the archive comment and every central-directory
    record (name, offsets, CRC, sizes, timestamps, attributes and extra
    fields).  Reopening the same bytes reproduces the value; replacing the
    file with another archive changes it even when the member name is the same.
    """
    records = [
        _fingerprint_value(getattr(root, "comment", b"")),
        [
            [
                position,
                info.filename,
                info.header_offset,
                info.CRC,
                info.file_size,
                info.compress_size,
                info.compress_type,
                tuple(info.date_time),
                info.external_attr,
                info.internal_attr,
                info.flag_bits,
                info.create_system,
                _fingerprint_value(info.extra),
                _fingerprint_value(info.comment),
            ]
            for position, info in enumerate(root.infolist())
        ],
    ]
    payload = json.dumps(
        records, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def default_archive_id(root):
    """
    Return a stable source identity for an opened archive root.

    File-backed archives are identified by their resolved location so two
    handles on the same path share an identity.  Archives without a
    filesystem source (for example :class:`io.BytesIO`) get a per-root
    random identity cached on the root, so two independently started
    in-memory archives never share a reference unless the application
    supplies its own stable ``archive_id``.
    """
    filename = getattr(root, "filename", None)
    if filename is not None:
        if isinstance(filename, os.PathLike):
            filename = os.fspath(filename)
        if isinstance(filename, str) and filename:
            opened_from_path = getattr(root, "_filePassed", 0) == 0
            if opened_from_path or os.path.exists(filename):
                try:
                    location = pathlib.Path(filename).expanduser().resolve(strict=False)
                except OSError:
                    return f"name:{filename}"
                return "file:" + location.as_posix()

    source_id = getattr(root, "_zipp_reference_source_id", None)
    if not isinstance(source_id, str):
        source_id = "memory:" + os.urandom(16).hex()
        try:
            root._zipp_reference_source_id = source_id
        except AttributeError:
            pass
    return source_id


class Reference:
    """
    A saveable identity for one ZIP member in one archive generation.

    A reference separates three explicit identity layers:

    * ``archive_id`` identifies the source: a resolved file location or an
      application-supplied stable archive identity.
    * ``version`` identifies the archive generation.  The default is a
      fingerprint of the central directory; applications managing their
      own source can supply a stable version number.
    * ``name`` together with an explicit ``index`` or ``offset`` locator
      identifies the actual member, including one of several entries that
      share the same name.

    References are value objects: equal references identify the same
    source, generation, and locator.  They serialize with
    :meth:`to_json` / :meth:`from_json` (or :meth:`to_dict` /
    :meth:`from_dict`) and support pickling.  Verification and reading
    always take an already-open :class:`zipp.Path` or
    :class:`zipfile.ZipFile`; a filename is never opened implicitly.
    """

    schema = "zipp.Reference/1"
    _locators = frozenset({"auto", "name", "index", "offset"})

    def __init__(
        self,
        archive_id=None,
        name="",
        version=None,
        index=None,
        offset=None,
        crc=None,
        size=None,
        locator="auto",
    ):
        self.archive_id = archive_id
        self.name = name
        self.version = version
        self.index = _optional_int(index, "index")
        self.offset = _optional_int(offset, "offset")
        self.crc = _optional_int(crc, "crc")
        self.size = _optional_int(size, "size")
        if locator is None:
            locator = "auto"
        if locator not in self._locators:
            raise ValueError(f"Unsupported member locator: {locator!r}")
        self.locator = locator

    @classmethod
    def from_info(
        cls, root, info, *, archive_id=None, version=None, locator="auto"
    ):
        """Create a reference from an open archive and a concrete ZipInfo."""
        if archive_id is None:
            archive_id = default_archive_id(root)
        if version is None:
            version = archive_fingerprint(root)
        index = next(
            (
                position
                for position, candidate in enumerate(root.infolist())
                if candidate is info
            ),
            None,
        )
        if locator == "auto":
            if info.header_offset is not None:
                locator = "offset"
            elif index is not None:
                locator = "index"
            else:
                locator = "name"
        elif locator == "index" and index is None:
            raise ValueError("An index locator requires a member in root.infolist()")
        elif locator == "offset" and info.header_offset is None:
            raise ValueError("An offset locator requires ZipInfo.header_offset")
        return cls(
            archive_id,
            info.filename,
            version=version,
            index=index,
            offset=info.header_offset,
            crc=info.CRC,
            size=info.file_size,
            locator=locator,
        )

    @classmethod
    def from_path(
        cls,
        path,
        *,
        archive_id=None,
        version=None,
        locator="auto",
        info=None,
        index=None,
    ):
        """Create a reference from a :class:`zipp.Path` or archive root."""
        root = getattr(path, "root", path)
        if info is None and index is not None:
            info = root.infolist()[index]
        if info is None and getattr(path, "at", ""):
            try:
                info = root.getinfo(path.at)
            except KeyError:
                info = None
        if info is None:
            if locator not in {"auto", "name"}:
                raise ValueError(
                    "The selected locator requires a concrete ZipInfo"
                )
            return cls(
                archive_id=archive_id
                if archive_id is not None
                else default_archive_id(root),
                name=path.at,
                version=version
                if version is not None
                else archive_fingerprint(root),
                locator="name" if locator == "auto" else locator,
            )
        return cls.from_info(
            root,
            info,
            archive_id=archive_id,
            version=version,
            locator=locator,
        )

    @staticmethod
    def _archive(source):
        root = getattr(source, "root", None)
        if isinstance(root, zipfile.ZipFile):
            return root
        if isinstance(source, zipfile.ZipFile):
            return source
        raise TypeError(
            "Reference verification requires an open zipp.Path or "
            "zipfile.ZipFile; pass the opened archive instead of a filename"
        )

    def _identity_key(self):
        return (
            self.archive_id,
            self.version,
            self.name,
            self.index,
            self.offset,
        )

    def __eq__(self, other):
        if self.__class__ is not other.__class__:
            return NotImplemented
        return self._identity_key() == other._identity_key()

    def __hash__(self):
        return hash(self._identity_key())

    def __repr__(self):
        return (
            f"{self.__class__.__name__}("
            f"archive_id={self.archive_id!r}, name={self.name!r}, "
            f"version={self.version!r}, index={self.index!r}, "
            f"offset={self.offset!r}, locator={self.locator!r})"
        )

    def to_dict(self):
        """Return a JSON-serializable mapping for this reference."""
        return {
            "schema": self.schema,
            "archive_id": self.archive_id,
            "version": self.version,
            "name": self.name,
            "index": self.index,
            "offset": self.offset,
            "crc": self.crc,
            "size": self.size,
            "locator": self.locator,
        }

    @classmethod
    def from_dict(cls, data):
        """Restore a reference from :meth:`to_dict` or a manifest mapping."""
        if not isinstance(data, dict):
            raise TypeError("Reference data must be a dictionary")
        data = dict(data)
        archive = data.get("archive")
        if isinstance(archive, dict):
            data.setdefault(
                "archive_id",
                archive.get("archive_id", archive.get("id")),
            )
            data.setdefault(
                "version",
                archive.get("version", archive.get("generation")),
            )
        member = data.get("member")
        if isinstance(member, dict):
            for key in ("name", "index", "offset", "crc", "size", "locator"):
                data.setdefault(key, member.get(key))
        allowed = {
            "archive_id",
            "name",
            "version",
            "index",
            "offset",
            "crc",
            "size",
            "locator",
        }
        return cls(**{key: data[key] for key in allowed if key in data})

    def to_json(self, indent=2):
        """Serialize the reference as stable, pretty-printed JSON."""
        return (
            json.dumps(
                self.to_dict(), ensure_ascii=False, indent=indent, sort_keys=True
            )
            + "\n"
        )

    @classmethod
    def from_json(cls, text):
        """Restore a reference from JSON produced by :meth:`to_json`."""
        return cls.from_dict(json.loads(text))

    def _resolved_locator(self):
        if self.locator != "auto":
            return self.locator
        if self.offset is not None:
            return "offset"
        if self.index is not None:
            return "index"
        return "name"

    def _select_by_index(self, root):
        if self.index is None:
            raise MemberReferenceNotFound(
                f"Reference for {self.name!r} has no member index"
            )
        try:
            return root.infolist()[self.index]
        except IndexError as exc:
            raise MemberReferenceNotFound(
                f"Member index {self.index} is out of range"
            ) from exc

    def _select_by_offset(self, root):
        if self.offset is None:
            raise MemberReferenceNotFound(
                f"Reference for {self.name!r} has no header offset"
            )
        matches = [
            info for info in root.infolist() if info.header_offset == self.offset
        ]
        if not matches:
            raise MemberReferenceNotFound(
                f"No member at header offset {self.offset}"
            )
        return matches[0]

    def _select_by_name(self, root):
        try:
            return root.getinfo(self.name)
        except KeyError as exc:
            raise MemberReferenceNotFound(
                f"No member named {self.name!r}"
            ) from exc

    def _select_info(self, root):
        locator = self._resolved_locator()
        if locator == "index":
            return self._select_by_index(root)
        if locator == "offset":
            return self._select_by_offset(root)
        return self._select_by_name(root)

    def _locate(self, root):
        info = self._select_info(root)
        if info.filename != self.name:
            raise MemberReferenceNotFound(
                f"Locator selected {info.filename!r}, expected {self.name!r}"
            )
        if self.crc is not None and info.CRC != self.crc:
            raise ReferenceMismatch(
                "Member CRC does not match the saved reference"
            )
        if self.size is not None and info.file_size != self.size:
            raise ReferenceMismatch(
                "Member size does not match the saved reference"
            )
        return info

    def check(self, source, *, archive_id=None, version=None):
        """
        Verify archive identity and generation, then return the ZipInfo.

        ``source`` must be an open :class:`zipp.Path` or
        :class:`zipfile.ZipFile`.  ``archive_id`` and ``version`` override
        the values derived from the source, which is useful for references
        created with application-managed stable labels.
        """
        root = self._archive(source)
        current_archive_id = (
            default_archive_id(root) if archive_id is None else archive_id
        )
        current_version = (
            archive_fingerprint(root) if version is None else version
        )
        if self.archive_id is not None and self.archive_id != current_archive_id:
            raise ReferenceMismatch(
                f"Archive identity {self.archive_id!r} does not match "
                f"{current_archive_id!r}"
            )
        if self.version is not None and self.version != current_version:
            raise ArchiveVersionChanged(
                f"Archive version changed from {self.version!r} "
                f"to {current_version!r}"
            )
        return self._locate(root)

    def matches(self, source, *, archive_id=None, version=None):
        """Return whether this reference matches the supplied open archive."""
        try:
            self.check(source, archive_id=archive_id, version=version)
        except (ReferenceMismatch, KeyError, IndexError, ValueError):
            return False
        return True

    def open(self, source, mode="rb", *, pwd=None, encoding="utf-8", **kwargs):
        """Open the exact referenced member from an already-open archive."""
        root = self._archive(source)
        info = self.check(root)
        stream = root.open(info, "r", pwd=pwd, **kwargs)
        if "b" in mode:
            return stream
        return io.TextIOWrapper(stream, encoding=encoding)

    def read_bytes(self, source):
        """Read the exact referenced member as bytes."""
        with self.open(source, "rb") as stream:
            return stream.read()

    def read_text(self, source, encoding="utf-8"):
        """Read the exact referenced member as text."""
        with self.open(source, "r", encoding=encoding) as stream:
            return stream.read()


MemberReference = Reference
ZipMemberReference = Reference
