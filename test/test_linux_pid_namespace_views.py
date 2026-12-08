"""PID-namespace observation views over two hand-built memory samples.

The fixture mirrors the forensic scenario: a host namespace runs two small
services, each in its own PID namespace, and both services happen to number a
worker ``PID 7``.  Between the two samples one worker exits and a different
task reuses that number, a system task exists only in the outer view, and a
parent page is deliberately missing.
"""

import pytest

from volatility3.framework.symbols.linux.pidns import (
    Classification,
    KernelTask,
    MemorySample,
    Namespace,
    ObservationView,
    ProcessList,
    TaskStatus,
    render_tree,
    track_pid,
)


def make_namespaces():
    host = Namespace("host", "host")
    svc_a = Namespace("ns-a", "service-a", parent=host, inode=4001)
    svc_b = Namespace("ns-b", "service-b", parent=host, inode=4002)
    return host, svc_a, svc_b


def host_view(host):
    return ObservationView("host view", host)


def view_a(ns_a):
    # service-a (0x1020 / 0x2020) is the namespace entry process.
    return ObservationView(
        "service-a view", ns_a, entry_task_addrs=[0x1020, 0x2020, 0x5000]
    )


def view_b(ns_b):
    return ObservationView(
        "service-b view", ns_b, entry_task_addrs=[0x1040, 0x2040]
    )


def task(addr, name, namespace, parent_addr, pids, *, confirmed=True):
    return KernelTask(
        kernel_addr=addr,
        name=name,
        namespace=namespace,
        parent_addr=parent_addr,
        namespace_pids=pids,
        name_confirmed=confirmed,
    )


@pytest.fixture
def scenario():
    host, ns_a, ns_b = make_namespaces()

    # Sample 1: both services have a worker numbered 7 inside their own ns.
    sample1_tasks = [
        task(0x1000, "systemd", host, None, {host.namespace_id: 1}),
        task(0x1010, "kthreadd", host, 0x1000, {host.namespace_id: 2}),
        task(0x1020, "service-a", host, 0x1000,
             {host.namespace_id: 100, ns_a.namespace_id: 1}),
        task(0x1030, "worker-a-v1", ns_a, 0x1020,
             {host.namespace_id: 101, ns_a.namespace_id: 7}),
        task(0x1040, "service-b", host, 0x1000,
             {host.namespace_id: 200, ns_b.namespace_id: 1}),
        task(0x1050, "worker-b", ns_b, 0x1040,
             {host.namespace_id: 201, ns_b.namespace_id: 7}),
        # System task that only the outer (host) view can see.
        task(0x1060, "migration/0", host, 0x1010, {host.namespace_id: 12}),
    ]
    sample1 = MemorySample("sample-1", sequence=1, tasks=sample1_tasks)

    # Sample 2: worker-a-v1 exited; a brand new task at a different kernel
    # address reuses number 7 inside ns-a.  worker-b is unchanged.
    sample2_tasks = [
        task(0x2000, "systemd", host, None, {host.namespace_id: 1}),
        task(0x2010, "kthreadd", host, 0x2000, {host.namespace_id: 2}),
        task(0x2020, "service-a", host, 0x2000,
             {host.namespace_id: 100, ns_a.namespace_id: 1}),
        task(0x2070, "worker-a-v2", ns_a, 0x2020,
             {host.namespace_id: 107, ns_a.namespace_id: 7}),
        task(0x2040, "service-b", host, 0x2000,
             {host.namespace_id: 200, ns_b.namespace_id: 1}),
        task(0x2050, "worker-b", ns_b, 0x2040,
             {host.namespace_id: 201, ns_b.namespace_id: 7}),
        task(0x2060, "migration/0", host, 0x2010, {host.namespace_id: 12}),
    ]
    sample2 = MemorySample("sample-2", sequence=2, tasks=sample2_tasks)

    return {
        "host": host,
        "ns_a": ns_a,
        "ns_b": ns_b,
        "sample1": sample1,
        "sample2": sample2,
    }


def test_same_numeric_pid_is_distinct_kernel_task(scenario):
    sample1 = scenario["sample1"]
    worker_a = sample1.tasks[0x1030]
    worker_b = sample1.tasks[0x1050]

    # Both report PID 7, but the numeric PID alone cannot prove identity.
    assert worker_a.namespace_pids[scenario["ns_a"].namespace_id] == 7
    assert worker_b.namespace_pids[scenario["ns_b"].namespace_id] == 7
    assert worker_a.kernel_addr != worker_b.kernel_addr
    assert worker_a != worker_b


def test_pid_reuse_across_samples_is_not_same_task(scenario):
    v1 = scenario["sample1"].tasks[0x1030]
    v2 = scenario["sample2"].tasks[0x2070]

    assert v1.namespace_pids[scenario["ns_a"].namespace_id] == 7
    assert v2.namespace_pids[scenario["ns_a"].namespace_id] == 7
    # Different kernel addresses => different tasks despite the reused number.
    assert v1.kernel_addr != v2.kernel_addr
    assert scenario["sample1"].sequence < scenario["sample2"].sequence


def test_view_reports_parent_child_for_its_namespace(scenario):
    view = view_a(scenario["ns_a"])
    tree_roots = view.build_tree(scenario["sample1"])

    addrs = [node.task.kernel_addr for node in tree_roots]
    assert addrs == [0x1020]
    service_node = tree_roots[0]
    assert service_node.task.name == "service-a"
    child_addrs = [child.task.kernel_addr for child in service_node.children]
    assert child_addrs == [0x1030]


def test_foreign_namespace_tasks_are_classified(scenario):
    view = view_a(scenario["ns_a"])
    sample1 = scenario["sample1"]

    assert view.is_visible(sample1.tasks[0x1030]) is True
    worker_b = sample1.tasks[0x1050]
    assert view.is_visible(worker_b) is False
    assert view.classify(sample1, worker_b) == Classification.FOREIGN_VIEW


def test_system_task_hidden_from_inner_view_is_not_corruption(scenario):
    outer_view = host_view(scenario["host"])
    inner_view = view_a(scenario["ns_a"])
    sample1 = scenario["sample1"]
    migration = sample1.tasks[0x1060]

    assert outer_view.is_visible(migration) is True
    assert inner_view.is_visible(migration) is False
    hidden = inner_view.hidden_tasks(outer_view, sample1)
    hidden_addrs = {task.kernel_addr for task in hidden}
    assert 0x1060 in hidden_addrs
    # Hidden-but-real is a distinct classification, never an orphan/fault.
    assert Classification.HIDDEN_FROM_VIEW != Classification.ORPHAN
    assert migration.status == TaskStatus.NAMED


def test_orphan_has_no_confirmable_parent(scenario):
    host, ns_a, _ = make_namespaces()
    orphan = task(0x3000, "detached", ns_a, None,
                  {host.namespace_id: 300, ns_a.namespace_id: 9})
    sample = MemorySample("orphan-sample", sequence=1, tasks=[orphan])
    view = view_a(ns_a)

    assert view.classify(sample, orphan) == Classification.ORPHAN
    roots = view.build_tree(sample)
    assert [node.task.kernel_addr for node in roots] == [0x3000]


def test_task_with_task_but_unconfirmed_name(scenario):
    host = scenario["host"]
    unnamed = task(0x4000, None, host, 0x1000,
                   {host.namespace_id: 50}, confirmed=False)
    sample = MemorySample("unnamed-sample", sequence=1,
                          tasks=[scenario["sample1"].tasks[0x1000], unnamed])
    view = host_view(host)

    assert unnamed.status == TaskStatus.NAME_UNCONFIRMED
    assert unnamed.display_name == "<name unconfirmed>"
    assert view.classify(sample, unnamed) == Classification.NAME_UNCONFIRMED


def test_missing_parent_page_keeps_subtree_order():
    host, ns_a, _ = make_namespaces()
    service = task(0x5000, "service-a", host, None,
                   {host.namespace_id: 100, ns_a.namespace_id: 1})
    # Both workers point at a parent whose task struct page is missing.
    child1 = task(0x5010, "child-1", ns_a, 0x5999,
                  {host.namespace_id: 101, ns_a.namespace_id: 2})
    child2 = task(0x5020, "child-2", ns_a, 0x5999,
                  {host.namespace_id: 102, ns_a.namespace_id: 3})
    sample = MemorySample("missing-page", sequence=1,
                          tasks=[service, child1, child2],
                          missing_addrs=[0x5999])
    view = view_a(ns_a)

    roots = view.build_tree(sample)
    # A placeholder root represents the unreadable parent, children stay ordered.
    placeholder = next(node for node in roots if node.is_missing)
    child_addrs = [node.task.kernel_addr for node in placeholder.children]
    assert child_addrs == [0x5010, 0x5020]
    # Missing parent is not treated as an orphan for its reachable children.
    assert view.classify(sample, child1) == Classification.IN_VIEW


def test_default_process_list_needs_no_view_argument(scenario):
    process_list = ProcessList()  # no extra parameter required
    rows = list(process_list.rows(scenario["sample1"]))
    assert len(rows) == len(scenario["sample1"].tasks)
    addrs = [row[2] for row in rows]
    assert addrs == sorted(addrs)


def test_view_pid_numbering_differs_from_host(scenario):
    inner = view_a(scenario["ns_a"])
    worker_a = scenario["sample1"].tasks[0x1030]
    # Inside ns-a the worker is PID 7; the host view sees the global number.
    assert inner.pid_for(worker_a) == 7
    outer = host_view(scenario["host"])
    assert outer.pid_for(worker_a) == 101


def test_view_cache_does_not_grow_with_other_views(scenario):
    view = view_a(scenario["ns_a"])
    other = view_b(scenario["ns_b"])
    sample = scenario["sample1"]

    view.visible_tasks(sample)
    cached_after = len(view._visible_cache)
    # Exercising another view must not add entries to view-a's cache.
    other.visible_tasks(sample)
    assert len(view._visible_cache) == cached_after


def test_track_pid_orders_samples_and_detects_reuse(scenario):
    view = view_a(scenario["ns_a"])
    history = track_pid(
        [scenario["sample2"], scenario["sample1"]],  # shuffled on purpose
        view,
        7,
    )

    # Output follows real acquisition order, not the order the caller passed.
    sequences = [row[0] for row in history]
    assert sequences == [1, 2]
    addrs = [row[1] for row in history]
    assert addrs == [0x1030, 0x2070]
    names = [row[2] for row in history]
    assert names == ["worker-a-v1", "worker-a-v2"]


def test_render_tree_keeps_order_and_exposes_kernel_addr(scenario):
    view = view_a(scenario["ns_a"])
    text = render_tree(view, scenario["sample1"])
    lines = [line for line in text.splitlines() if not line.startswith("#")]

    # Entry process first, worker nested beneath it.
    assert "service-a" in lines[0]
    assert "0x1030" in lines[1]
    # The kernel task address is always present for trace-back.
    assert all("task=0x" in line for line in lines)
