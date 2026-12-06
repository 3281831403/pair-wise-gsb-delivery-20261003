import itertools
import logging
import json

from bidict import bidict, ValueDuplicationError

from .room_order import RoomCommand, RoomOrderLedger

default_logger = logging.getLogger('socketio')


class BaseManager:
    def __init__(self):
        self.logger = None
        self.server = None
        self.rooms = {}  # self.rooms[namespace][room][sio_sid] = eio_sid
        self.eio_to_sid = {}
        self.callbacks = {}
        self.pending_connect = {}
        self.pending_disconnect = {}
        self.json = json
        # Ordering/deduplication is opt-in through room-command control
        # fields.  Plain single-instance room operations keep their legacy
        # direct path and payload shape.
        self.room_ledger = RoomOrderLedger()

    def set_server(self, server):
        self.server = server
        self.json = self.server.packet_class.json  # use the global JSON module

    def initialize(self):
        """Invoked before the first request is received. Subclasses can add
        their initialization code here.
        """
        pass

    def get_namespaces(self):
        """Return an iterable with the active namespace names."""
        return self.rooms.keys()

    def get_participants(self, namespace, room):
        """Return an iterable with the active participants in a room.

        Note that in a multi-server scenario this method only returns the
        participants connect to the server in which the method is called. There
        is currently no functionality to assemble a complete list of users
        across multiple servers.
        """
        ns = self.rooms.get(namespace, {})
        if hasattr(room, '__len__') and not isinstance(room, str):
            participants = ns[room[0]]._fwdm.copy() if room[0] in ns else {}
            for r in room[1:]:
                participants.update(ns[r]._fwdm if r in ns else {})
        else:
            participants = ns[room]._fwdm.copy() if room in ns else {}
        yield from participants.items()

    def pre_connect(self, eio_sid, namespace):
        """Register a client connection to a namespace.

        The client is initially marked as pre-connected and later updated to
        fully connected once it passes authentication in the connect handler.
        """
        sid = self.server.eio.generate_id()
        try:
            self.basic_enter_room(sid, namespace, None, eio_sid=eio_sid)
        except ValueDuplicationError:
            # already connected
            return None
        self.basic_enter_room(sid, namespace, sid, eio_sid=eio_sid)
        if namespace not in self.pending_connect:  # pragma: no branch
            self.pending_connect[namespace] = []
        self.pending_connect[namespace].append(sid)
        return sid

    def connect(self, sid, namespace):
        """Register a connected client as fully connected.

        This marks the client as having passed authentication.
        """
        if not self.is_pre_connected(sid, namespace):
            # the client has not been pre-connected, this is a complete
            # connection attempt, and sid is actually eio_sid
            sid = self.pre_connect(sid, namespace)
        if namespace in self.pending_connect and \
                sid in self.pending_connect[namespace]:  # pragma: no branch
            self.pending_connect[namespace].remove(sid)
            if len(self.pending_connect[namespace]) == 0:  # pragma: no branch
                del self.pending_connect[namespace]
        return sid

    def is_pre_connected(self, sid, namespace):
        if namespace not in self.pending_connect or \
                sid not in self.pending_connect[namespace]:
            return False
        try:
            return self.rooms[namespace][None][sid] is not None
        except KeyError:  # pragma: no cover
            pass
        return False  # pragma: no cover

    def is_connected(self, sid, namespace):
        if (
            namespace in self.pending_connect
            and sid in self.pending_connect[namespace]
        ) or (
            namespace in self.pending_disconnect
            and sid in self.pending_disconnect[namespace]
        ):
            # the client is in the process of connecting or disconnecting
            return False
        try:
            return self.rooms[namespace][None][sid] is not None
        except KeyError:
            pass
        return False

    def sid_from_eio_sid(self, eio_sid, namespace):
        try:
            return self.rooms[namespace][None]._invm[eio_sid]
        except KeyError:
            pass

    def eio_sid_from_sid(self, sid, namespace):
        if namespace in self.rooms:
            return self.rooms[namespace][None].get(sid)

    def pre_disconnect(self, sid, namespace):
        """Put the client in the to-be-disconnected list.

        This allows the client data structures to be present while the
        disconnect handler is invoked, but still recognize the fact that the
        client is soon going away.
        """
        if namespace not in self.pending_disconnect:
            self.pending_disconnect[namespace] = []
        self.pending_disconnect[namespace].append(sid)
        return self.rooms[namespace][None].get(sid)

    def basic_disconnect(self, sid, namespace, **kwargs):
        if namespace not in self.rooms:
            return
        rooms = []
        for room_name, room in self.rooms[namespace].copy().items():
            if sid in room:
                rooms.append(room_name)
        for room in rooms:
            self.basic_leave_room(sid, namespace, room)
        if sid in self.callbacks:
            del self.callbacks[sid]
        if namespace in self.pending_connect and \
                sid in self.pending_connect[namespace]:
            self.pending_connect[namespace].remove(sid)
            if len(self.pending_connect[namespace]) == 0:  # pragma: no branch
                del self.pending_connect[namespace]
        if namespace in self.pending_disconnect and \
                sid in self.pending_disconnect[namespace]:
            self.pending_disconnect[namespace].remove(sid)
            if len(self.pending_disconnect[namespace]) == 0:
                del self.pending_disconnect[namespace]
        self.room_ledger.note_disconnect(sid, namespace)

    def is_sid_room(self, namespace, room):
        return room in self.rooms.get(namespace, {}).get(None, {})

    def basic_enter_room(self, sid, namespace, room, eio_sid=None):
        if eio_sid is None and namespace not in self.rooms:
            raise ValueError('sid is not connected to requested namespace')
        if sid != room and self.is_sid_room(namespace, room):
            raise ValueError('cannot enter a sid room')
        if namespace not in self.rooms:
            self.rooms[namespace] = {}
        if room not in self.rooms[namespace]:
            self.rooms[namespace][room] = bidict()
        if eio_sid is None:
            eio_sid = self.rooms[namespace][None][sid]
        self.rooms[namespace][room][sid] = eio_sid

    def basic_leave_room(self, sid, namespace, room):
        try:
            del self.rooms[namespace][room][sid]
            if len(self.rooms[namespace][room]) == 0:
                del self.rooms[namespace][room]
                if len(self.rooms[namespace]) == 0:
                    del self.rooms[namespace]
        except KeyError:
            pass

    def basic_close_room(self, room, namespace):
        if self.is_sid_room(namespace, room):
            raise ValueError('cannot close a sid room')
        try:
            for sid, _ in self.get_participants(namespace, room):
                self.basic_leave_room(sid, namespace, room)
        except KeyError:  # pragma: no cover
            pass

    def get_rooms(self, sid, namespace):
        """Return the rooms a client is in."""
        r = []
        try:
            for room_name, room in self.rooms[namespace].items():
                if room_name is not None and sid in room:
                    r.append(room_name)
        except KeyError:
            pass
        return r

    def _generate_ack_id(self, sid, callback):
        """Generate a unique identifier for an ACK packet."""
        if sid not in self.callbacks:
            self.callbacks[sid] = {0: itertools.count(1)}
        id = next(self.callbacks[sid][0])
        self.callbacks[sid][id] = callback
        return id

    def _get_logger(self):
        """Get the appropriate logger

        Prevents uninitialized servers in write-only mode from failing.
        """

        if self.logger:
            return self.logger
        elif self.server:
            return self.server.logger
        else:
            return default_logger

    def process_room_command(self, message=None, command=None,
                             target_local=True, mutate=None, **fields):
        """Process one generation-aware room join/leave command.

        A message may be supplied as a dictionary or as a
        :class:`~socketio.room_order.RoomCommand`.  The return value is a
        :class:`~socketio.room_order.RoomEffect` explaining whether local
        room membership actually changed, why a stale/duplicate command was
        ignored, and the source instance that produced the effective copy.
        """
        if command is None:
            if message is not None:
                command = RoomCommand.from_message(message)
            else:
                command = RoomCommand.from_fields(**fields)
        return self.room_ledger.process(
            self, command, target_local=target_local, mutate=mutate)

    apply_room_command = process_room_command
    handle_room_command = process_room_command

    def room_members(self, namespace='/', room=None):
        """Return sids actually present in local room tables.

        This reads the manager's own state and never infers membership from
        broadcast traffic.  In a multi-instance deployment the result only
        covers connections owned by this manager.
        """
        namespace_rooms = self.rooms.get(namespace, {})
        if room is not None:
            room_table = namespace_rooms.get(room)
            return list(room_table.keys()) if room_table is not None else []
        return {
            name: list(table.keys())
            for name, table in namespace_rooms.items()
            if name is not None
        }

    get_room_members = room_members

    def explain_room_command(self, command_id=None, message=None,
                             fingerprint=None):
        """Return the recorded reason/result for a room command."""
        return self.room_ledger.explain(
            command_id=command_id, message=message, fingerprint=fingerprint)

    def room_command_history(self, namespace=None, room=None, sid=None,
                             limit=100):
        """Return recent room-command effects, newest last."""
        return self.room_ledger.history(
            namespace=namespace, room=room, sid=sid, limit=limit)

    def room_order_frontier(self, namespace, room, sid, generation=None):
        """Return the latest accepted sequence for one room scope."""
        return self.room_ledger.frontier(
            namespace, room, sid, generation=generation)
