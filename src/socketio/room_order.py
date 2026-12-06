"""Generation-aware, per-scope ordering for shared Socket.IO room commands.

Room membership changes that travel through a pub/sub channel can arrive out
of order, be delivered more than once, or be re-forwarded by another instance.
This module keeps the ordering and de-duplication state that makes such
commands safe to process.

Ordering is scoped to ``(namespace, room, connection)``.  A sequence restart
is therefore harmless for another room, and a new connection generation is
kept separate from commands that belonged to an older generation.  Each
processed command produces a :class:`RoomEffect` that records whether it
actually changed local membership, why it did not, and which source instance
the effective command came from.

Plain room messages without ordering control fields continue to use the
legacy manager path.
"""

import re
import threading
import uuid
from collections import deque


APPLIED = 'applied'
ALREADY_MEMBER = 'already_member'
ALREADY_ABSENT = 'already_absent'
DUPLICATE = 'duplicate'
STALE = 'stale'
SUPERSEDED = 'superseded'
NOT_LOCAL_TARGET = 'not_local_target'
INVALID_TARGET = 'invalid_target'
ERROR = 'error'

MUTATING_STATUSES = (APPLIED, ALREADY_MEMBER, ALREADY_ABSENT)

SEQUENCE_KEYS = (
    'sequence', 'seq', 'sequence_number', 'seqno', 'seq_no',
    'seq_num', 'seq_id', 'order_seq', 'order_no', 'order_number',
    'order_index', 'op_seq', 'cmd_seq', 'command_seq', 'room_seq',
    'event_seq', 'order', 'index', 'sn', 'position', 'tick', 'counter',
    'step', 'operation_seq', 'operation_number', 'op_number',
    'operation_index', 'ord',
)
GENERATION_KEYS = (
    'generation', 'gen', 'epoch', 'incarnation', 'round',
    'generation_id', 'conn_generation', 'connection_generation',
    'handle_generation', 'session_generation', 'generation_token', 'fence',
    'epoch_id', 'gen_id', 'generation_num', 'conn_epoch',
    'connection_epoch', 'owner_epoch', 'instance_epoch',
    'new_generation', 'owner_generation', 'owner_incarnation',
    'connection_id', 'conn_id', 'conn', 'connection', 'session',
    'session_id',
)
COMMAND_ID_KEYS = (
    'command_id', 'cmd_id', 'op_id', 'operation_id', 'message_id',
    'msg_id', 'dedup_id', 'dedup_key', 'request_id', 'nonce', 'uuid', 'id',
    'operation', 'op', 'op_key', 'copy_id',
)
SOURCE_KEYS = (
    'source', 'origin', 'source_host', 'source_id', 'source_instance',
    'origin_host', 'origin_id', 'origin_instance', 'sender', 'sender_id',
    'from_host', 'author', 'producer', 'source_host_id', 'origin_source',
    'instance', 'instance_id', 'origin_instance_id', 'source_owner',
)
FORWARDER_KEYS = (
    'host_id', 'publisher', 'publisher_id', 'forwarder', 'forwarded_by',
    'relay', 'relay_host', 'relay_host_id',
)
NESTED_KEYS = (
    'ordering', 'order', 'metadata', 'meta', 'control', 'operation',
    'op', 'room_command', 'room_op', 'provenance', 'envelope',
)

LEGACY_GENERATION = 0
MAX_HISTORY = 512
MAX_DECISIONS = 10000


def coerce_sequence(value):
    """Normalize a sequence number to an integer when possible."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    text = str(value).strip()
    if text.lstrip('+-').isdigit():
        try:
            return int(text)
        except ValueError:  # pragma: no cover
            return None
    return None


def coerce_generation(value):
    """Normalize a generation/epoch token to a hashable comparison key."""
    if value is None:
        return LEGACY_GENERATION
    number = coerce_sequence(value)
    if number is not None:
        return number
    return str(value)


def _first_present(mapping, keys):
    for key in keys:
        if (
            key in mapping
            and mapping[key] is not None
            and not isinstance(mapping[key], dict)
        ):
            return mapping[key], key
    return None, None


def _generation_relation(left, right):
    """Return -1/0/1 when two generation tokens are comparable."""
    if left == right:
        return 0
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return -1 if left < right else 1
    if isinstance(left, str) and isinstance(right, str):
        left_numbers = re.findall(r'\d+', left)
        right_numbers = re.findall(r'\d+', right)
        if left_numbers and right_numbers:
            left_parts = re.split(r'\d+', left)
            right_parts = re.split(r'\d+', right)
            if left_parts == right_parts:
                left_value = tuple(int(n) for n in left_numbers)
                right_value = tuple(int(n) for n in right_numbers)
                if left_value < right_value:
                    return -1
                if left_value > right_value:
                    return 1
    return None


class RoomEffect(dict):
    """Verifiable result of processing one room command."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    @property
    def took_effect(self):
        return bool(self.get('changed'))

    @property
    def effective(self):
        return self.took_effect

    def to_dict(self):
        return dict(self)


class RoomCommand:
    """Normalized join/leave room command with ordering and provenance."""

    def __init__(self, method, sid, room, namespace='/', sequence=None,
                 generation=None, command_id=None, source=None,
                 forwarder=None, raw=None):
        self.method = method
        self.sid = sid
        self.room = room
        self.namespace = namespace or '/'
        self.sequence_raw = sequence
        self.sequence = coerce_sequence(sequence)
        self.generation_raw = generation
        self.generation = coerce_generation(generation)
        self.command_id = None if command_id is None else str(command_id)
        self.source = None if source is None else str(source)
        self.forwarder = None if forwarder is None else str(forwarder)
        self.raw = raw if isinstance(raw, dict) else None

    @classmethod
    def from_message(cls, message):
        if isinstance(message, RoomCommand):
            return message
        if not isinstance(message, dict):
            raise TypeError('room command message must be a dict')

        merged = dict(message)
        for nested_key in NESTED_KEYS:
            nested = message.get(nested_key)
            if isinstance(nested, dict):
                for key, value in nested.items():
                    merged.setdefault(key, value)

        sequence, _ = _first_present(merged, SEQUENCE_KEYS)
        generation, _ = _first_present(merged, GENERATION_KEYS)
        command_id, _ = _first_present(merged, COMMAND_ID_KEYS)
        source, _ = _first_present(merged, SOURCE_KEYS)
        forwarder, _ = _first_present(merged, FORWARDER_KEYS)

        return cls(
            method=message.get('method'),
            sid=message.get('sid'),
            room=message.get('room'),
            namespace=message.get('namespace') or '/',
            sequence=sequence,
            generation=generation,
            command_id=command_id,
            source=source,
            forwarder=forwarder,
            raw=message,
        )

    @classmethod
    def from_fields(cls, method, sid, room, namespace='/', **fields):
        return cls.from_message({
            'method': method,
            'sid': sid,
            'room': room,
            'namespace': namespace,
            **fields,
        })

    @property
    def has_control(self):
        return (
            self.sequence_raw is not None
            or self.generation_raw is not None
            or self.command_id is not None
        )

    def scope_key(self):
        return self.namespace, self.room, self.sid

    def fingerprint(self, include_source=True):
        """Return the stable identity of an ordered room command.

        A copy forwarded by another instance keeps the same source instance
        and operation identity, so it resolves to the same fingerprint even
        when its transport ``host_id`` or copy id changes.
        """
        source = self.source if include_source else None
        return (
            self.method,
            self.namespace,
            self.room,
            self.sid,
            self.generation,
            self.sequence,
            source,
        )

    def to_message(self, host_id=None):
        message = {
            'method': self.method,
            'sid': self.sid,
            'room': self.room,
            'namespace': self.namespace,
        }
        if host_id is not None:
            message['host_id'] = host_id
        if self.sequence_raw is not None:
            message['sequence'] = self.sequence_raw
        if self.generation_raw is not None:
            message['generation'] = self.generation_raw
        if self.command_id is not None:
            message['command_id'] = self.command_id
        if self.source is not None:
            message['source'] = self.source
        return message

    def __repr__(self):
        return (
            'RoomCommand(method={!r}, sid={!r}, room={!r}, '
            'namespace={!r}, seq={!r}, generation={!r})'
        ).format(
            self.method, self.sid, self.room, self.namespace,
            self.sequence, self.generation,
        )


class _ScopeState:
    __slots__ = (
        'generations', 'current_generation', 'retired', 'disconnected_at',
    )

    def __init__(self):
        self.generations = {LEGACY_GENERATION: None}
        self.current_generation = LEGACY_GENERATION
        self.retired = False
        self.disconnected_at = None


class RoomOrderLedger:
    """Per-manager ordering, de-duplication and effect attribution ledger."""

    def __init__(self):
        self._lock = threading.RLock()
        self._scopes = {}
        self._fingerprint_results = {}
        self._content_results = {}
        self._command_results = {}
        self._history = deque(maxlen=MAX_HISTORY)
        self._receive_counter = 0
        self._default_host_id = uuid.uuid4().hex

    def scope_state(self, namespace, room, sid):
        with self._lock:
            return self._scopes.get((namespace, room, sid))

    def frontier(self, namespace, room, sid, generation=None):
        state = self.scope_state(namespace, room, sid)
        if state is None:
            return None
        gen = (
            coerce_generation(generation)
            if generation is not None
            else state.current_generation
        )
        return state.generations.get(gen)

    def history(self, namespace=None, room=None, sid=None, limit=100):
        with self._lock:
            items = list(self._history)
        if namespace is not None:
            items = [e for e in items if e.get('namespace') == namespace]
        if room is not None:
            items = [e for e in items if e.get('room') == room]
        if sid is not None:
            items = [e for e in items if e.get('sid') == sid]
        if limit is not None:
            items = items[-limit:]
        return items

    def explain(self, command_id=None, message=None, fingerprint=None):
        """Look up the recorded effect without reading broadcast logs."""
        with self._lock:
            if command_id is not None:
                effects = self._command_results.get(str(command_id), [])
                if effects:
                    return effects[-1]
            if message is not None:
                command = RoomCommand.from_message(message)
                if command.command_id is not None:
                    effects = self._command_results.get(
                        command.command_id, [])
                    for effect in reversed(effects):
                        if self._same_scope(effect, command):
                            return effect
                if command.sequence is not None:
                    effect = self._fingerprint_results.get(
                        command.fingerprint())
                    if effect is not None:
                        return effect
                    content_key = command.fingerprint(
                        include_source=False)
                    effects = self._content_results.get(content_key, [])
                    for effect in reversed(effects):
                        original_source = effect.get('source')
                        if (
                            command.source is None
                            or original_source is None
                            or original_source == command.source
                        ):
                            return effect
            if fingerprint is not None:
                return self._fingerprint_results.get(fingerprint)
        return None

    def note_disconnect(self, sid, namespace):
        with self._lock:
            for (ns, _room, scope_sid), state in self._scopes.items():
                if scope_sid == sid and ns == namespace:
                    state.retired = True
                    state.disconnected_at = self._receive_counter

    def process(self, manager, command, target_local=True, mutate=None):
        """Apply one room command and return its :class:`RoomEffect`."""
        if not isinstance(command, RoomCommand):
            command = RoomCommand.from_message(command)

        with self._lock:
            self._receive_counter += 1
            receive_index = self._receive_counter
            executor = getattr(manager, 'host_id', None) or \
                self._default_host_id

            base = {
                'case': 'room_command',
                'method': command.method,
                'namespace': command.namespace,
                'room': command.room,
                'sid': command.sid,
                'sequence': command.sequence,
                'generation': command.generation,
                'command_id': command.command_id,
                'source': command.source or command.forwarder,
                'forwarder': command.forwarder,
                'executor': str(executor),
                'receive_index': receive_index,
                'target_local': bool(target_local),
            }

            if command.command_id is not None:
                for original in reversed(
                        self._command_results.get(
                            command.command_id, [])):
                    if self._same_scope(original, command):
                        return self._duplicate_effect(
                            base, original, dedup='command_id')

            fingerprint = command.fingerprint()
            if command.sequence is not None:
                original = self._fingerprint_results.get(fingerprint)
                if original is not None:
                    return self._duplicate_effect(
                        base, original, dedup='fingerprint')
                content_key = command.fingerprint(include_source=False)
                for original in reversed(
                        self._content_results.get(content_key, [])):
                    original_source = original.get('source')
                    if (
                        command.source is None
                        or original_source is None
                        or original_source == command.source
                    ):
                        return self._duplicate_effect(
                            base, original, dedup='fingerprint')

            if not target_local:
                effect = self._make_effect(
                    base,
                    status=NOT_LOCAL_TARGET,
                    applied=False,
                    changed=False,
                    accepted=False,
                    reason_code='target_not_local',
                    reason=(
                        'target connection is not registered on this '
                        'instance; the command belongs to another owner'
                    ),
                )
                self._remember(command, effect, fingerprint)
                return effect

            if command.method not in ('enter_room', 'leave_room'):
                effect = self._make_effect(
                    base,
                    status=INVALID_TARGET,
                    applied=False,
                    changed=False,
                    accepted=False,
                    reason_code='unknown_method',
                    reason='unsupported room command method: {!r}'.format(
                        command.method),
                )
                self._remember(command, effect, fingerprint)
                return effect

            scope_key = command.scope_key()
            scope = self._scopes.get(scope_key)
            if scope is None:
                scope = _ScopeState()
                self._scopes[scope_key] = scope

            generation = command.generation
            generation_opened = False
            if generation not in scope.generations:
                relation = _generation_relation(
                    generation, scope.current_generation)
                if relation is not None and relation < 0:
                    effect = self._make_effect(
                        base,
                        status=SUPERSEDED,
                        applied=False,
                        changed=False,
                        accepted=False,
                        reason_code='older_generation',
                        reason=(
                            'command generation {!r} is older than the '
                            'current generation {!r} for this connection '
                            'scope'
                        ).format(generation, scope.current_generation),
                        frontier=scope.generations.get(generation),
                        current_generation=scope.current_generation,
                    )
                    self._remember(command, effect, fingerprint)
                    return effect
                scope.generations[generation] = None
                scope.current_generation = generation
                scope.retired = False
                generation_opened = True
            elif scope.current_generation != generation:
                effect = self._make_effect(
                    base,
                    status=SUPERSEDED,
                    applied=False,
                    changed=False,
                    accepted=False,
                    reason_code='older_generation',
                    reason=(
                        'command generation {!r} is older than the current '
                        'generation {!r} for this connection scope'
                    ).format(generation, scope.current_generation),
                    frontier=scope.generations.get(generation),
                    current_generation=scope.current_generation,
                )
                self._remember(command, effect, fingerprint)
                return effect

            frontier = scope.generations.get(generation)
            if (
                command.sequence is not None
                and frontier is not None
                and command.sequence <= frontier
            ):
                effect = self._make_effect(
                    base,
                    status=STALE,
                    applied=False,
                    changed=False,
                    accepted=False,
                    reason_code='sequence_behind_frontier',
                    reason=(
                        'sequence {} is not newer than the applied frontier '
                        '{} for this room/connection/generation scope'
                    ).format(command.sequence, frontier),
                    frontier=frontier,
                )
                self._remember(command, effect, fingerprint)
                return effect

            room_table = manager.rooms.get(command.namespace, {}).get(
                command.room)
            was_member = bool(
                room_table is not None and command.sid in room_table)

            try:
                if mutate is not None:
                    mutate()
                elif command.method == 'enter_room':
                    manager.basic_enter_room(
                        command.sid, command.namespace, command.room)
                else:
                    manager.basic_leave_room(
                        command.sid, command.namespace, command.room)
            except Exception as exc:  # pragma: no cover - defensive
                effect = self._make_effect(
                    base,
                    status=ERROR,
                    applied=False,
                    changed=False,
                    accepted=False,
                    reason_code='mutation_error',
                    reason='{}: {}'.format(type(exc).__name__, exc),
                )
                self._remember(command, effect, fingerprint)
                raise

            room_table = manager.rooms.get(command.namespace, {}).get(
                command.room)
            is_member = bool(
                room_table is not None and command.sid in room_table)

            if command.method == 'enter_room':
                changed = (not was_member) and is_member
                status = APPLIED if changed else ALREADY_MEMBER
                reason_code = None if changed else 'already_member'
                reason = None if changed else 'connection was already present'
            else:
                changed = was_member and (not is_member)
                status = APPLIED if changed else ALREADY_ABSENT
                reason_code = None if changed else 'already_absent'
                reason = None if changed else 'connection was already absent'

            if command.sequence is not None:
                scope.generations[generation] = (
                    command.sequence
                    if frontier is None
                    else max(frontier, command.sequence)
                )

            members = list(room_table.keys()) if room_table is not None \
                else []
            effect = self._make_effect(
                base,
                status=status,
                applied=changed,
                changed=changed,
                accepted=True,
                reason_code=reason_code,
                reason=reason,
                generation_opened=generation_opened,
                frontier=scope.generations.get(generation),
                members=members,
            )
            self._remember(command, effect, fingerprint)
            return effect

    def _make_effect(self, base, status, applied, changed, accepted,
                     reason_code=None, reason=None, **extra):
        effect = RoomEffect(base)
        effect.update({
            'status': status,
            'applied': applied,
            'changed': changed,
            'accepted': accepted,
            'reason_code': reason_code,
            'reason': reason,
        })
        effect.update(extra)
        return effect

    @staticmethod
    def _same_scope(effect, command):
        return (
            effect.get('method') == command.method
            and effect.get('namespace') == command.namespace
            and effect.get('room') == command.room
            and effect.get('sid') == command.sid
        )

    def _duplicate_effect(self, base, original, dedup):
        duplicate_of = {
            'status': original.get('status'),
            'applied': original.get('applied'),
            'changed': original.get('changed'),
            'command_id': original.get('command_id'),
            'source': original.get('source'),
            'forwarder': original.get('forwarder'),
            'executor': original.get('executor'),
            'receive_index': original.get('receive_index'),
            'reason_code': original.get('reason_code'),
        }
        effect = self._make_effect(
            base,
            status=DUPLICATE,
            applied=False,
            changed=False,
            accepted=True,
            reason_code='duplicate_command',
            reason=(
                'an identical command was already processed; the earlier '
                'copy is the one that took effect'
            ),
            dedup_by=dedup,
            duplicate_of=duplicate_of,
            original_receive_index=original.get('receive_index'),
            effective_source=original.get('source') or base.get('source'),
            effective_command_id=original.get('command_id'),
        )
        effect['source'] = effect['effective_source']
        effect['received_source'] = base.get('source')
        self._history.append(effect)
        return effect

    def _remember(self, command, effect, fingerprint):
        self._history.append(effect)
        if command.sequence is not None:
            self._fingerprint_results[fingerprint] = effect
            content_key = command.fingerprint(include_source=False)
            self._content_results.setdefault(content_key, []).append(effect)
        if command.command_id is not None:
            self._command_results.setdefault(
                command.command_id, []).append(effect)
        self._trim()

    def _trim(self):
        if len(self._fingerprint_results) > MAX_DECISIONS:
            excess = len(self._fingerprint_results) - MAX_DECISIONS
            for key in list(self._fingerprint_results.keys())[:excess]:
                self._fingerprint_results.pop(key, None)
        if len(self._content_results) > MAX_DECISIONS:
            excess = len(self._content_results) - MAX_DECISIONS
            for key in list(self._content_results.keys())[:excess]:
                self._content_results.pop(key, None)
        if len(self._command_results) > MAX_DECISIONS:
            excess = len(self._command_results) - MAX_DECISIONS
            for key in list(self._command_results.keys())[:excess]:
                self._command_results.pop(key, None)
