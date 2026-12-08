"""Build and classify process trees for a chosen PID-namespace view."""

from typing import Dict, Iterable, List, Optional

from volatility3.framework.symbols.linux.pidns.model import (
    Classification,
    KernelTask,
    Namespace,
    TaskStatus,
)


class MissingTask:
    """A parent slot whose ``task_struct`` page was unreadable.

    This is distinct from "no parent": the pointer existed, we just cannot
    resolve it.  It must never be reported as corruption or as a real task.
    """

    def __init__(self, kernel_addr: int) -> None:
        self.kernel_addr = kernel_addr
        self.status = TaskStatus.MISSING

    def __repr__(self) -> str:
        return f"MissingTask(addr=0x{self.kernel_addr:x})"


class TreeNode:
    """One node of a rendered process tree."""

    def __init__(self, task: Optional[KernelTask], depth: int = 0) -> None:
        self.task = task
        self.depth = depth
        self.children: List["TreeNode"] = []

    @property
    def is_missing(self) -> bool:
        return self.task is None or isinstance(self.task, MissingTask)

    def walk(self):
        """Pre-order traversal preserving insertion order."""
        yield self
        for child in self.children:
            yield from child.walk()


class MemorySample:
    """Everything recovered from one memory image.

    ``sequence`` records the real acquisition order; two samples with the same
    numeric PID are not the same task unless their ``kernel_addr`` match.
    """

    def __init__(
        self,
        sample_id: str,
        sequence: int,
        tasks: Iterable[KernelTask],
        missing_addrs: Optional[Iterable[int]] = None,
    ) -> None:
        self.sample_id = sample_id
        self.sequence = sequence
        self.tasks: Dict[int, KernelTask] = {}
        for task in tasks:
            if task.kernel_addr in self.tasks:
                raise ValueError(
                    f"duplicate kernel task address 0x{task.kernel_addr:x} in {sample_id}"
                )
            self.tasks[task.kernel_addr] = task
        self.missing: Dict[int, MissingTask] = {
            addr: MissingTask(addr) for addr in (missing_addrs or [])
        }

    def resolve(self, kernel_addr: Optional[int]):
        """Return the task, a :class:`MissingTask`, or ``None`` (no parent)."""
        if kernel_addr is None:
            return None
        if kernel_addr in self.tasks:
            return self.tasks[kernel_addr]
        if kernel_addr in self.missing:
            return self.missing[kernel_addr]
        return None


class ObservationView:
    """A single observation viewpoint rooted at one PID namespace.

    A view sees its own namespace plus every descendant namespace.  Tasks in
    sibling or unrelated namespaces are *foreign*.  A task visible in an outer
    view but absent from this inner view is *hidden*, not missing/corrupt.
    """

    def __init__(
        self,
        name: str,
        root_namespace: Namespace,
        entry_task_addrs: Optional[Iterable[int]] = None,
    ) -> None:
        self.name = name
        self.root_namespace = root_namespace
        # Namespace entry (init) processes live in the parent namespace but are
        # the visible root from inside this view; they are not foreign/hidden.
        self.entry_task_addrs = set(entry_task_addrs or [])
        # Per-view caches keyed by object identity. Looking at one namespace
        # never materialises an entry for every external view a task could be
        # seen from: each view holds only its own per-sample/per-task entries.
        self._visible_cache: Dict[MemorySample, List[KernelTask]] = {}
        self._pid_cache: Dict[KernelTask, Dict[object, int]] = {}

    def contains_namespace(self, namespace: Namespace) -> bool:
        return self.root_namespace.is_ancestor_of(namespace)

    def is_visible(self, task: KernelTask) -> bool:
        return (
            self.contains_namespace(task.namespace)
            or task.kernel_addr in self.entry_task_addrs
        )

    def visible_tasks(self, sample: MemorySample) -> List[KernelTask]:
        """Tasks belonging to this view, in stable kernel-address order."""
        if sample not in self._visible_cache:
            tasks = [t for t in sample.tasks.values() if self.is_visible(t)]
            tasks.sort(key=lambda t: t.kernel_addr)
            self._visible_cache[sample] = tasks
        return self._visible_cache[sample]

    def pid_for(self, task: KernelTask) -> Optional[int]:
        """Numeric PID of ``task`` as this view would report it."""
        cache = self._pid_cache.setdefault(task, task.namespace_pids)
        return cache.get(self.root_namespace.namespace_id)

    def classify(self, sample: MemorySample, task: KernelTask) -> Classification:
        if not self.is_visible(task):
            return Classification.FOREIGN_VIEW
        if task.kernel_addr in self.entry_task_addrs:
            # The entry process anchors the view; its real parent sits outside
            # the namespace and is deliberately not rendered, so it is a root,
            # not an orphan.
            return Classification.IN_VIEW
        if task.status == TaskStatus.NAME_UNCONFIRMED:
            return Classification.NAME_UNCONFIRMED
        parent = sample.resolve(task.parent_addr)
        if isinstance(parent, MissingTask):
            # Parent pointer exists but its page is missing; this is not an
            # orphan and not corruption, just an unreadable parent.
            return Classification.IN_VIEW
        if parent is None:
            return Classification.ORPHAN
        if not self.is_visible(parent):
            # A visible task whose parent is outside the view is either a
            # namespace entry (handled above) or a genuine orphan.
            return Classification.ORPHAN
        return Classification.IN_VIEW

    def build_tree(self, sample: MemorySample) -> List[TreeNode]:
        """Construct the view's forest, preserving the original sibling order.

        Confirmed subtrees keep their order even when unrelated parent pages
        are missing; missing parents become detached placeholder roots rather
        than dropping the reachable children.
        """
        visible = self.visible_tasks(sample)
        visible_addrs = {task.kernel_addr for task in visible}
        nodes: Dict[int, TreeNode] = {
            task.kernel_addr: TreeNode(task) for task in visible
        }
        roots: List[TreeNode] = []
        placeholder_roots: Dict[int, TreeNode] = {}

        for task in visible:
            node = nodes[task.kernel_addr]
            parent = sample.resolve(task.parent_addr)
            if isinstance(parent, MissingTask):
                placeholder = placeholder_roots.get(parent.kernel_addr)
                if placeholder is None:
                    placeholder = TreeNode(parent)
                    placeholder_roots[parent.kernel_addr] = placeholder
                    roots.append(placeholder)
                placeholder.children.append(node)
                node.depth = placeholder.depth + 1
            elif (
                parent is None
                or not isinstance(parent, KernelTask)
                or parent.kernel_addr not in visible_addrs
            ):
                roots.append(node)
            else:
                parent_node = nodes[parent.kernel_addr]
                parent_node.children.append(node)
                node.depth = parent_node.depth + 1

        self._assign_depths(roots)
        return roots

    @staticmethod
    def _assign_depths(roots: List[TreeNode], depth: int = 0) -> None:
        for root in roots:
            root.depth = depth
            ObservationView._assign_depths(root.children, depth + 1)

    def hidden_tasks(
        self, outer_view: "ObservationView", sample: MemorySample
    ) -> List[KernelTask]:
        """Tasks the outer view sees but this inner view cannot.

        Used to explain system tasks that legitimately exist only outside an
        inner namespace, so they are never mistaken for a fault.
        """
        if not self.root_namespace.is_ancestor_of(outer_view.root_namespace) and \
                not outer_view.root_namespace.is_ancestor_of(self.root_namespace):
            raise ValueError("views must be nested to compare hidden tasks")
        return [
            task
            for task in outer_view.visible_tasks(sample)
            if not self.is_visible(task)
        ]


def track_pid(samples, view: ObservationView, numeric_pid: int):
    """Follow one numeric PID across the real acquisition order.

    Returns ``(sequence, kernel_addr, name)`` tuples ordered by sample
    sequence.  A repeated numeric PID maps to different kernel addresses once
    it has been reused, which is how a recycled worker is distinguished from a
    long-lived task; the number alone never establishes identity.
    """
    ordered = sorted(samples, key=lambda sample: sample.sequence)
    history = []
    for sample in ordered:
        for task in view.visible_tasks(sample):
            if view.pid_for(task) == numeric_pid:
                history.append(
                    (sample.sequence, task.kernel_addr, task.display_name)
                )
    return history


class ProcessList:
    """Flat process listing compatible with the original no-argument call."""

    def __init__(self, view: Optional[ObservationView] = None) -> None:
        # No extra parameter is required for the default (host/root) listing.
        self.view = view

    def rows(self, sample: MemorySample):
        """Yield ``(pid, name, kernel_addr, classification)`` tuples."""
        if self.view is None:
            tasks = sorted(sample.tasks.values(), key=lambda t: t.kernel_addr)
            for task in tasks:
                yield (
                    task.namespace_pids,
                    task.display_name,
                    task.kernel_addr,
                    TaskStatus.NAMED
                    if task.name_confirmed
                    else TaskStatus.NAME_UNCONFIRMED,
                )
            return

        for task in self.view.visible_tasks(sample):
            yield (
                self.view.pid_for(task),
                task.display_name,
                task.kernel_addr,
                self.view.classify(sample, task),
            )


def render_tree(view: ObservationView, sample: MemorySample) -> str:
    """Human-readable tree for a view, one task per line.

    Each line carries the view-local PID, the name, the real kernel task
    address (so a reader can trace back to the sampled ``task_struct``) and the
    classification.  Missing parent pages render as explicit placeholders.
    """
    lines = [f"# view={view.name} sample={sample.sample_id}"]
    for root in view.build_tree(sample):
        for node in root.walk():
            indent = "  " * node.depth
            if isinstance(node.task, MissingTask):
                lines.append(
                    f"{indent}<missing parent 0x{node.task.kernel_addr:x}>"
                )
                continue
            task = node.task
            pid = view.pid_for(task)
            classification = view.classify(sample, task).value
            lines.append(
                f"{indent}pid={pid} {task.display_name} "
                f"task=0x{task.kernel_addr:x} [{classification}]"
            )
    return "\n".join(lines)
