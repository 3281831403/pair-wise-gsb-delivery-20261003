from collections import deque

from bidict import bidict

from socketio import Manager, PubSubManager
from socketio.room_order import (
    APPLIED,
    DUPLICATE,
    NOT_LOCAL_TARGET,
    STALE,
    SUPERSEDED,
)


class WaitingQueue:
    def __init__(self):
        self.messages = deque()

    def push(self, message):
        self.messages.append(message)
        return message

    def drain(self, manager):
        results = []
        while self.messages:
            message = self.messages.popleft()
            if message['method'] == 'enter_room':
                results.append(manager._handle_enter_room(message))
            else:
                results.append(manager._handle_leave_room(message))
        return results

    def __len__(self):
        return len(self.messages)


def make_manager(host_id):
    manager = PubSubManager()
    manager.host_id = host_id
    return manager


def seed_connections(manager, *sids):
    manager.rooms.setdefault('/', {})[None] = bidict(
        {sid: 'eio-' + sid for sid in sids})


def seed_room(manager, namespace, room, *sids):
    manager.rooms.setdefault(namespace, {}).setdefault(room, bidict())
    table = manager.rooms[namespace][room]
    connection_table = manager.rooms[namespace][None]
    for sid in sids:
        table[sid] = connection_table.get(sid, 'eio-' + sid)


def command(method, sid, room, sequence=None, generation=None,
            command_id=None, source=None, host_id='relay', **extra):
    message = {
        'method': method,
        'sid': sid,
        'room': room,
        'namespace': '/',
        'host_id': host_id,
    }
    if sequence is not None:
        message['sequence'] = sequence
    if generation is not None:
        message['generation'] = generation
    if command_id is not None:
        message['command_id'] = command_id
    if source is not None:
        message['source'] = source
    message.update(extra)
    return message


def record_mutations(manager):
    applied = []
    original_enter = manager.basic_enter_room
    original_leave = manager.basic_leave_room

    def enter(sid, namespace, room, eio_sid=None):
        applied.append((sid, 'enter', room))
        return original_enter(sid, namespace, room, eio_sid=eio_sid)

    def leave(sid, namespace, room):
        applied.append((sid, 'leave', room))
        return original_leave(sid, namespace, room)

    manager.basic_enter_room = enter
    manager.basic_leave_room = leave
    return applied


def test_leave_then_stale_enter_and_new_generation():
    executor = make_manager('host-B')
    seed_connections(executor, 'current', 'new')
    seed_room(executor, '/', 'R', 'current')
    applied = record_mutations(executor)
    queue = WaitingQueue()

    queue.push(command(
        'leave_room', 'current', 'R', sequence=2, generation=1,
        command_id='old-leave-2', source='instance-old',
        host_id='relay-1'))
    queue.push(command(
        'enter_room', 'current', 'R', sequence=1, generation=1,
        command_id='old-enter-1', source='instance-old',
        host_id='relay-1'))
    queue.push(command(
        'enter_room', 'new', 'R', sequence=1, generation=2,
        command_id='new-enter-1', source='instance-new',
        host_id='relay-2'))
    queue.push(command(
        'enter_room', 'current', 'S', sequence=1, generation=1,
        command_id='room-s-enter-1', source='instance-old',
        host_id='relay-1'))
    queue.push(command(
        'enter_room', 'new', 'R', sequence=1, generation=2,
        command_id='new-enter-forwarded', source='instance-new',
        host_id='instance-C'))

    results = queue.drain(executor)

    assert executor.room_members('/', 'R') == ['new']
    assert executor.room_members('/', 'S') == ['current']
    assert [item for item in applied if item[2] == 'R'] == [
        ('current', 'leave', 'R'), ('new', 'enter', 'R')]

    assert results[0]['status'] == APPLIED
    assert results[1]['status'] == STALE
    assert results[2]['status'] == APPLIED
    assert results[3]['status'] == APPLIED
    assert results[4]['status'] == DUPLICATE
    assert results[4]['duplicate_of']['source'] == 'instance-new'

    explained = executor.explain_room_command(command_id='new-enter-1')
    assert explained['status'] == APPLIED
    assert explained['source'] == 'instance-new'


def test_same_sequence_in_another_room_is_independent():
    executor = make_manager('host-B')
    seed_connections(executor, 'c')
    queue = WaitingQueue()
    queue.push(command('enter_room', 'c', 'R', sequence=1, generation=1))
    queue.push(command('leave_room', 'c', 'R', sequence=2, generation=1))
    queue.push(command('enter_room', 'c', 'S', sequence=1, generation=1))
    results = queue.drain(executor)

    assert [r['status'] for r in results] == [APPLIED, APPLIED, APPLIED]
    assert executor.room_members('/', 'R') == []
    assert executor.room_members('/', 'S') == ['c']
    assert executor.room_order_frontier('/', 'R', 'c', generation=1) == 2
    assert executor.room_order_frontier('/', 'S', 'c', generation=1) == 1


def test_same_command_id_in_another_room_is_independent():
    executor = make_manager('host-B')
    seed_connections(executor, 'c')
    results = [
        executor._handle_enter_room(command(
            'enter_room', 'c', 'R', sequence=1, generation=1,
            command_id='shared-copy')),
        executor._handle_enter_room(command(
            'enter_room', 'c', 'S', sequence=1, generation=1,
            command_id='shared-copy')),
    ]

    assert [r['status'] for r in results] == [APPLIED, APPLIED]
    assert executor.room_members('/', 'R') == ['c']
    assert executor.room_members('/', 'S') == ['c']


def test_new_generation_rejects_late_old_command():
    executor = make_manager('host-B')
    seed_connections(executor, 'c')
    seed_room(executor, '/', 'R', 'c')
    queue = WaitingQueue()
    queue.push(command('leave_room', 'c', 'R', sequence=2, generation=1))
    queue.push(command('enter_room', 'c', 'R', sequence=1, generation=1))
    queue.push(command('enter_room', 'c', 'R', sequence=1, generation=3))
    queue.push(command(
        'leave_room', 'c', 'R', sequence=5, generation=1,
        command_id='old-gen-late'))
    results = queue.drain(executor)

    assert results[0]['status'] == APPLIED
    assert results[1]['status'] == STALE
    assert results[2]['status'] == APPLIED
    assert results[3]['status'] == SUPERSEDED
    assert executor.room_members('/', 'R') == ['c']


def test_numeric_generation_arriving_out_of_order():
    executor = make_manager('host-B')
    seed_connections(executor, 'c')
    queue = WaitingQueue()
    queue.push(command('enter_room', 'c', 'R', sequence=1, generation=4))
    queue.push(command('leave_room', 'c', 'R', sequence=9, generation=2))
    results = queue.drain(executor)

    assert results[0]['status'] == APPLIED
    assert results[1]['status'] == SUPERSEDED
    assert executor.room_members('/', 'R') == ['c']


def test_invalid_target_has_inspectable_reason():
    executor = make_manager('host-B')
    ghost = command(
        'enter_room', 'ghost', 'R', sequence=1, generation=1,
        command_id='ghost-1')
    result = executor._handle_enter_room(ghost)

    assert result['status'] == NOT_LOCAL_TARGET
    assert result['reason_code'] == 'target_not_local'
    assert executor.room_members('/', 'R') == []
    explained = executor.explain_room_command(message=ghost)
    assert explained['status'] == NOT_LOCAL_TARGET


def test_ordered_public_api_uses_waiting_queue():
    source = make_manager('host-A')
    executor = make_manager('host-B')
    seed_connections(executor, 'new')
    broker = WaitingQueue()
    source._publish = broker.push

    sent = source.enter_ordered_room(
        'new', '/', 'R', sequence=1, generation=2,
        command_id='new-enter', source='instance-new')
    assert sent['sequence'] == 1
    assert sent['generation'] == 2
    assert sent['source'] == 'instance-new'
    assert len(broker) == 1

    result = broker.drain(executor)[0]
    assert result['status'] == APPLIED
    assert executor.room_members('/', 'R') == ['new']
    assert source.room_members('/', 'R') == []

    source.enter_room(
        'new', '/', 'R', sequence=2, generation=2,
        command_id='next-enter', source='instance-new')
    assert len(broker) == 1


def test_legacy_messages_and_single_instance_manager_unchanged():
    manager = make_manager('host-B')
    seed_connections(manager, 'c')
    manager._handle_enter_room({
        'method': 'enter_room', 'sid': 'c', 'namespace': '/', 'room': 'R'})
    assert manager._handle_enter_room({
        'method': 'enter_room', 'sid': 'c', 'namespace': '/',
        'room': 'R'}) is None
    assert manager.room_members('/', 'R') == ['c']

    published = []
    manager._publish = published.append
    manager.enter_room('remote', '/', 'legacy')
    manager.leave_room('remote', '/', 'legacy')
    assert published == [
        {'method': 'enter_room', 'sid': 'remote', 'room': 'legacy',
         'namespace': '/', 'host_id': 'host-B'},
        {'method': 'leave_room', 'sid': 'remote', 'room': 'legacy',
         'namespace': '/', 'host_id': 'host-B'},
    ]

    single = Manager()
    single.rooms['/'] = {None: bidict({'s1': 'eio-s1'})}
    single.enter_room('s1', '/', 'room-x')
    assert 's1' in single.rooms['/']['room-x']
    assert single.get_rooms('s1', '/') == ['room-x']
    single.leave_room('s1', '/', 'room-x')
    assert 'room-x' not in single.rooms['/']
