"""Selective application of JSON Patch operations.

Applies only the operations of a patch whose target ``path`` lies inside
a selected region of the document, leaving everything outside the region
untouched.  This is meant for shipping one section of a larger,
cross-section patch while the rest of the patch is held back.

Operations that read (``copy``, ``move``) or verify (``test``) locations
outside the selected region depend on the state of the document there.
When the full patch updates such a location before it is read, the
selective run can only reproduce the value the full patch would read if
that prerequisite has already been applied to the document.  If it has
not, :func:`apply_selective` raises :class:`SelectivePatchBlocked`
instead of silently copying a different (older) value.

Region matching follows RFC 6901 pointer semantics, exactly as the rest
of this package: a region ``/runtime`` contains ``/runtime`` itself and
everything below it, but not a sibling such as ``/runtime-extra``.

Run ``python selective.py`` for a demo that contrasts full application,
selective application, and the blocked case on a small document.
"""

import copy

from jsonpointer import JsonPointer

from jsonpatch import JsonPatch, JsonPatchException

__all__ = [
    'SelectivePatchBlocked',
    'SelectivePlan',
    'PlannedOp',
    'Read',
    'plan_selective',
    'apply_selective',
]


class SelectivePatchBlocked(JsonPatchException):
    """A selected operation depends on a state outside the selected
    region that the current document does not provide.

    Raised instead of applying the operation with a value that differs
    from the one the full patch would have read.  Applying the
    prerequisite operations (or the whole patch) first unblocks it.
    """


def _parts(pointer_cls, pointer):
    return list(pointer_cls(pointer).parts)


def _is_prefix(prefix, parts):
    return len(prefix) <= len(parts) and parts[:len(prefix)] == prefix


def _op_reads(op):
    """Pointers whose values an operation reads from the document."""
    kind = op['op']
    if kind in ('copy', 'move'):
        return [op['from']]
    if kind == 'test':
        return [op['path']]
    return []


def _op_writes(op):
    """Pointers whose values an operation writes (or removes)."""
    kind = op['op']
    if kind in ('add', 'remove', 'replace', 'test'):
        return [op['path']] if kind != 'test' else []
    if kind == 'copy':
        return [op['path']]
    if kind == 'move':
        return [op['from'], op['path']]
    return []


def _describe_op(index, op):
    target = op.get('path', '')
    if op['op'] in ('copy', 'move'):
        return '#{0} {1} {2} -> {3}'.format(index, op['op'], op['from'], target)
    return '#{0} {1} {2}'.format(index, op['op'], target)


class Read(object):
    """One location an operation reads, with the value and its version.

    ``version`` is ``'original document'`` when no earlier operation of
    the patch wrote to the location, or ``'written by operation #k'``
    naming the last operation that did.
    """

    def __init__(self, pointer, segments, value, version):
        self.pointer = pointer
        self.segments = segments
        self.value = value
        self.version = version

    def __repr__(self):
        return 'Read({0!r}, value={1!r}, version={2!r})'.format(
            self.pointer, self.value, self.version)


class PlannedOp(object):
    """One operation of the patch as seen by a :class:`SelectivePlan`."""

    def __init__(self, index, op, selected, reason=''):
        self.index = index
        self.op = op
        self.selected = selected
        self.reason = reason
        #: Reads this operation performs; filled in when a document is
        #: available for simulation.  Maps pointer to :class:`Read`.
        self.reads = []
        #: Reads that lie outside the selected region.
        self.external_reads = []

    def describe(self):
        return _describe_op(self.index, self.op)


class SelectivePlan(object):
    """A preview of applying only the operations inside one region.

    Attributes:

    - ``selected``: operations whose writes stay inside the region
    - ``skipped``: operations outside the region (not applied)
    - ``violations``: operations that cannot be selected because they
      would write outside the region (a ``move`` from outside)
    - ``dependencies``: external reads of selected operations, each a
      :class:`Read` annotated with the version the full patch would read
    """

    def __init__(self, prefix, prefix_parts, ops):
        self.prefix = prefix
        self.prefix_parts = prefix_parts
        self.ops = ops

    @property
    def selected(self):
        return [op for op in self.ops if op.selected]

    @property
    def skipped(self):
        return [op for op in self.ops
                if not op.selected and op not in self.violations]

    @property
    def violations(self):
        return [op for op in self.ops
                if not op.selected and op.reason.startswith('would write')]

    @property
    def dependencies(self):
        deps = []
        for op in self.selected:
            for read in op.external_reads:
                deps.append((op, read))
        return deps

    def render(self):
        lines = []
        lines.append("selective plan for region '{0}' (segments: {1!r})".format(
            self.prefix, self.prefix_parts))

        lines.append('selected operations (writes stay inside the region):')
        for op in self.selected:
            lines.append('  ' + op.describe())

        if self.skipped:
            lines.append('skipped operations (outside the region, not applied):')
            for op in self.skipped:
                note = ' (guard, not verified)' if op.op['op'] == 'test' else ''
                lines.append('  ' + op.describe() + note)

        if self.violations:
            lines.append('violations (cannot be selected):')
            for op in self.violations:
                lines.append('  {0}: {1}'.format(op.describe(), op.reason))

        if self.dependencies:
            lines.append('external reads (dependencies on other regions):')
            for op, read in self.dependencies:
                lines.append('  {0} reads {1}'.format(op.describe(), read.pointer))
                lines.append('    segments: {0!r}'.format(read.segments))
                if read.version is None:
                    lines.append('    version: unknown (no document given)')
                else:
                    lines.append('    full patch reads: {0!r} ({1})'.format(
                        read.value, read.version))
        return '\n'.join(lines)


def _version_of(parts, writes):
    """Labels the version readable at ``parts`` given earlier writes."""
    version = None
    for write_parts, op_index in writes:
        if _is_prefix(write_parts, parts) or _is_prefix(parts, write_parts):
            version = op_index
    if version is None:
        return 'original document'
    return 'written by operation #{0}'.format(version)


def _simulate(doc, indexed_ops, pointer_cls):
    """Applies ``indexed_ops`` in order to a copy of ``doc``.

    Records, for every read an operation performs, the value and version
    visible at that moment.  Returns ``(result, reads)`` where ``reads``
    maps operation index to a list of :class:`Read`.
    """
    doc = copy.deepcopy(doc)
    writes = []
    reads = {}
    for index, op in indexed_ops:
        for pointer in _op_reads(op):
            parts = _parts(pointer_cls, pointer)
            value = pointer_cls(pointer).get(doc)
            reads.setdefault(index, []).append(
                Read(pointer, parts, copy.deepcopy(value),
                     _version_of(parts, writes)))
        doc = JsonPatch([op], pointer_cls=pointer_cls).apply(doc)
        for pointer in _op_writes(op):
            writes.append((_parts(pointer_cls, pointer), index))
    return doc, reads


def _as_patch(patch, pointer_cls):
    if isinstance(patch, JsonPatch):
        return patch
    return JsonPatch(patch, pointer_cls=pointer_cls)


def plan_selective(patch, prefix, doc=None, pointer_cls=JsonPointer):
    """Builds a :class:`SelectivePlan` for applying only the operations
    of ``patch`` whose ``path`` lies inside the region ``prefix``.

    When ``doc`` is given, the full patch is simulated on a copy of it
    so every external read is annotated with the value and version the
    full patch would read.  The document itself is never modified.
    """
    patch = _as_patch(patch, pointer_cls)
    prefix_parts = _parts(pointer_cls, prefix)

    ops = []
    for index, op in enumerate(patch.patch):
        path_parts = _parts(pointer_cls, op['path'])
        if not _is_prefix(prefix_parts, path_parts):
            ops.append(PlannedOp(index, op, False, reason='outside region'))
            continue
        outside_writes = [
            pointer for pointer in _op_writes(op)
            if not _is_prefix(prefix_parts, _parts(pointer_cls, pointer))
        ]
        if outside_writes:
            ops.append(PlannedOp(
                index, op, False,
                reason='would write outside the region at {0}'.format(
                    ', '.join(outside_writes))))
            continue
        ops.append(PlannedOp(index, op, True))

    plan = SelectivePlan(prefix, prefix_parts, ops)

    for planned in plan.selected:
        for pointer in _op_reads(planned.op):
            parts = _parts(pointer_cls, pointer)
            read = Read(pointer, parts, None, None)
            planned.reads.append(read)
            if not _is_prefix(prefix_parts, parts):
                planned.external_reads.append(read)

    if doc is not None:
        _, full_reads = _simulate(
            doc, list(enumerate(patch.patch)), pointer_cls)
        for planned in plan.selected:
            full = full_reads.get(planned.index, [])
            for read, full_read in zip(planned.reads, full):
                read.value = full_read.value
                read.version = full_read.version

    return plan


def apply_selective(doc, patch, prefix, in_place=False,
                    pointer_cls=JsonPointer):
    """Applies only the operations of ``patch`` inside region ``prefix``.

    Every read a selected operation performs is checked against the
    value the full patch would read at that point.  If a read depends on
    a location outside the region whose expected update has not been
    applied to ``doc`` yet, :class:`SelectivePatchBlocked` is raised and
    nothing is written.  Returns the patched document; like
    :meth:`JsonPatch.apply`, the return value must be used even with
    ``in_place=True``.
    """
    patch = _as_patch(patch, pointer_cls)
    plan = plan_selective(patch, prefix, doc=doc, pointer_cls=pointer_cls)

    if plan.violations:
        violation = plan.violations[0]
        raise SelectivePatchBlocked(
            'operation {0} {1}; selective application only writes inside '
            "region '{2}'".format(
                violation.describe(), violation.reason, prefix),
            op=violation.op)

    selected = [(planned.index, planned.op) for planned in plan.selected]
    _, selective_reads = _simulate(doc, selected, pointer_cls)

    for planned in plan.selected:
        full_by_pointer = {read.pointer: read for read in planned.reads}
        for read in selective_reads.get(planned.index, []):
            expected = full_by_pointer[read.pointer]
            if read.value == expected.value:
                continue
            raise SelectivePatchBlocked(
                'operation {0} reads {1} (segments: {2!r}), which the '
                'full patch would read as {3!r} ({4}), but the current '
                'document holds {5!r}; apply the prerequisite operations '
                "outside region '{6}' first, or apply the whole patch"
                .format(planned.describe(), read.pointer, read.segments,
                        expected.value, expected.version, read.value,
                        prefix),
                op=planned.op)

    selected_ops = [op for _, op in selected]
    return JsonPatch(selected_ops, pointer_cls=pointer_cls).apply(
        doc, in_place=in_place)


def main():
    """Contrasts full and selective application on a small document."""
    import json

    doc = {
        'profiles': {'main': {'replicas': 1}},
        'runtime': {'replicas': 1, 'mode': 'a'},
        'runtime-extra': {'debug': False},
        'config': {'a/b~c': {'weight': 7}},
    }
    # The cross-section patch: update profiles/main first, copy the
    # updated value into runtime, also touch runtime-extra, and copy a
    # weight out of a config section whose name contains '/' and '~'.
    patch = [
        {'op': 'replace', 'path': '/profiles/main/replicas', 'value': 3},
        {'op': 'test', 'path': '/profiles/main/replicas', 'value': 3},
        {'op': 'copy', 'from': '/profiles/main/replicas',
         'path': '/runtime/replicas'},
        {'op': 'replace', 'path': '/runtime-extra/debug', 'value': True},
        {'op': 'copy', 'from': '/config/a~1b~0c/weight',
         'path': '/runtime/weight'},
    ]

    plan = plan_selective(patch, '/runtime', doc=doc)
    print(plan.render())
    print()

    full = JsonPatch(patch).apply(doc)
    print('full application:')
    print(json.dumps(full, indent=2, sort_keys=True))
    print()

    try:
        apply_selective(doc, patch, '/runtime')
    except SelectivePatchBlocked as ex:
        print('selective application on the original document is blocked:')
        print('  {0}'.format(ex))
        print()

    # The prerequisite outside the region applied first: profiles/main
    # already holds the value the full patch would read.
    ready = JsonPatch(patch[:2]).apply(doc)
    selective = apply_selective(ready, patch, '/runtime')
    print('selective application once the prerequisite is satisfied:')
    print(json.dumps(selective, indent=2, sort_keys=True))
    print()
    print('runtime section matches the full application: {0}'.format(
        selective['runtime'] == full['runtime']))
    print('runtime-extra left untouched: {0}'.format(
        selective['runtime-extra'] == doc['runtime-extra']))


if __name__ == '__main__':
    main()
