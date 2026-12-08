"""In-memory representation of kernel tasks and PID namespaces.

These classes intentionally do not touch the Volatility object model.  A
plugin layer is expected to adapt real ``task_struct`` / ``pid_namespace``
objects into them, which keeps the namespace and tree reasoning pure and
unit-testable on hand-built data.
"""

import enum
from typing import Optional


class TaskStatus(enum.Enum):
    """How much we know about a task that participates in a view."""

    NAMED = "named"
    """The task struct was read and its command name is known."""

    NAME_UNCONFIRMED = "name-unconfirmed"
    """The task exists, but the page holding its name was missing."""

    MISSING = "missing"
    """A parent slot pointed here, but no task struct could be read."""


class Namespace:
    """A PID namespace node.

    ``namespace_id`` is the in-kernel identity (the address of the
    ``pid_namespace``), stable for the lifetime of the namespace.  Numeric
    namespace inode numbers are convenient for humans but are not required,
    so they may be left ``None``.
    """

    def __init__(
        self,
        namespace_id: object,
        name: str,
        parent: Optional["Namespace"] = None,
        inode: Optional[int] = None,
    ) -> None:
        self.namespace_id = namespace_id
        self.name = name
        self.parent = parent
        self.inode = inode
        self.children = []
        if parent is not None:
            parent.children.append(self)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Namespace):
            return NotImplemented
        return self.namespace_id == other.namespace_id

    def __hash__(self) -> int:
        return hash(self.namespace_id)

    def __repr__(self) -> str:
        return f"Namespace({self.name!r}, id={self.namespace_id!r})"

    def ancestors(self):
        """Yield this namespace and every namespace above it, root first."""
        chain = []
        current = self
        while current is not None:
            chain.append(current)
            current = current.parent
        for namespace in reversed(chain):
            yield namespace

    def is_ancestor_of(self, other: "Namespace") -> bool:
        """True when this namespace is ``other`` or an ancestor of it."""
        current = other
        while current is not None:
            if current == self:
                return True
            current = current.parent
        return False


class KernelTask:
    """One kernel ``task_struct`` as observed in a single memory sample.

    The ``kernel_addr`` is the task's true identity.  Numeric PIDs are only
    meaningful relative to a namespace, so they are stored per namespace in
    ``namespace_pids`` rather than as a single scalar.  A PID reused by a
    later task gets a fresh ``kernel_addr`` and is therefore never confused
    with the original.
    """

    def __init__(
        self,
        kernel_addr: int,
        name: Optional[str],
        namespace: Namespace,
        parent_addr: Optional[int],
        namespace_pids: Optional[dict] = None,
        *,
        name_confirmed: bool = True,
    ) -> None:
        self.kernel_addr = kernel_addr
        self.name = name
        self.namespace = namespace
        self.parent_addr = parent_addr
        # namespace_id -> numeric pid visible from that namespace
        self.namespace_pids = dict(namespace_pids or {})
        self.name_confirmed = name_confirmed and name is not None
        if name_confirmed and name is not None:
            self.status = TaskStatus.NAMED
        else:
            self.status = TaskStatus.NAME_UNCONFIRMED

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, KernelTask):
            return NotImplemented
        return self.kernel_addr == other.kernel_addr

    def __hash__(self) -> int:
        return hash(self.kernel_addr)

    def __repr__(self) -> str:
        label = self.name if self.name_confirmed else "<name unconfirmed>"
        return f"KernelTask(addr=0x{self.kernel_addr:x}, name={label!r})"

    @property
    def display_name(self) -> str:
        """Human label, clearly marking a task whose name could not be read."""
        if self.name_confirmed:
            return self.name
        return "<name unconfirmed>"

    def pid_in(self, namespace: Namespace):
        """Numeric PID as seen from ``namespace``, or ``None`` if not visible."""
        return self.namespace_pids.get(namespace.namespace_id)


class Classification(enum.Enum):
    """Why a row appears (or is absent) inside a chosen observation view."""

    IN_VIEW = "in-view"
    """Belongs to the selected namespace subtree and renders normally."""

    FOREIGN_VIEW = "foreign-view"
    """A real task that only exists in another namespace subtree."""

    NAME_UNCONFIRMED = "name-unconfirmed"
    """The task is present but its name page was unreadable."""

    ORPHAN = "orphan"
    """No parent task could be confirmed inside this view."""

    HIDDEN_FROM_VIEW = "hidden-from-view"
    """Visible from an outer view but not from the selected inner view."""
