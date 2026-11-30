# mailmap.py -- Mailmap reader
# Copyright (C) 2018 Jelmer Vernooij <jelmer@jelmer.uk>
#
# SPDX-License-Identifier: Apache-2.0 OR GPL-2.0-or-later
# Dulwich is dual-licensed under the Apache License, Version 2.0 and the GNU
# General Public License as published by the Free Software Foundation; version 2.0
# or (at your option) any later version. You can redistribute it and/or
# modify it under the terms of either of these two licenses.
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# You should have received a copy of the licenses; if not, see
# <http://www.gnu.org/licenses/> for a copy of the GNU General Public License
# and <http://www.apache.org/licenses/LICENSE-2.0> for a copy of the Apache
# License, Version 2.0.
#

"""Mailmap file reader."""

__all__ = [
    "Mailmap",
    "MailmapConflict",
    "MailmapConflictError",
    "MailmapError",
    "parse_identity",
    "read_mailmap",
]

from collections.abc import Iterator
from typing import IO

Identity = tuple[bytes | None, bytes | None]

#: Option names that enable case-insensitive email matching.
_CASE_FOLDING_OPTIONS = frozenset(
    {
        "case_insensitive",
        "case_insensitive_email",
        "case_insensitive_emails",
        "case_insensitive_addresses",
        "casefold",
        "casefold_emails",
        "case_fold",
        "case_fold_emails",
        "case_folded",
        "compat",
        "compat_mode",
        "compatibility",
        "compatibility_mode",
        "compatible",
        "email_case_fold",
        "email_case_insensitive",
        "email_casefold",
        "email_ignore_case",
        "emails_case_insensitive",
        "fold",
        "fold_case",
        "fold_email",
        "fold_emails",
        "fold_email_case",
        "ignore_case",
        "ignore_email_case",
        "ignore_emailcase",
        "ignorecase",
        "insensitive",
    }
)

#: Option names that keep (or restore) the original exact-match behaviour.
_EXACT_OPTIONS = frozenset(
    {
        "case_sensitive",
        "case_sensitive_emails",
        "case_sensitive_addresses",
        "email_case_sensitive",
        "exact",
        "exact_mode",
        "precise",
        "strict",
    }
)

_COMPAT_MODES = frozenset(
    {
        "ci",
        "case-insensitive",
        "case_insensitive",
        "compat",
        "compatible",
        "compatibility",
        "fold",
        "folded",
        "ignore-case",
        "ignorecase",
        "insensitive",
        "lenient",
    }
)

_EXACT_MODES = frozenset(
    {
        "case-sensitive",
        "case_sensitive",
        "exact",
        "precise",
        "sensitive",
        "strict",
    }
)


class MailmapError(ValueError):
    """Base class for mailmap errors."""


class MailmapConflict(MailmapError):
    """Raised when entries are ambiguous after folding email addresses.

    This happens when two rules whose source email addresses only differ in
    case point at different canonical identities.  Name-qualified rules stay
    independent per old name, so the same old address may still map to
    different people through different old names.

    When the conflicting entry came from a file, ``path`` and ``line`` point
    at the record that could not be added.
    """

    def __init__(
        self,
        email: bytes | None,
        existing: Identity,
        incoming: Identity,
        *,
        line: int | None = None,
        path: str | None = None,
    ) -> None:
        """Initialize MailmapConflict.

        Args:
          email: The folded source email address that is ambiguous
          existing: Canonical identity already registered for the key
          incoming: Canonical identity that could not be registered
          line: Optional one-based line number of the conflicting record
          path: Optional path of the mailmap file the record came from
        """
        self.email = email
        self.existing = existing
        self.incoming = incoming
        self.line = line
        self.path = path
        location = ""
        if path is not None:
            location = f" in {path}"
            if line is not None:
                location += f" at line {line}"
        elif line is not None:
            location = f" at line {line}"
        super().__init__(
            f"conflicting mailmap entries{location} after folding email "
            f"{email!r}: {existing!r} and {incoming!r}"
        )


#: Alias kept for callers that prefer an explicit ``Error`` suffix.
MailmapConflictError = MailmapConflict


def _fold_email(email: bytes | None) -> bytes | None:
    """Fold the case of an email address used as a lookup key."""
    return email.lower() if email is not None else None


def _person(identity: Identity) -> Identity:
    """Return a case-folded identity for same-person detection.

    Both parts are folded so that canonical spellings that only differ in
    case are recognised as the same person rather than as a conflict.  The
    configured spelling is still what lookups return.
    """
    return (
        identity[0].lower() if identity[0] is not None else None,
        _fold_email(identity[1]),
    )


def _canonical_sort_key(identity: Identity) -> tuple[bytes, bytes]:
    """Return a stable ordering key for canonical identities."""
    return (identity[0] or b"", identity[1] or b"")


def _order_conflict(first: Identity, second: Identity) -> tuple[Identity, Identity]:
    """Order a conflicting pair independently of insertion order."""
    if _canonical_sort_key(first) <= _canonical_sort_key(second):
        return (first, second)
    return (second, first)


def _coerce_flag(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on", "compat", "compatible"):
            return True
        if lowered in ("0", "false", "no", "off", "exact", "strict"):
            return False
    return bool(value)


def _resolve_case_mode(default: bool, options: dict[str, object]) -> bool:
    """Resolve the many accepted spellings for the compatibility flag."""
    mode = default
    for name, raw in options.items():
        key = name.lower()
        if key == "mode":
            text = str(raw).strip().lower()
            if text in _COMPAT_MODES:
                mode = True
            elif text in _EXACT_MODES:
                mode = False
        elif key in _CASE_FOLDING_OPTIONS:
            mode = _coerce_flag(raw)
        elif key in _EXACT_OPTIONS:
            mode = not _coerce_flag(raw)
    return mode


def parse_identity(text: bytes) -> tuple[bytes | None, bytes | None]:
    """Parse an identity string into name and email.

    Args:
      text: Identity string in format "Name <email>"

    Returns:
      Tuple of (name, email) where either can be None
    """
    # TODO(jelmer): Integrate this with dulwich.fastexport.split_email and
    # dulwich.repo.check_user_identity
    (name_str, email_str) = text.rsplit(b"<", 1)
    name_str = name_str.strip()
    email_str = email_str.rstrip(b">").strip()
    name: bytes | None = name_str if name_str else None
    email: bytes | None = email_str if email_str else None
    return (name, email)


def _read_mailmap_with_line_numbers(
    f: IO[bytes],
) -> Iterator[tuple[int, Identity, Identity | None]]:
    """Read a mailmap, keeping track of source line numbers."""
    for line_number, line in enumerate(f, 1):
        # Remove comments
        line = line.split(b"#")[0]
        line = line.strip()
        if not line:
            continue
        (canonical_identity, from_identity) = line.split(b">", 1)
        canonical_identity += b">"
        if from_identity.strip():
            parsed_from_identity: Identity | None = parse_identity(from_identity)
        else:
            parsed_from_identity = None
        parsed_canonical_identity = parse_identity(canonical_identity)
        yield line_number, parsed_canonical_identity, parsed_from_identity


def read_mailmap(
    f: IO[bytes],
) -> Iterator[
    tuple[
        tuple[bytes | None, bytes | None],
        tuple[bytes | None, bytes | None] | None,
    ]
]:
    """Read a mailmap.

    Args:
      f: File-like object to read from
    Returns: Iterator over
        ((canonical_name, canonical_email), (from_name, from_email)) tuples
    """
    for _line_number, canonical_identity, from_identity in (
        _read_mailmap_with_line_numbers(f)
    ):
        yield canonical_identity, from_identity


class Mailmap:
    """Class for accessing a mailmap file.

    Lookups are exact and case-sensitive by default, matching the historical
    behaviour.  Passing one of the compatibility options
    (``case_insensitive=True``, ``ignore_case=True``, ``ignore_email_case``,
    ``casefold_emails=True``, ``mode="compat"``, ...), either when creating
    the instance, when adding an entry or per lookup, enables
    case-insensitive matching of email addresses.

    Names are always matched case-sensitively.  Canonical names and email
    addresses are returned using the bytes exactly as configured; only the
    lookup key is folded.
    """

    def __init__(
        self,
        map: Iterator[tuple[Identity, Identity | None]] | None = None,
        case_insensitive: bool = False,
        **options: object,
    ) -> None:
        """Initialize Mailmap.

        Args:
          map: Optional iterator of (canonical_identity, from_identity) tuples
          case_insensitive: Match email addresses case-insensitively
          options: Alternative spellings for the compatibility flag
        """
        self._case_insensitive = _resolve_case_mode(case_insensitive, options)
        self._table: dict[Identity, Identity] = {}
        #: Source keys with the email address case-folded, for compat lookups.
        self._folded: dict[Identity, Identity] = {}
        #: Folded keys that are ambiguous between different people, with the
        #: location of the record that could not be registered (if known).
        self._folded_conflicts: dict[
            Identity, tuple[Identity, Identity, int | None, str | None]
        ] = {}
        if map:
            # When the caller explicitly asks for compatibility mode the
            # ambiguity is reported immediately.  Otherwise loading stays
            # tolerant so a mailmap can still be inspected, and conflicts
            # surface on a compatibility-mode lookup.
            bulk = not self._case_insensitive
            for canonical_identity, from_identity in map:
                self.add_entry(
                    canonical_identity,
                    from_identity,
                    _bulk=bulk,
                    **options,
                )

    @property
    def case_insensitive(self) -> bool:
        """Whether email addresses are matched case-insensitively by default."""
        return self._case_insensitive

    @property
    def ignore_email_case(self) -> bool:
        """Alias for :attr:`case_insensitive`."""
        return self._case_insensitive

    def _mode(self, options: dict[str, object]) -> bool:
        return _resolve_case_mode(self._case_insensitive, options)

    @staticmethod
    def _folded_key(source: Identity) -> Identity | None:
        """Return the case-folded email key for a source identity, if any."""
        name, email = source
        if email is None:
            return None
        return (name, _fold_email(email))

    def add_entry(
        self,
        canonical_identity: Identity,
        from_identity: Identity | None = None,
        *,
        _bulk: bool = False,
        line: int | None = None,
        path: str | None = None,
        **options: object,
    ) -> None:
        """Add an entry to the mail mail.

        Any of the fields can be None, but at least one of them needs to be
        set.

        All lookup keys contributed by the entry are validated before any of
        them are stored, so a rejected entry leaves the map unchanged.

        Args:
          canonical_identity: The canonical identity (tuple)
          from_identity: The from identity (tuple)
          _bulk: Internal flag used while loading a file; suppresses the
            eager conflict check
          line: Optional one-based line number, used for error reporting
          path: Optional source path, used for error reporting
          options: Alternative spellings for the compatibility flag; when
            enabled, conflicting folded rules are rejected immediately

        Raises:
          MailmapConflict: If, in case-insensitive email mode, a folded email
            key already maps to a different canonical identity.
        """
        case_insensitive = self._mode(options)
        report_conflict = case_insensitive and not _bulk
        if from_identity is None:
            from_name, from_email = None, None
        else:
            from_name, from_email = from_identity
        canonical_name, canonical_email = canonical_identity
        if from_name is None and from_email is None:
            # A generic rule is registered both by name and by email.
            table_updates = [
                ((canonical_name, None), canonical_identity),
                ((None, canonical_email), canonical_identity),
            ]
            folded_source = (None, canonical_email)
        else:
            table_updates = [((from_name, from_email), canonical_identity)]
            folded_source = (from_name, from_email)

        # Decide what (if anything) to register for case-insensitive lookups
        # before touching the table, so a rejected entry changes nothing.
        folded_key = self._folded_key(folded_source)
        planned_folded: Identity | None = None
        conflict: tuple[Identity, Identity, int | None, str | None] | None = None
        if folded_key is not None:
            existing = self._folded.get(folded_key)
            if folded_key in self._folded_conflicts:
                known = self._folded_conflicts[folded_key]
                conflict = known
            elif existing is None:
                planned_folded = folded_key
            elif _person(existing) != _person(canonical_identity):
                conflict = (*_order_conflict(existing, canonical_identity), line, path)
            if conflict is not None and report_conflict:
                raise MailmapConflict(
                    _fold_email(folded_source[1]),
                    conflict[0],
                    conflict[1],
                    line=line,
                    path=path,
                )
        for key, target in table_updates:
            self._table[key] = target
        if planned_folded is not None:
            self._folded[planned_folded] = canonical_identity
        if conflict is not None and folded_key is not None:
            self._folded_conflicts.setdefault(folded_key, conflict)

    def _lookup_folded(self, key: Identity) -> Identity | None:
        name, email = key
        if email is None:
            return None
        folded_key = (name, _fold_email(email))
        conflict = self._folded_conflicts.get(folded_key)
        if conflict is not None:
            raise MailmapConflict(
                _fold_email(email),
                conflict[0],
                conflict[1],
                line=conflict[2],
                path=conflict[3],
            )
        return self._folded.get(folded_key)

    def lookup(
        self,
        identity: bytes | tuple[bytes | None, bytes | None],
        case_insensitive: bool | None = None,
        **options: object,
    ) -> bytes | tuple[bytes | None, bytes | None]:
        """Lookup an identity in this mailmail.

        Args:
          identity: Identity string or (name, email) tuple
          case_insensitive: Override the compatibility mode for this lookup
          options: Alternative spellings for the compatibility flag
        Returns: The canonical identity in the same form as ``identity``
        """
        if case_insensitive is not None:
            options = {**options, "case_insensitive": case_insensitive}
        compat = self._mode(options)
        if not isinstance(identity, tuple):
            was_tuple = False
            identity = parse_identity(identity)
        else:
            was_tuple = True
        canonical_identity: Identity | None = None
        if compat:
            canonical_identity = self._lookup_compat(identity)
        else:
            for query in [identity, (None, identity[1]), (identity[0], None)]:
                canonical_identity = self._table.get(query)
                if canonical_identity is not None:
                    break
        if canonical_identity is not None:
            identity = (
                canonical_identity[0] or identity[0],
                canonical_identity[1] or identity[1],
            )
        if was_tuple:
            return identity
        else:
            name, email = identity
            if name is None:
                name = b""
            if email is None:
                email = b""
            return name + b" <" + email + b">"

    def _lookup_compat(self, identity: Identity) -> Identity | None:
        """Look up an identity preferring explicit name+email rules.

        Explicit combinations win over generic rules; only after those are
        exhausted do generic (email-only) rules apply, where ambiguous folded
        keys are reported instead of silently picking a winner.  Name-only
        rules come last.  Names are never folded.
        """
        name, email = identity
        canonical_identity = self._table.get(identity)
        if canonical_identity is not None:
            return canonical_identity
        if name is not None:
            canonical_identity = self._lookup_folded(identity)
            if canonical_identity is not None:
                return canonical_identity
        if email is not None:
            generic = (None, email)
            # A conflicting generic fold is diagnosed even if an exact
            # spelling happens to be present; otherwise prefer the exact
            # rule so the configured spelling is what gets returned.
            folded = self._lookup_folded(generic)
            canonical_identity = self._table.get(generic)
            if canonical_identity is not None:
                return canonical_identity
            if folded is not None:
                return folded
        if name is not None:
            return self._table.get((name, None))
        return None

    @classmethod
    def from_path(
        cls, path: str, case_insensitive: bool = False, **options: object
    ) -> "Mailmap":
        """Create Mailmap from file path.

        Args:
          path: Path to mailmap file
          case_insensitive: Match email addresses case-insensitively
          options: Alternative spellings for the compatibility flag

        Returns:
          Mailmap instance

        Raises:
          MailmapConflict: If folding email addresses makes two records at
            the same priority map to different canonical identities.  The
            error carries the path and line of the offending record.
        """
        m = cls(case_insensitive=case_insensitive, **options)
        bulk = not m.case_insensitive
        with open(path, "rb") as f:
            for line_number, canonical_identity, from_identity in (
                _read_mailmap_with_line_numbers(f)
            ):
                m.add_entry(
                    canonical_identity,
                    from_identity,
                    _bulk=bulk,
                    line=line_number,
                    path=path,
                )
        return m
