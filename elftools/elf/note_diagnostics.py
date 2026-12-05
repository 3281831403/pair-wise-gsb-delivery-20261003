#-------------------------------------------------------------------------------
# elftools: elf/note_diagnostics.py
#
# Joint, read-only diagnostics for ELF note sections and note segments.
#
# The existing NoteSection.iter_notes() and NoteSegment.iter_notes()
# interfaces remain unchanged.  This module adds a correlated view that keeps
# physical note ranges separate even when several declarations point at the
# same bytes, and retains ranges that could not be fully verified.
#-------------------------------------------------------------------------------
from __future__ import annotations

import json
import struct
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from ..common.utils import roundup
from .enums import ENUM_NOTE_N_TYPE

if TYPE_CHECKING:
    from typing import IO

    from .elffile import ELFFile

NOTE_HEADER_SIZE = 12
GNU_OWNER = 'GNU'
GNU_BUILD_ID_TYPE = 3

STATUS_COMPLETE = 'complete'
STATUS_PARTIAL_SOURCE = 'partial_source_range'
STATUS_TRUNCATED_FILE = 'truncated_file'
STATUS_PARTIAL_BOTH = 'partial_source_and_truncated_file'
STATUS_HEADER_UNREADABLE = 'header_unreadable'
STATUS_READ_SHORT = 'read_short'
STATUS_ERROR = 'error'

_GNU_TYPE_NAMES = {
    value: name
    for name, value in ENUM_NOTE_N_TYPE.items()
    if name != '_default_'
}


def _stream_length(stream: IO[bytes]) -> int:
    saved_position = stream.tell()
    try:
        stream.seek(0, 2)
        return int(stream.tell())
    finally:
        stream.seek(saved_position)


def _read_at(stream: IO[bytes], offset: int, size: int) -> bytes:
    stream.seek(offset)
    return stream.read(size)


def _decode_owner(raw_owner: bytes) -> str | None:
    if not raw_owner:
        return None
    nul_position = raw_owner.find(b'\0')
    if nul_position >= 0:
        raw_owner = raw_owner[:nul_position]
    return raw_owner.decode('utf-8', errors='replace')


def _source_ref(source: dict[str, Any]) -> dict[str, Any]:
    return {
        'id': source['id'],
        'kind': source['kind'],
        'index': source['index'],
        'name': source.get('name'),
    }


def _make_source(
    kind: str,
    index: int,
    name: str | None,
    offset: int,
    size: int,
    file_size: int,
) -> dict[str, Any]:
    end = offset + size
    if offset > file_size:
        range_status = 'offset_past_eof'
        message = f'{kind} declaration starts at {offset}, past file length {file_size}'
    elif end > file_size:
        range_status = 'range_exceeds_file'
        message = (
            f'{kind} declaration [{offset}, {end}) extends past file length '
            f'{file_size}'
        )
    else:
        range_status = 'fully_within_file'
        message = None

    return {
        'id': f'{kind}:{index}',
        'kind': kind,
        'index': index,
        'name': name,
        'offset': offset,
        'size': size,
        'end': end,
        'file_size': file_size,
        'range_status': range_status,
        'message': message,
        'observations': [],
        'error': None,
    }


def _collect_sources(
    elffile: ELFFile,
    file_size: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    sources: list[dict[str, Any]] = []
    errors: list[str] = []

    try:
        for index, section in enumerate(elffile.iter_sections()):
            if section['sh_type'] != 'SHT_NOTE':
                continue
            sources.append(
                _make_source(
                    'section',
                    index,
                    section.name,
                    int(section['sh_offset']),
                    int(section['sh_size']),
                    file_size,
                )
            )
    except Exception as exc:  # diagnostic must retain other views
        errors.append(f'Unable to enumerate note sections: {type(exc).__name__}: {exc}')

    try:
        for index, segment in enumerate(elffile.iter_segments()):
            if segment['p_type'] != 'PT_NOTE':
                continue
            sources.append(
                _make_source(
                    'segment',
                    index,
                    None,
                    int(segment['p_offset']),
                    int(segment['p_filesz']),
                    file_size,
                )
            )
    except Exception as exc:  # diagnostic must retain other views
        errors.append(f'Unable to enumerate note segments: {type(exc).__name__}: {exc}')

    return sources, errors


def _base_observation(source: dict[str, Any], start: int) -> dict[str, Any]:
    return {
        'source_id': source['id'],
        'source_kind': source['kind'],
        'source_index': source['index'],
        'start': start,
        'end': None,
        'namesz': None,
        'descsz': None,
        'type_number': None,
        'type_name': None,
        'owner': None,
        'owner_prefix': None,
        'build_id': None,
        'status': STATUS_ERROR,
        'reason': '',
        'covered_range': None,
        'missing_source_range': None,
        'missing_file_range': None,
        'name_range': None,
        'descriptor_range': None,
        'error': None,
    }


def _scan_source(elffile: ELFFile, source: dict[str, Any]) -> None:
    stream = elffile.stream
    header_struct = struct.Struct('<III' if elffile.little_endian else '>III')
    position = int(source['offset'])
    source_end = int(source['end'])
    file_size = int(source['file_size'])

    while position < source_end:
        observation = _base_observation(source, position)
        header_available_end = min(position + NOTE_HEADER_SIZE, source_end, file_size)
        header_length = max(0, header_available_end - position)
        header_raw = _read_at(stream, position, header_length)

        if len(header_raw) < NOTE_HEADER_SIZE:
            has_completed_note = any(
                observation['status'] == STATUS_COMPLETE
                for observation in source['observations']
            )
            if has_completed_note and header_raw == b'\0' * len(header_raw):
                # The linker/section alignment can leave a short zero pad tail
                # after the final complete note.  It is not another declaration.
                return

            observation.update(
                status=STATUS_HEADER_UNREADABLE,
                reason=(
                    f"Source {source['id']} cannot read the 12-byte note header at "
                    f'offset {position}; only {len(header_raw)} byte(s) are available.'
                ),
                covered_range=[position, position + len(header_raw)],
                missing_source_range=(
                    [source_end, position + NOTE_HEADER_SIZE]
                    if source_end < position + NOTE_HEADER_SIZE
                    else None
                ),
                missing_file_range=(
                    [file_size, position + NOTE_HEADER_SIZE]
                    if file_size < position + NOTE_HEADER_SIZE
                    else None
                ),
            )
            source['observations'].append(observation)
            return

        namesz, descsz, type_number = header_struct.unpack(header_raw)
        name_disk_size = roundup(namesz, 2)
        desc_disk_size = roundup(descsz, 2)
        name_start = position + NOTE_HEADER_SIZE
        name_end = name_start + name_disk_size
        descriptor_start = name_end
        record_end = descriptor_start + desc_disk_size

        name_read_end = min(name_end, source_end, file_size)
        name_raw = (
            _read_at(stream, name_start, max(0, name_read_end - name_start))
            if name_read_end > name_start
            else b''
        )
        descriptor_read_end = min(record_end, source_end, file_size)
        descriptor_raw = (
            _read_at(
                stream,
                descriptor_start,
                max(0, descriptor_read_end - descriptor_start),
            )
            if descriptor_read_end > descriptor_start
            else b''
        )

        observation.update(
            end=record_end,
            namesz=namesz,
            descsz=descsz,
            type_number=type_number,
            name_range=[name_start, name_start + namesz],
            descriptor_range=[descriptor_start, descriptor_start + descsz],
        )

        if record_end <= source_end and record_end <= file_size:
            if (
                len(name_raw) != name_disk_size
                or len(descriptor_raw) != desc_disk_size
            ):
                observation.update(
                    status=STATUS_READ_SHORT,
                    reason=(
                        f"Source {source['id']} declared note [{position}, {record_end}); "
                        'a body read returned fewer bytes than the aligned note size.'
                    ),
                    covered_range=[position, record_end],
                    error='short read from ELF stream',
                )
                source['observations'].append(observation)
                return

            owner = _decode_owner(name_raw[:namesz])
            descriptor = descriptor_raw[:descsz]
            is_gnu_build_id = (
                owner == GNU_OWNER and type_number == GNU_BUILD_ID_TYPE
            )
            observation.update(
                owner=owner,
                type_name=(
                    _GNU_TYPE_NAMES.get(type_number, type_number)
                    if owner == GNU_OWNER
                    else type_number
                ),
                build_id=descriptor.hex() if is_gnu_build_id else None,
                status=STATUS_COMPLETE,
                reason=(
                    f"Source {source['id']} fully read note range [{position}, {record_end}]."
                ),
                covered_range=[position, record_end],
            )
            source['observations'].append(observation)
            position = record_end
            continue

        missing_source = (
            [source_end, record_end] if record_end > source_end else None
        )
        missing_file = (
            [file_size, record_end] if record_end > file_size else None
        )
        if missing_source is not None and missing_file is not None:
            status = STATUS_PARTIAL_BOTH
            reason = (
                f"Note at {position} declares {record_end - position} bytes through "
                f'{record_end}, but source {source["id"]} ends at {source_end} and the '
                f'file length is {file_size}; this view did not verify the record.'
            )
        elif missing_source is not None:
            status = STATUS_PARTIAL_SOURCE
            reason = (
                f"Source {source['id']} covers only [{position}, {source_end}) of note "
                f'record [{position}, {record_end}); it saw the prefix but not the complete '
                'declared record.'
            )
        else:
            status = STATUS_TRUNCATED_FILE
            reason = (
                f"Source {source['id']} covers note [{position}, {record_end}), but the "
                f'actual file length is {file_size}; the file-backed view did not finish.'
            )

        owner = None
        owner_prefix = None
        if len(name_raw) >= namesz:
            owner = _decode_owner(name_raw[:namesz])
        elif name_raw:
            owner_prefix = _decode_owner(name_raw)

        observation.update(
            owner=owner,
            owner_prefix=owner_prefix,
            type_name=(
                _GNU_TYPE_NAMES.get(type_number, type_number)
                if owner == GNU_OWNER
                else type_number
            ),
            status=status,
            reason=reason,
            covered_range=[
                position,
                min(record_end, source_end, file_size),
            ],
            missing_source_range=missing_source,
            missing_file_range=missing_file,
        )
        source['observations'].append(observation)
        return


def _build_report(
    file_size: int,
    sources: list[dict[str, Any]],
    collection_errors: list[str],
) -> dict[str, Any]:
    records_by_key: dict[tuple[int, int], dict[str, Any]] = {}

    for source in sources:
        for observation in source['observations']:
            if observation['end'] is None:
                continue
            key = (int(observation['start']), int(observation['end']))
            record = records_by_key.get(key)
            if record is None:
                record = {
                    'record_id': f'note@{key[0]:x}-{key[1]:x}',
                    'range': [key[0], key[1]],
                    'start': key[0],
                    'end': key[1],
                    'status': 'incomplete',
                    'owner': None,
                    'type_number': None,
                    'type_name': None,
                    'is_gnu_build_id': False,
                    'gnu_build_id_candidate': False,
                    'build_id': None,
                    'read_by': [],
                    'partial_coverages': [],
                    'observations': [],
                    'issues': [],
                }
                records_by_key[key] = record
            record['observations'].append(observation)

    for record in records_by_key.values():
        observations = record['observations']
        complete_observations = [
            observation
            for observation in observations
            if observation['status'] == STATUS_COMPLETE
        ]

        if complete_observations:
            canonical = complete_observations[0]
            record['status'] = 'verified'
            record['owner'] = canonical['owner']
            record['type_number'] = canonical['type_number']
            record['type_name'] = canonical['type_name']
            record['build_id'] = canonical['build_id']
            record['is_gnu_build_id'] = canonical['build_id'] is not None
            record['gnu_build_id_candidate'] = (
                canonical['owner'] == GNU_OWNER
                and canonical['type_number'] == GNU_BUILD_ID_TYPE
            )
            seen_source_ids: set[str] = set()
            for observation in complete_observations:
                source_id = observation['source_id']
                if source_id in seen_source_ids:
                    continue
                seen_source_ids.add(source_id)
                record['read_by'].append(
                    {
                        'id': source_id,
                        'kind': observation['source_kind'],
                        'index': observation['source_index'],
                    }
                )
        else:
            parsed_observation = next(
                (
                    observation
                    for observation in observations
                    if observation['type_number'] is not None
                ),
                observations[0],
            )
            record['status'] = 'unverified'
            record['owner'] = parsed_observation['owner']
            record['type_number'] = parsed_observation['type_number']
            record['type_name'] = parsed_observation['type_name']
            record['gnu_build_id_candidate'] = any(
                observation['owner'] == GNU_OWNER
                and observation['type_number'] == GNU_BUILD_ID_TYPE
                for observation in observations
            )
            record['issues'].extend(
                observation['reason']
                for observation in observations
                if observation['status'] != STATUS_COMPLETE
            )

    partial_coverages: list[dict[str, Any]] = []
    for record in records_by_key.values():
        record_start = int(record['start'])
        record_end = int(record['end'])
        for source in sources:
            source_start = int(source['offset'])
            source_end = int(source['end'])
            if source_end <= record_start or record_end <= source_start:
                continue
            if source_start <= record_start and record_end <= source_end:
                continue

            covered_start = max(record_start, source_start)
            covered_end = min(record_end, source_end)
            uncovered_ranges: list[list[int]] = []
            if record_start < covered_start:
                uncovered_ranges.append([record_start, covered_start])
            if covered_end < record_end:
                uncovered_ranges.append([covered_end, record_end])

            if source_start == record_start and source_end < record_end:
                relation = 'prefix'
            elif source_start > record_start and source_end == record_end:
                relation = 'suffix'
            elif source_start >= record_start and source_end <= record_end:
                relation = 'source_inside_record'
            else:
                relation = 'overlap'

            coverage = {
                'record_id': record['record_id'],
                'record_range': [record_start, record_end],
                'source': _source_ref(source),
                'source_range': [source_start, source_end],
                'covered_range': [covered_start, covered_end],
                'uncovered_ranges': uncovered_ranges,
                'relation': relation,
            }
            partial_coverages.append(coverage)
            record['partial_coverages'].append(coverage)

    records = [
        records_by_key[key]
        for key in sorted(records_by_key, key=lambda item: (item[0], item[1]))
    ]

    complete_declarations = [
        {
            'record_id': record['record_id'],
            'range': record['range'],
            'owner': record['owner'],
            'type_number': record['type_number'],
            'type_name': record['type_name'],
            'build_id': record['build_id'],
            'sources_reading_range': record['read_by'],
        }
        for record in records
        if record['status'] == 'verified'
    ]

    build_ids = [
        {
            'build_id': record['build_id'],
            'range': record['range'],
            'record_id': record['record_id'],
            'sources': [source['id'] for source in record['read_by']],
        }
        for record in records
        if record['is_gnu_build_id']
    ]

    build_id_groups_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for claim in build_ids:
        build_id_groups_map[str(claim['build_id'])].append(claim)
    build_id_groups = [
        {
            'build_id': build_id,
            'physical_record_count': len(claims),
            'records': claims,
        }
        for build_id, claims in sorted(build_id_groups_map.items())
    ]

    conflicts: list[dict[str, Any]] = []
    if len(build_id_groups_map) > 1:
        conflicts.append(
            {
                'status': 'conflicting_build_ids',
                'distinct_build_ids': sorted(build_id_groups_map),
                'claims': build_ids,
                'ranges': [
                    [claim['range'], claim['build_id']]
                    for claim in build_ids
                ],
            }
        )

    unverified_ranges: list[dict[str, Any]] = []
    for source in sources:
        for observation in source['observations']:
            if observation['status'] == STATUS_COMPLETE:
                continue
            declared_range = (
                [observation['start'], observation['end']]
                if observation['end'] is not None
                else observation['covered_range']
            )
            unverified_ranges.append(
                {
                    'source': _source_ref(source),
                    'source_range': [source['offset'], source['end']],
                    'observation_status': observation['status'],
                    'range': declared_range,
                    'declared_note_range': (
                        [observation['start'], observation['end']]
                        if observation['end'] is not None
                        else None
                    ),
                    'owner': observation['owner'],
                    'owner_prefix': observation['owner_prefix'],
                    'type_number': observation['type_number'],
                    'reason': observation['reason'],
                    'covered_range': observation['covered_range'],
                    'missing_source_range': observation['missing_source_range'],
                    'missing_file_range': observation['missing_file_range'],
                    'related_record_id': (
                        f"note@{observation['start']:x}-{observation['end']:x}"
                        if observation['end'] is not None
                        else None
                    ),
                    'error': observation['error'],
                }
            )
        if source['error'] is not None:
            unverified_ranges.append(
                {
                    'source': _source_ref(source),
                    'source_range': [source['offset'], source['end']],
                    'observation_status': STATUS_ERROR,
                    'range': [source['offset'], source['end']],
                    'declared_note_range': None,
                    'owner': None,
                    'owner_prefix': None,
                    'type_number': None,
                    'reason': source['error'],
                    'covered_range': None,
                    'missing_source_range': None,
                    'missing_file_range': None,
                    'related_record_id': None,
                    'error': source['error'],
                }
            )

    return {
        'schema_version': 1,
        'diagnostic': 'elf-note-joint',
        'read_only': True,
        'file_size': file_size,
        'sources': sources,
        'records': records,
        'complete_declarations': complete_declarations,
        'build_ids': build_ids,
        'build_id_groups': build_id_groups,
        'partial_coverages': partial_coverages,
        'unverified_ranges': unverified_ranges,
        'conflicts': conflicts,
        'errors': collection_errors,
        'summary': {
            'source_count': len(sources),
            'physical_record_count': len(records),
            'verified_record_count': sum(
                record['status'] == 'verified' for record in records
            ),
            'gnu_build_id_count': len(build_ids),
            'distinct_build_id_count': len(build_id_groups_map),
            'duplicate_build_id_groups': sum(
                group['physical_record_count'] > 1
                for group in build_id_groups
            ),
            'conflicting_build_ids': bool(conflicts),
            'partial_coverage_count': len(partial_coverages),
            'unverified_range_count': len(unverified_ranges),
        },
    }


def diagnose_notes(elffile: ELFFile) -> dict[str, Any]:
    """Return a read-only joint diagnostic for all NOTE sections/segments.

    The report correlates physical note ranges by their exact file offsets.
    It does not deduplicate records merely because their descriptor bytes are
    equal, and it keeps incomplete or malformed declarations as locatable
    evidence.
    """
    stream = elffile.stream
    saved_position = stream.tell()
    try:
        file_size = _stream_length(stream)
        sources, collection_errors = _collect_sources(elffile, file_size)
        for source in sources:
            try:
                _scan_source(elffile, source)
            except Exception as exc:  # keep diagnostics for the other views
                source['error'] = f'{type(exc).__name__}: {exc}'
                source['observations'].append(
                    {
                        **_base_observation(source, int(source['offset'])),
                        'status': STATUS_ERROR,
                        'reason': f'Failed while scanning source: {source["error"]}',
                        'error': source['error'],
                    }
                )
        return _build_report(file_size, sources, collection_errors)
    finally:
        stream.seek(saved_position)


def report_to_json(report: dict[str, Any], indent: int | None = 2) -> str:
    """Serialize a diagnostic report as UTF-8 JSON."""
    return json.dumps(report, ensure_ascii=False, indent=indent)


# Descriptive aliases for callers that prefer the Build-ID-oriented name.
diagnose_build_ids = diagnose_notes
diagnose_note_views = diagnose_notes
joint_note_diagnostic = diagnose_notes
