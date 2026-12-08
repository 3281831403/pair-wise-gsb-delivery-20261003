"""PID-namespace aware process views for Linux memory forensics.

A Linux kernel keeps a single set of ``task_struct`` objects, but every PID
namespace presents its own numbering to the processes that live inside it.
The same numeric PID can therefore denote different kernel tasks in different
namespaces (or even across two memory samples once a PID has been reused).

This module is deliberately free of any Volatility object-model dependency so
that the namespace/view reasoning can be unit tested against hand-built
samples. A real plugin maps kernel ``task_struct``/``pid_namespace`` objects
onto :class:`KernelTask`/:class:`Namespace` instances and then drives an
:class:`ObservationView`.
"""

from volatility3.framework.symbols.linux.pidns.model import (
    Classification,
    KernelTask,
    Namespace,
    TaskStatus,
)
from volatility3.framework.symbols.linux.pidns.report import (
    MemorySample,
    ObservationView,
    ProcessList,
    TreeNode,
    render_tree,
    track_pid,
)

__all__ = [
    "Classification",
    "KernelTask",
    "MemorySample",
    "Namespace",
    "ObservationView",
    "ProcessList",
    "TaskStatus",
    "TreeNode",
    "render_tree",
    "track_pid",
]
