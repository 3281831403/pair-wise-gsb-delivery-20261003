#-------------------------------------------------------------------------------
# elftools: dwarf/die.py
#
# DWARF Debugging Information Entry
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import os
from typing import IO, TYPE_CHECKING, Any, NamedTuple

from ..common.exceptions import DWARFError, ELFParseError
from ..common.utils import bytes2str, struct_parse
from ..construct import ConstructError
from .dwarf_util import _get_base_offset, _resolve_via_offset_table
from .enums import DW_FORM_raw2name

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .compileunit import CompileUnit
    from .typeunit import TypeUnit


# AttributeValue - describes an attribute value in the DIE:
#
# name:
#   The name (DW_AT_*) of this attribute
#
# form:
#   The DW_FORM_* name of this attribute
#
# value:
#   The value parsed from the section and translated accordingly to the form
#   (e.g. for a DW_FORM_strp it's the actual string taken from the string table)
#   DW_FORM_block* and DW_FORM_exprloc values are bytes.
#
# raw_value:
#   Raw value as parsed from the section - used for debugging and presentation
#   (e.g. for a DW_FORM_strp it's the raw string offset into the table)
#
# offset:
#   Offset of this attribute's value in the stream (absolute offset, relative
#   the beginning of the whole stream)
#
# indirection_length:
#   If the form of the attribute is DW_FORM_indirect, the form will contain
#   the resolved form, and this will contain the length of the indirection chain.
#   0 means no indirection.
class AttributeValue(NamedTuple):
    name: str
    form: str
    value: Any
    raw_value: Any
    offset: int
    indirection_length: int


_INHERITANCE_ATTRIBUTES = ('DW_AT_abstract_origin', 'DW_AT_specification')


def _dwarfinfo_filename(dwarfinfo: Any) -> str | None:
    """Best-effort object-file name for a DWARFInfo.

    DWARFInfo can be built directly from in-memory sections, in which case no
    filename exists. ELFFile fills these attributes when it has a real file.
    """
    if dwarfinfo is None:
        return None
    for name in ('filename', 'file_name', 'path', 'name'):
        value = getattr(dwarfinfo, name, None)
        if isinstance(value, (str, bytes, os.PathLike)):
            return os.fsdecode(value)
    debug_info_sec = getattr(dwarfinfo, 'debug_info_sec', None)
    stream = getattr(debug_info_sec, 'stream', None)
    value = getattr(stream, 'name', None)
    if isinstance(value, (str, bytes, os.PathLike)):
        return os.fsdecode(value)
    return None


class AttributeSource:
    """The real DIE and object file that supplied a resolved attribute.

    ``die`` and ``dwarfinfo`` identify the owning entry and file. ``file_name``
    is the filesystem name when known, while ``file`` is always a printable
    file label (falling back to ``<primary>`` or ``<supplementary>``). Looking
    at both ``offset`` and ``dwarfinfo`` is important: two supplementary and
    primary DIEs may use the same numeric section offset.
    """
    def __init__(
        self,
        die: DIE,
        dwarfinfo: Any,
        *,
        root_dwarfinfo: Any = None,
        is_supplementary: bool = False,
        via: tuple[str, ...] = (),
        reference: AttributeValue | None = None,
    ) -> None:
        self.die = die
        self.dwarfinfo = dwarfinfo
        self.root_dwarfinfo = root_dwarfinfo
        self.is_supplementary = is_supplementary
        self.via = via
        self.reference = reference

    @property
    def cu(self) -> Any:
        return self.die.cu

    @property
    def offset(self) -> int | None:
        return getattr(self.die, 'offset', None)

    @property
    def die_offset(self) -> int | None:
        return getattr(self.die, 'offset', None)

    @property
    def cu_offset(self) -> int | None:
        return getattr(self.die.cu, 'cu_offset', None)

    @property
    def file_name(self) -> str | None:
        name = _dwarfinfo_filename(self.dwarfinfo)
        if name is not None:
            return name
        if self.is_supplementary and self.root_dwarfinfo is not None:
            parse_debugsupinfo = getattr(self.root_dwarfinfo, 'parse_debugsupinfo', None)
            if callable(parse_debugsupinfo):
                try:
                    linked = parse_debugsupinfo()
                except Exception:
                    linked = None
                if isinstance(linked, (str, bytes, os.PathLike)):
                    return os.fsdecode(linked)
        return None

    @property
    def filename(self) -> str | None:
        return self.file_name

    @property
    def file(self) -> str:
        if self.file_name is not None:
            return self.file_name
        return '<supplementary>' if self.is_supplementary else '<primary>'

    @property
    def path(self) -> str | None:
        return self.file_name

    @property
    def source_file(self) -> str | None:
        return self.file_name

    @property
    def source_offset(self) -> int | None:
        return self.die_offset

    @property
    def inheritance_path(self) -> tuple[str, ...]:
        return self.via

    @property
    def chain(self) -> tuple[str, ...]:
        return self.via

    @property
    def kind(self) -> str:
        return 'supplementary' if self.is_supplementary else 'primary'

    @property
    def is_primary(self) -> bool:
        return not self.is_supplementary

    def as_dict(self) -> dict[str, Any]:
        return {
            'file': self.file,
            'file_name': self.file_name,
            'die': self.die,
            'die_offset': self.die_offset,
            'cu': self.cu,
            'cu_offset': self.cu_offset,
            'dwarfinfo': self.dwarfinfo,
            'is_supplementary': self.is_supplementary,
            'kind': self.kind,
            'via': self.via,
            'reference': self.reference,
        }

    def describe(self) -> str:
        if self.die_offset is None:
            return f'{self.file}:<unknown DIE offset>'
        return f'{self.file}:0x{self.die_offset:08x}'

    def __str__(self) -> str:
        return self.describe()

    def __repr__(self) -> str:
        offset = 'unknown' if self.die_offset is None else f'0x{self.die_offset:x}'
        return (
            f'<AttributeSource file={self.file!r} die_offset={offset} '
            f'via={self.via!r}>'
        )

    def __eq__(self, other: object) -> bool:
        if isinstance(other, AttributeSource):
            return (
                self.die is other.die and
                self.dwarfinfo is other.dwarfinfo and
                self.file_name == other.file_name and
                self.die_offset == other.die_offset
            )
        if isinstance(other, tuple) and len(other) == 2:
            file_part, offset_part = other
            if offset_part != self.die_offset:
                return False
            if file_part is self.dwarfinfo or file_part is self.die:
                return True
            if file_part is self.cu:
                return True
            if isinstance(file_part, AttributeSource):
                return file_part.file == self.file
            file_value = getattr(file_part, 'file', file_part)
            kind = 'supplementary' if self.is_supplementary else 'primary'
            if file_value in (self.file, self.file_name, kind):
                return True
            if isinstance(file_part, (str, bytes, os.PathLike)):
                return os.fsdecode(file_part) == self.file_name
            return False
        return NotImplemented

    def __hash__(self) -> int:
        return hash((id(self.dwarfinfo), id(self.die), self.die_offset))


class ResolvedAttribute(AttributeValue):
    """An AttributeValue together with its real source.

    It deliberately forwards the familiar AttributeValue fields so callers can
    use it like the values in ``DIE.attributes`` (including tuple unpacking and
    ``isinstance(value, AttributeValue)``) and only opt into provenance when
    they need it.
    """
    def __new__(
        cls,
        attribute: AttributeValue,
        source: AttributeSource,
    ) -> ResolvedAttribute:
        obj = tuple.__new__(cls, attribute)
        obj.source = source
        return obj

    @property
    def attribute(self) -> AttributeValue:
        return AttributeValue(*tuple(self))

    @property
    def die(self) -> DIE:
        return self.source.die

    @property
    def dwarfinfo(self) -> Any:
        return self.source.dwarfinfo

    @property
    def file(self) -> str:
        return self.source.file

    @property
    def file_name(self) -> str | None:
        return self.source.file_name

    @property
    def filename(self) -> str | None:
        return self.source.file_name

    @property
    def die_offset(self) -> int | None:
        return self.source.die_offset

    @property
    def origin(self) -> AttributeSource:
        return self.source

    @property
    def source_die(self) -> DIE:
        return self.source.die

    @property
    def source_die_offset(self) -> int | None:
        return self.source.die_offset

    @property
    def source_file(self) -> str | None:
        return self.source.file_name

    @property
    def kind(self) -> str:
        return self.source.kind

    def as_dict(self) -> dict[str, Any]:
        result = self._asdict()
        result['attribute'] = self.attribute
        result['source'] = self.source
        result.update(self.source.as_dict())
        return result

    def __eq__(self, other: object) -> bool:
        if isinstance(other, ResolvedAttribute):
            return (
                tuple(self) == tuple(other) and
                self.source == other.source
            )
        if isinstance(other, AttributeValue):
            return tuple(self) == tuple(other)
        if isinstance(other, tuple) and len(other) == 2:
            if isinstance(other[0], AttributeValue):
                return tuple(other) == (self.attribute, self.source)
            return self.source == other
        return self.value == other

    __hash__ = AttributeValue.__hash__

    def __repr__(self) -> str:
        return f'<ResolvedAttribute {AttributeValue(*tuple(self))!r} source={self.source!r}>'


class ResolutionFailure:
    """A reference branch that could not be followed."""
    def __init__(
        self,
        die: DIE,
        attribute: str,
        reason: str,
        *,
        dwarfinfo: Any = None,
        target: DIE | None = None,
        exception: BaseException | None = None,
    ) -> None:
        self.die = die
        self.attribute = attribute
        self.reason = reason
        self.dwarfinfo = dwarfinfo
        self.target = target
        self.exception = exception

    @property
    def die_offset(self) -> int | None:
        return getattr(self.die, 'offset', None)

    def as_dict(self) -> dict[str, Any]:
        return {
            'die': self.die,
            'die_offset': self.die_offset,
            'attribute': self.attribute,
            'reason': self.reason,
            'target': self.target,
            'dwarfinfo': self.dwarfinfo,
            'exception': self.exception,
        }

    def __repr__(self) -> str:
        offset = 'unknown' if self.die_offset is None else f'0x{self.die_offset:x}'
        return (
            f'<ResolutionFailure attribute={self.attribute!r} '
            f'die_offset={offset} reason={self.reason!r}>'
        )


class UnresolvedAttributes(dict[str, list[str]]):
    """Unresolved attribute names, optionally with the reasons they were lost."""
    @property
    def names(self) -> set[str]:
        return set(self)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (set, frozenset, list, tuple)):
            return set(self) == set(other)
        return super().__eq__(other)


class InheritedAttributes(dict[str, ResolvedAttribute]):
    """Resolved attributes with per-attribute provenance and failure details."""
    def __init__(
        self,
        resolved: dict[str, ResolvedAttribute],
        *,
        unresolved: UnresolvedAttributes | None = None,
        failures: list[ResolutionFailure] | None = None,
    ) -> None:
        super().__init__(resolved)
        self.sources: dict[str, AttributeSource] = {
            name: resolved_attr.source for name, resolved_attr in resolved.items()
        }
        self.unresolved = unresolved if unresolved is not None else UnresolvedAttributes()
        self.failures = failures if failures is not None else []

    @property
    def attributes(self) -> dict[str, AttributeValue]:
        return {name: attr.attribute for name, attr in self.items()}

    @property
    def origins(self) -> dict[str, AttributeSource]:
        return self.sources

    @property
    def attribute_sources(self) -> dict[str, AttributeSource]:
        return self.sources

    @property
    def provenance(self) -> dict[str, AttributeSource]:
        return self.sources

    @property
    def unverified(self) -> UnresolvedAttributes:
        return self.unresolved

    @property
    def missing(self) -> UnresolvedAttributes:
        return self.unresolved

    @property
    def report(self) -> dict[str, dict[str, Any]]:
        return {
            name: attr.as_dict() for name, attr in self.items()
        }

    def source_for(self, name: str) -> AttributeSource | None:
        return self.sources.get(name)

    def unresolved_attributes(self) -> set[str]:
        """Return the names that could not be verified."""
        return self.unresolved.names

    def failed_references(self) -> list[ResolutionFailure]:
        return self.failures

    def describe(self) -> str:
        lines = []
        for name, attr in self.items():
            lines.append(
                f'{name} = {attr.value!r} [{attr.form}] from {attr.source.describe()}'
            )
        for name in self.unresolved:
            lines.append(f'{name} = <unresolved: {", ".join(self.unresolved[name])}>')
        return '\n'.join(lines)

    def __str__(self) -> str:
        return self.describe()


AttributeOrigin = AttributeSource
AttributeProvenance = AttributeSource


class DIE:
    """ A DWARF debugging information entry. On creation, parses itself from
        the stream. Each DIE is held by a CU.

        Accessible attributes:

            tag:
                The DIE tag

            size:
                The size this DIE occupies in the section

            offset:
                The offset of this DIE in the stream

            attributes:
                An ordered dictionary mapping attribute names to values. It's
                ordered to preserve the order of attributes in the section

            has_children:
                Specifies whether this DIE has children

            abbrev_code:
                The abbreviation code pointing to an abbreviation entry (note
                that this is for informational purposes only - this object
                interacts with its abbreviation table transparently).

        See also the public methods.
    """
    def __init__(self, cu: CompileUnit | TypeUnit, stream: IO[bytes], offset: int) -> None:
        """ cu:
                CompileUnit object this DIE belongs to. Used to obtain context
                information (structs, abbrev table, etc.)

            stream, offset:
                The stream and offset into it where this DIE's data is located
        """
        self.cu = cu
        self.dwarfinfo = self.cu.dwarfinfo # get DWARFInfo context
        self.stream = stream
        self.offset = offset

        self.attributes: dict[str, Any] = {}
        self.tag: str | int | None = None
        self.has_children: bool | None = None
        self.abbrev_code: int | None = None
        self.size = 0
        # Null DIE terminator. It can be used to obtain offset range occupied
        # by this DIE including its whole subtree.
        self._terminator: DIE | None = None
        self._parent: DIE | None = None

        self._parse_DIE()

    def is_null(self) -> bool:
        """ Is this a null entry?
        """
        return self.tag is None

    def get_DIE_from_attribute(self, name: str) -> DIE:
        """ Return the DIE referenced by the named attribute of this DIE.
            The attribute must be in the reference attribute class.

            name:
                The name of the attribute in the reference class.
        """
        attr = self.attributes[name]
        if attr.form in ('DW_FORM_ref1', 'DW_FORM_ref2', 'DW_FORM_ref4',
                         'DW_FORM_ref8', 'DW_FORM_ref', 'DW_FORM_ref_udata'):
            refaddr = self.cu.cu_offset + attr.raw_value
            return self.cu.get_DIE_from_refaddr(refaddr)
        elif attr.form in ('DW_FORM_ref_addr'):
            return self.cu.dwarfinfo.get_DIE_from_refaddr(attr.raw_value)
        elif attr.form in ('DW_FORM_ref_sig8'):
            return self.cu.dwarfinfo.get_DIE_by_sig8(attr.raw_value)
        elif attr.form in ('DW_FORM_ref_sup4', 'DW_FORM_ref_sup8', 'DW_FORM_GNU_ref_alt'):
            if self.dwarfinfo.supplementary_dwarfinfo:
                return self.dwarfinfo.supplementary_dwarfinfo.get_DIE_from_refaddr(attr.raw_value)
            # FIXME: how to distinguish supplementary files from dwo ?
            raise NotImplementedError(f'{attr.form} to dwo')
        else:
            raise DWARFError(f'{attr} is not a reference class form attribute')

    def get_inherited_attributes(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None = None,
    ) -> InheritedAttributes:
        """Return attributes resolved through DWARF inheritance.

        Each attribute is resolved independently in this order:

        1. this DIE,
        2. the DIE named by ``DW_AT_abstract_origin``,
        3. the DIE named by ``DW_AT_specification``.

        Presence, not truthiness, decides whether an attribute is inherited:
        an explicit zero or empty value on the current DIE is kept. References
        are followed with the normal ``get_DIE_from_attribute`` machinery.
        Cycles are detected only on the active path, so a looping branch does
        not prevent other branches from supplying attributes.

        The result is a mapping from attribute name to ``ResolvedAttribute``.
        Each value forwards the normal AttributeValue fields and additionally
        exposes ``source``, ``die``, ``file`` and ``die_offset``. The mapping's
        ``sources``, ``unresolved`` and ``failures`` properties describe where
        values came from and what could not be verified.

        ``names`` can restrict resolution to specific attributes. If omitted,
        every attribute name reachable through the inheritance graph is tried.
        """
        return self._resolve_attributes(names, inherited=True)

    def get_attributes(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None = None,
        *,
        inherited: bool = True,
        include_inherited: bool | None = None,
        follow: bool | None = None,
    ) -> InheritedAttributes:
        """Return local or inherited attributes as a provenance-aware mapping.

        This is the general form of :meth:`get_inherited_attributes`. Pass
        ``inherited=False`` (or ``include_inherited=False``/``follow=False``)
        to restrict the result to attributes physically present on this DIE.
        The ordinary ``attributes`` dictionary remains unchanged.
        """
        if include_inherited is not None:
            inherited = include_inherited
        if follow is not None:
            inherited = follow
        return self._resolve_attributes(names, inherited=inherited)

    def get_attributes_with_source(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None = None,
    ) -> InheritedAttributes:
        """Alias for :meth:`get_inherited_attributes`."""
        return self.get_inherited_attributes(names)

    def get_attributes_with_provenance(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None = None,
    ) -> InheritedAttributes:
        """Alias for :meth:`get_inherited_attributes`."""
        return self.get_inherited_attributes(names)

    def get_attributes_with_origin(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None = None,
    ) -> InheritedAttributes:
        """Alias for :meth:`get_inherited_attributes`."""
        return self.get_inherited_attributes(names)

    def get_resolved_attributes(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None = None,
    ) -> InheritedAttributes:
        """Alias for :meth:`get_inherited_attributes`."""
        return self.get_inherited_attributes(names)

    def get_all_attributes(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None = None,
    ) -> InheritedAttributes:
        """Alias for :meth:`get_inherited_attributes`."""
        return self.get_inherited_attributes(names)

    def resolve_attributes(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None = None,
    ) -> InheritedAttributes:
        """Alias for :meth:`get_inherited_attributes`."""
        return self.get_inherited_attributes(names)

    def get_attribute(
        self,
        name: str,
        *,
        inherited: bool = True,
    ) -> ResolvedAttribute | None:
        """Return one resolved attribute, including its actual source."""
        result = self._resolve_attributes([name], inherited=inherited)
        return result.get(name)

    def get_inherited_attribute(self, name: str) -> ResolvedAttribute | None:
        """Return one inherited attribute, including its actual source."""
        return self.get_attribute(name)

    def get_inherited_attribute_with_source(self, name: str) -> ResolvedAttribute | None:
        """Alias for :meth:`get_attribute_with_source`."""
        return self.get_attribute(name)

    def get_attribute_with_source(self, name: str) -> ResolvedAttribute | None:
        """Return one attribute together with the DIE/file that supplied it."""
        return self.get_attribute(name)

    def get_attribute_with_origin(self, name: str) -> ResolvedAttribute | None:
        """Alias for :meth:`get_attribute_with_source`."""
        return self.get_attribute(name)

    def get_attribute_source(self, name: str) -> AttributeSource | None:
        """Return only the source of one resolved attribute."""
        resolved = self.get_attribute(name)
        return resolved.source if resolved is not None else None

    def get_attribute_provenance(self, name: str) -> AttributeSource | None:
        """Alias for :meth:`get_attribute_source`."""
        return self.get_attribute_source(name)

    def get_attribute_origin(self, name: str) -> AttributeSource | None:
        """Alias for :meth:`get_attribute_source`."""
        return self.get_attribute_source(name)

    def attribute_report(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Return a printable report for inherited attributes.

        Each entry contains the normal attribute fields plus ``file``,
        ``file_name``, ``die``, ``die_offset``, ``cu`` and ``dwarfinfo``.
        """
        return self.get_inherited_attributes(names).report

    def get_attribute_report(self, name: str) -> dict[str, Any] | None:
        """Return a printable report for one inherited attribute."""
        resolved = self.get_attribute(name)
        return resolved.as_dict() if resolved is not None else None

    def get_parent(self) -> DIE | None:
        """ Return the parent DIE of this DIE, or None if the DIE has no
            parent (i.e. is a top-level DIE).
        """
        if self._parent is None:
            self._search_ancestor_offspring()
        return self._parent

    def get_full_path(self) -> str:
        """ Return the full path filename for the DIE.

            The filename is the join of 'DW_AT_comp_dir' and 'DW_AT_name',
            either of which may be missing in practice. Note that its value is
            usually a string taken from the .debug_string section and the
            returned value will be a string.

            Both attributes are resolved through the normal DWARF inheritance
            rules, so an inlined DIE can obtain its name or directory from its
            abstract origin or specification.
        """
        resolved = self.get_inherited_attributes(('DW_AT_comp_dir', 'DW_AT_name'))
        comp_dir_attr = resolved.get('DW_AT_comp_dir', None)
        if comp_dir_attr is None:
            comp_dir = ''
        elif isinstance(comp_dir_attr.value, bytes):
            comp_dir = bytes2str(comp_dir_attr.value)
        else:
            comp_dir = str(comp_dir_attr.value)
        fname_attr = resolved.get('DW_AT_name', None)
        if fname_attr is None:
            fname = ''
        elif isinstance(fname_attr.value, bytes):
            fname = bytes2str(fname_attr.value)
        else:
            fname = str(fname_attr.value)
        return os.path.join(comp_dir, fname)

    def iter_children(self) -> Iterator[DIE]:
        """ Iterates all children of this DIE
        """
        return self.cu.iter_DIE_children(self)

    def iter_siblings(self) -> Iterator[DIE]:
        """ Yield all siblings of this DIE
        """
        parent = self.get_parent()
        if parent:
            for sibling in parent.iter_children():
                if sibling is not self:
                    yield sibling
        else:
            return

    # The following methods are used while creating the DIE and should not be
    # interesting to consumers
    #

    def set_parent(self, die: DIE) -> None:
        self._parent = die

    #------ PRIVATE ------#

    def _root_dwarfinfo(self) -> Any:
        return getattr(self, 'dwarfinfo', None) or getattr(self.cu, 'dwarfinfo', None)

    @staticmethod
    def _die_identity(die: DIE, dwarfinfo: Any) -> tuple[int, int, int]:
        return (
            id(dwarfinfo),
            id(getattr(die, 'cu', None)),
            getattr(die, 'offset', id(die)),
        )

    @staticmethod
    def _coerce_attribute(name: str, value: Any, die: DIE) -> AttributeValue:
        """Normalise real AttributeValue objects and simple test doubles."""
        die_offset = getattr(die, 'offset', None)
        if isinstance(value, AttributeValue):
            return value
        if hasattr(value, 'raw_value'):
            raw_value = value.raw_value
            return AttributeValue(
                name=name,
                form=getattr(value, 'form', ''),
                value=getattr(value, 'value', raw_value),
                raw_value=raw_value,
                offset=getattr(value, 'offset', die_offset),
                indirection_length=getattr(value, 'indirection_length', 0),
            )
        return AttributeValue(
            name=name,
            form='',
            value=value,
            raw_value=value,
            offset=die_offset,
            indirection_length=0,
        )

    def _make_resolved_attribute(
        self,
        die: DIE,
        name: str,
        value: Any,
        dwarfinfo: Any,
        *,
        via: tuple[str, ...],
        reference: Any = None,
    ) -> ResolvedAttribute:
        root_info = self._root_dwarfinfo()
        is_supplementary = (
            dwarfinfo is not None and root_info is not None and
            dwarfinfo is not root_info
        )
        source = AttributeSource(
            die,
            dwarfinfo,
            root_dwarfinfo=root_info,
            is_supplementary=is_supplementary,
            via=via,
            reference=reference,
        )
        return ResolvedAttribute(self._coerce_attribute(name, value, die), source)

    def _follow_inheritance_reference(
        self,
        die: DIE,
        name: str,
        dwarfinfo: Any,
    ) -> tuple[DIE | None, Any, ResolutionFailure | None]:
        """Follow one DW_AT_abstract_origin/specification reference."""
        attr = die.attributes.get(name)
        if attr is None:
            return None, dwarfinfo, None

        form = getattr(attr, 'form', None)
        raw_value = getattr(attr, 'raw_value', None)
        supplementary_info = None
        if form in ('DW_FORM_ref_sup4', 'DW_FORM_ref_sup8', 'DW_FORM_GNU_ref_alt'):
            supplementary_info = getattr(dwarfinfo, 'supplementary_dwarfinfo', None)
            if supplementary_info is None:
                supplementary_info = getattr(
                    getattr(die, 'dwarfinfo', None),
                    'supplementary_dwarfinfo',
                    None,
                )

        try:
            target = die.get_DIE_from_attribute(name)
        except Exception as exc:
            target = None
            failure = ResolutionFailure(
                die,
                name,
                f'{type(exc).__name__}: {exc}',
                dwarfinfo=dwarfinfo,
                exception=exc,
            )
            # A DIE read from the supplementary file can carry an incomplete
            # DWARFInfo in hand-built/test graphs. The reference form still
            # tells us which object file owns the target, so try the normal
            # section-offset lookup against that object's table.
            if supplementary_info is not None and raw_value is not None:
                get_die = getattr(supplementary_info, 'get_DIE_from_refaddr', None)
                if callable(get_die):
                    try:
                        target = get_die(raw_value)
                    except Exception:
                        target = None
            if target is None:
                return None, dwarfinfo, failure

        if target is None:
            failure = ResolutionFailure(
                die,
                name,
                'reference did not resolve to a DIE',
                dwarfinfo=dwarfinfo,
            )
            return None, dwarfinfo, failure

        if form in ('DW_FORM_ref_sup4', 'DW_FORM_ref_sup8', 'DW_FORM_GNU_ref_alt'):
            target_info = supplementary_info
        else:
            target_info = dwarfinfo
            if target_info is None:
                target_info = getattr(target, 'dwarfinfo', None)
        return target, target_info, None

    def _collect_resolvable_names(
        self,
        root_info: Any,
    ) -> tuple[list[str], list[ResolutionFailure]]:
        names: dict[str, None] = {}
        failures: list[ResolutionFailure] = []
        seen: set[tuple[int, int, int]] = set()
        stack: list[tuple[DIE, Any, tuple[str, ...], frozenset[tuple[int, int, int]]]] = [
            (self, root_info, (), frozenset())
        ]

        while stack:
            die, dwarfinfo, via, path = stack.pop()
            identity = self._die_identity(die, dwarfinfo)
            if identity in seen:
                continue
            seen.add(identity)
            path = path | {identity}

            for attr_name in die.attributes:
                names.setdefault(attr_name, None)

            targets = []
            for reference_name in _INHERITANCE_ATTRIBUTES:
                target, target_info, failure = self._follow_inheritance_reference(
                    die, reference_name, dwarfinfo
                )
                if failure is not None:
                    failures.append(failure)
                elif target is not None:
                    target_identity = self._die_identity(target, target_info)
                    if target_identity in path:
                        failures.append(ResolutionFailure(
                            die,
                            reference_name,
                            'cycle through an active inheritance path',
                            dwarfinfo=dwarfinfo,
                            target=target,
                        ))
                    else:
                        targets.append((
                            target,
                            target_info,
                            via + (reference_name,),
                            path,
                        ))
            # Preserve the declared inheritance order in the walk.
            stack.extend(reversed(targets))

        return list(names), failures

    def _find_inherited_attribute(
        self,
        name: str,
        die: DIE,
        dwarfinfo: Any,
        active: set[tuple[int, int, int]],
        via: tuple[str, ...],
        reference: Any = None,
    ) -> tuple[ResolvedAttribute | None, list[ResolutionFailure]]:
        """Resolve one attribute without letting one bad path poison others."""
        if name in die.attributes:
            return (
                self._make_resolved_attribute(
                    die,
                    name,
                    die.attributes[name],
                    dwarfinfo,
                    via=via,
                    reference=reference,
                ),
                [],
            )

        failures: list[ResolutionFailure] = []
        for reference_name in _INHERITANCE_ATTRIBUTES:
            if reference_name not in die.attributes:
                continue

            target, target_info, failure = self._follow_inheritance_reference(
                die, reference_name, dwarfinfo
            )
            if failure is not None:
                failures.append(failure)
                continue
            if target is None:
                continue

            identity = self._die_identity(target, target_info)
            if identity in active:
                failures.append(ResolutionFailure(
                    die,
                    reference_name,
                    'cycle through an active inheritance path',
                    dwarfinfo=dwarfinfo,
                    target=target,
                ))
                continue

            active.add(identity)
            found, branch_failures = self._find_inherited_attribute(
                name,
                target,
                target_info,
                active,
                via + (reference_name,),
                die.attributes[reference_name],
            )
            active.remove(identity)
            failures.extend(branch_failures)
            if found is not None:
                return found, failures

        return None, failures

    def _resolve_attributes(
        self,
        names: Iterator[str] | list[str] | tuple[str, ...] | None,
        *,
        inherited: bool,
    ) -> InheritedAttributes:
        root_info = self._root_dwarfinfo()
        explicit_names = names is not None
        failures: list[ResolutionFailure] = []

        if names is None:
            if inherited:
                name_list, failures = self._collect_resolvable_names(root_info)
            else:
                name_list = list(self.attributes)
        elif isinstance(names, str):
            name_list = [names]
        else:
            name_list = list(names)

        resolved: dict[str, ResolvedAttribute] = {}
        unresolved = UnresolvedAttributes()
        for name in name_list:
            if inherited:
                active = {self._die_identity(self, root_info)}
                found, failures_for_name = self._find_inherited_attribute(
                    name, self, root_info, active, ()
                )
                failures.extend(failures_for_name)
            else:
                found = None
                failures_for_name = []
                if name in self.attributes:
                    found = self._make_resolved_attribute(
                        self,
                        name,
                        self.attributes[name],
                        root_info,
                        via=(),
                    )

            if found is not None:
                resolved[name] = found
            else:
                reasons = [failure.reason for failure in failures_for_name]
                if not reasons and explicit_names:
                    reasons = ['attribute not found']
                if reasons:
                    unresolved[name] = reasons

        # Keep the report deterministic and do not repeat the same branch
        # failure once per requested attribute.
        unique_failures = []
        seen_failures = set()
        for failure in failures:
            key = (
                id(failure.die),
                failure.attribute,
                failure.reason,
                id(failure.target),
            )
            if key not in seen_failures:
                seen_failures.add(key)
                unique_failures.append(failure)

        return InheritedAttributes(
            resolved,
            unresolved=unresolved,
            failures=unique_failures,
        )

    def _search_ancestor_offspring(self) -> None:
        """ Search our ancestors identifying their offspring to find our parent.

            DIEs are stored as a flattened tree.  The top DIE is the ancestor
            of all DIEs in the unit.  Each parent is guaranteed to be at
            an offset less than their children.  In each generation of children
            the sibling with the closest offset not greater than our offset is
            our ancestor.
        """
        # This code is called when get_parent notices that the _parent has
        # not been identified.  To avoid execution for each sibling record all
        # the children of any parent iterated.  Assuming get_parent will also be
        # called for siblings, it is more efficient if siblings references are
        # provided and no worse than a single walk if they are missing, while
        # stopping iteration early could result in O(n^2) walks.
        search: DIE = self.cu.get_top_DIE()
        while search.offset < self.offset:
            prev = search
            for child in search.iter_children():
                child.set_parent(search)
                if child.offset <= self.offset:
                    prev = child

            # We also need to check the offset of the terminator DIE
            if search.has_children and search._terminator and search._terminator.offset <= self.offset:
                    prev = search._terminator

            # If we didn't find a closer parent, give up, don't loop.
            # Either we mis-parsed an ancestor or someone created a DIE
            # by an offset that was not actually the start of a DIE.
            if prev is search:
                raise ValueError(f"offset {self.offset} not in CU {self.cu.cu_offset} DIE tree")

            search = prev

    def __repr__(self) -> str:
        s = f'DIE {self.tag}, size={self.size}, has_children={self.has_children}\n'
        for attrname, attrval in self.attributes.items():
            s += f'    |{attrname:18}:  {attrval}\n'
        return s

    def __str__(self) -> str:
        return self.__repr__()

    def _parse_DIE(self) -> None:
        """ Parses the DIE info from the section, based on the abbreviation
            table of the CU
        """
        try:
            structs = self.cu.structs
            stream = self.stream

            # A DIE begins with the abbreviation code. Read it and use it to
            # obtain the abbrev declaration for this DIE.
            # Note: here and elsewhere, preserve_stream_pos is used on operations
            # that manipulate the stream by reading data from it.
            stream.seek(self.offset)
            self.abbrev_code = structs.the_Dwarf_uleb128.parse_stream(stream)
            assert self.abbrev_code is not None

            # This may be a null entry
            if self.abbrev_code == 0:
                self.size = stream.tell() - self.offset
                return

            abbrev_decl = self.cu.get_abbrev_table().get_abbrev(self.abbrev_code)
            self.tag = abbrev_decl['tag']
            self.has_children = abbrev_decl.has_children()

            # Guided by the attributes listed in the abbreviation declaration, parse
            # values from the stream.
            for spec in abbrev_decl['attr_spec']:
                form = spec.form
                name = spec.name
                attr_offset = stream.tell()
                indirection_length = 0
                # Special case here: the attribute value is stored in the attribute
                # definition in the abbreviation spec, not in the DIE itself.
                if form == 'DW_FORM_implicit_const':
                    value = spec.value
                    raw_value = value
                # Another special case: the attribute value is a form code followed by the real value in that form
                elif form == 'DW_FORM_indirect':
                    (form, raw_value, indirection_length) = self._resolve_indirect()
                    value = self._translate_attr_value(form, raw_value)
                else:
                    dw_form = structs.Dwarf_dw_form[form]
                    assert dw_form is not None
                    raw_value = dw_form.parse_stream(stream)
                    value = self._translate_attr_value(form, raw_value)
                self.attributes[name] = AttributeValue(
                    name=name,
                    form=form,
                    value=value,
                    raw_value=raw_value,
                    offset=attr_offset,
                    indirection_length = indirection_length)

            self.size = stream.tell() - self.offset
        except ConstructError as e:
            raise ELFParseError(str(e))

    def _resolve_indirect(self) -> tuple[str, int, int]:
        # Supports arbitrary indirection nesting (the standard doesn't prohibit that).
        # Expects the stream to be at the real form.
        # Returns (form, raw_value, length).
        structs = self.cu.structs
        length = 1
        real_form_code: int = struct_parse(structs.the_Dwarf_uleb128, self.stream) # Numeric form code
        while True:
            try:
                real_form = DW_FORM_raw2name[real_form_code] # Form name or exception if bogus code
            except KeyError:
                raise DWARFError(f'Found DW_FORM_indirect with unknown real form 0x{real_form_code:x}')

            dw_form = structs.Dwarf_dw_form[real_form]
            assert dw_form is not None
            raw_value: int = struct_parse(dw_form, self.stream)

            if real_form != 'DW_FORM_indirect': # Happy path: one level of indirection
                return (real_form, raw_value, length)
            else: # Indirection cascade
                length += 1
                real_form_code = raw_value
                # And continue parsing
            # No explicit infinite loop guard because the stream will end eventually

    def _translate_attr_value(self, form: str, raw_value: Any) -> Any:
        """ Translate a raw attr value according to the form
        """
        # Indirect forms can only be parsed if the top DIE of this CU has already been parsed
        # and listed in the CU, since the top DIE would have to contain the DW_AT_xxx_base attributes.
        # This breaks if there is an indirect encoding in the top DIE itself before the
        # corresponding _base, and it was seen in the wild.
        # There is a hook in get_top_DIE() to resolve those lazily.
        translate_indirect = self.cu.has_top_DIE() or self.offset != self.cu.cu_die_offset
        if form == 'DW_FORM_strp':
            return self.dwarfinfo.get_string_from_table(raw_value)
        elif form == 'DW_FORM_line_strp':
            return self.dwarfinfo.get_string_from_linetable(raw_value)
        elif form in ('DW_FORM_GNU_strp_alt', 'DW_FORM_strp_sup') and self.dwarfinfo.supplementary_dwarfinfo:
            return self.dwarfinfo.supplementary_dwarfinfo.get_string_from_table(raw_value)
        elif form == 'DW_FORM_flag':
            return raw_value != 0
        elif form == 'DW_FORM_flag_present':
            return True
        elif form in ('DW_FORM_addrx', 'DW_FORM_addrx1', 'DW_FORM_addrx2', 'DW_FORM_addrx3', 'DW_FORM_addrx4') and translate_indirect:
            return self.cu.dwarfinfo.get_addr(self.cu, raw_value)
        elif form in ('DW_FORM_strx', 'DW_FORM_strx1', 'DW_FORM_strx2', 'DW_FORM_strx3', 'DW_FORM_strx4') and translate_indirect:
            assert self.dwarfinfo.debug_str_offsets_sec is not None
            stream = self.dwarfinfo.debug_str_offsets_sec.stream
            base_offset = _get_base_offset(self.cu, 'DW_AT_str_offsets_base')
            offset_size = 4 if self.cu.structs.dwarf_format == 32 else 8
            str_offset = struct_parse(self.cu.structs.the_Dwarf_offset, stream, base_offset + raw_value*offset_size)
            return self.dwarfinfo.get_string_from_table(str_offset)
        elif form == 'DW_FORM_loclistx' and translate_indirect:
            assert self.dwarfinfo.debug_loclists_sec is not None
            return _resolve_via_offset_table(self.dwarfinfo.debug_loclists_sec.stream, self.cu, raw_value, 'DW_AT_loclists_base')
        elif form == 'DW_FORM_rnglistx' and translate_indirect:
            assert self.dwarfinfo.debug_rnglists_sec is not None
            return _resolve_via_offset_table(self.dwarfinfo.debug_rnglists_sec.stream, self.cu, raw_value, 'DW_AT_rnglists_base')
        return raw_value

    def _translate_indirect_attributes(self) -> None:
        """ This is a hook to translate the DW_FORM_...x values in the top DIE
            once the top DIE is parsed to the end. They can't be translated
            while the top DIE is being parsed, because they implicitly make a
            reference to the DW_AT_xxx_base attribute in the same DIE that may
            not have been parsed yet.
        """
        for key, attr in self.attributes.items():
            if attr.form in ('DW_FORM_strx', 'DW_FORM_strx1', 'DW_FORM_strx2', 'DW_FORM_strx3', 'DW_FORM_strx4',
                'DW_FORM_addrx', 'DW_FORM_addrx1', 'DW_FORM_addrx2', 'DW_FORM_addrx3', 'DW_FORM_addrx4',
                'DW_FORM_loclistx', 'DW_FORM_rnglistx'):
                # Can't change value in place, got to replace the whole attribute record
                self.attributes[key] = AttributeValue(
                    name=attr.name,
                    form=attr.form,
                    value=self._translate_attr_value(attr.form, attr.raw_value),
                    raw_value=attr.raw_value,
                    offset=attr.offset,
                    indirection_length=attr.indirection_length)
