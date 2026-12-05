#------------------------------------------------------------------------------
# elftools: elf/versiondiff.py
#
# Cross-file comparison of GNU symbol versioning
#
# This code is in the public domain
#------------------------------------------------------------------------------
from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple, TypedDict

from .gnuversions import GNUVerDefSection, GNUVerNeedSection, GNUVerSymSection

if TYPE_CHECKING:
    from .elffile import ELFFile


class VersionedSymbol(NamedTuple):
    """ One symbol/version association of a single file.

        The association is identified semantically by (symbol, name,
        filename) so it can be matched across files, while index and
        symbol_index keep the file-local numbering reported by
        GNUVerSymSection.get_symbol_version.
    """
    symbol: str
    name: str
    filename: str | None
    hidden: bool
    index: int
    symbol_index: int


class RenumberedVersion(TypedDict):
    """ A version association that is identical in both files except for
        its file-local version index.
    """
    symbol: str
    name: str
    filename: str | None
    old_index: int
    new_index: int


class DefaultVersionChange(TypedDict):
    """ A change of the default (non-hidden) version selected for a symbol
        name. All indices are file-local: old_* refers to the old file,
        new_* to the new file. Fields are None on the side where the
        symbol name has no default version.
    """
    symbol: str
    old_name: str | None
    new_name: str | None
    old_index: int | None
    new_index: int | None
    old_symbol_index: int | None
    new_symbol_index: int | None


class ProviderChange(TypedDict):
    """ A referenced version whose providing library (the verneed
        filename) changed between the two files.
    """
    name: str
    old_filename: str | None
    new_filename: str | None
    old_index: int
    new_index: int


class VersionSnapshot:
    """ Semantic view of the GNU symbol versioning of one ELF file.

        symbols holds every symbol table entry carrying a named version,
        definitions maps defined version names to their local index, and
        requirements maps (provider filename, version name) pairs to
        their local index.
    """
    def __init__(self, elffile: ELFFile) -> None:
        self.symbols: list[VersionedSymbol] = []
        self.definitions: dict[str, int] = {}
        self.requirements: dict[tuple[str | None, str], int] = {}
        for section in elffile.iter_sections():
            if isinstance(section, GNUVerSymSection):
                self._read_versym(section)
            elif isinstance(section, GNUVerDefSection):
                for verdef, verdaux_iter in section.iter_versions():
                    self.definitions[next(verdaux_iter).name] = verdef['vd_ndx']
            elif isinstance(section, GNUVerNeedSection):
                for verneed, vernaux_iter in section.iter_versions():
                    for vernaux in vernaux_iter:
                        if vernaux['vna_other']:
                            self.requirements[(verneed.name, vernaux.name)] = \
                                vernaux['vna_other']

    def _read_versym(self, versym: GNUVerSymSection) -> None:
        for n in range(versym.num_symbols()):
            version = versym.get_symbol_version(n)
            if version is None or version['name'] is None:
                continue
            self.symbols.append(VersionedSymbol(
                symbol=versym.get_symbol(n).name,
                name=version['name'],
                filename=version['filename'],
                hidden=version['hidden'],
                index=version['index'],
                symbol_index=n))


class VersionDiff:
    """ Result of a semantic comparison of the GNU symbol versioning of
        two ELF files.

        Associations are matched across the files by their semantic key
        (symbol name, version name, provider filename), never by table
        order or local indices. As a result, a pure renumbering of the
        version tables lands in renumbered and is not a semantic change,
        while added/removed hold genuinely new or vanished associations.
        default_changes and provider_changes are reported independently:
        the former tracks which version is selected by default for each
        symbol name, the latter tracks which library provides each
        referenced version. All records carry the file-local indices of
        both files.
    """
    def __init__(self, old: VersionSnapshot, new: VersionSnapshot) -> None:
        self.old = old
        self.new = new
        self.renumbered: list[RenumberedVersion] = []
        self.added: list[VersionedSymbol] = []
        self.removed: list[VersionedSymbol] = []
        self.default_changes: list[DefaultVersionChange] = []
        self.provider_changes: list[ProviderChange] = []
        self._diff_symbols(old, new)
        self._diff_defaults(old, new)
        self._diff_providers(old, new)

    @property
    def has_semantic_changes(self) -> bool:
        """ True if the two files differ semantically. Pure renumbering
            of version indices does not count as a semantic change.
        """
        return bool(self.added or self.removed or self.default_changes
                    or self.provider_changes)

    def _diff_symbols(self, old: VersionSnapshot, new: VersionSnapshot) -> None:
        old_by_key = {(s.symbol, s.name, s.filename): s for s in old.symbols}
        new_by_key = {(s.symbol, s.name, s.filename): s for s in new.symbols}
        for key, old_sym in old_by_key.items():
            new_sym = new_by_key.get(key)
            if new_sym is None:
                self.removed.append(old_sym)
            elif old_sym.index != new_sym.index:
                self.renumbered.append({
                    'symbol': old_sym.symbol,
                    'name': old_sym.name,
                    'filename': old_sym.filename,
                    'old_index': old_sym.index,
                    'new_index': new_sym.index})
        for key, new_sym in new_by_key.items():
            if key not in old_by_key:
                self.added.append(new_sym)

    @staticmethod
    def _default_versions(
            symbols: list[VersionedSymbol]) -> dict[str, VersionedSymbol]:
        defaults: dict[str, VersionedSymbol] = {}
        for sym in symbols:
            if not sym.hidden and sym.symbol not in defaults:
                defaults[sym.symbol] = sym
        return defaults

    def _diff_defaults(self, old: VersionSnapshot, new: VersionSnapshot) -> None:
        old_defaults = self._default_versions(old.symbols)
        new_defaults = self._default_versions(new.symbols)
        seen = set()
        for symbol in list(old_defaults) + list(new_defaults):
            if symbol in seen:
                continue
            seen.add(symbol)
            old_sym = old_defaults.get(symbol)
            new_sym = new_defaults.get(symbol)
            old_name = old_sym.name if old_sym is not None else None
            new_name = new_sym.name if new_sym is not None else None
            if old_name != new_name:
                self.default_changes.append({
                    'symbol': symbol,
                    'old_name': old_name,
                    'new_name': new_name,
                    'old_index': old_sym.index if old_sym is not None else None,
                    'new_index': new_sym.index if new_sym is not None else None,
                    'old_symbol_index':
                        old_sym.symbol_index if old_sym is not None else None,
                    'new_symbol_index':
                        new_sym.symbol_index if new_sym is not None else None})

    def _diff_providers(self, old: VersionSnapshot, new: VersionSnapshot) -> None:
        # Requirements present under the same (filename, name) key in both
        # files are paired exactly; only the leftovers are matched by name
        # alone, so a same-named version required from another library is
        # never mis-paired by string order.
        remaining_new: dict[str, list[tuple[str | None, int]]] = {}
        for (filename, name), index in new.requirements.items():
            if (filename, name) not in old.requirements:
                remaining_new.setdefault(name, []).append((filename, index))
        for (filename, name), old_index in old.requirements.items():
            if (filename, name) in new.requirements:
                continue
            candidates = remaining_new.get(name)
            if not candidates:
                continue
            new_filename, new_index = candidates.pop(0)
            self.provider_changes.append({
                'name': name,
                'old_filename': filename,
                'new_filename': new_filename,
                'old_index': old_index,
                'new_index': new_index})


def compare_versions(old: ELFFile, new: ELFFile) -> VersionDiff:
    """ Compare the GNU symbol versioning of two ELF files, e.g. an old
        and a new build of the same shared object. Both files are only
        parsed, never loaded or executed.
    """
    return VersionDiff(VersionSnapshot(old), VersionSnapshot(new))
