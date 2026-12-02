from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from typing import NoReturn

import pytest

from xdist.remote import Producer
from xdist.report import report_collection_diff
from xdist.workermanage import parse_tx_spec_config
from xdist.workermanage import WorkerController


class LoadScopeScheduling:
    """Implement load scheduling across nodes, but grouping test by scope.

    This distributes the tests collected across all nodes so each test is run
    just once.  All nodes collect and submit the list of tests and when all
    collections are received it is verified they are identical collections.
    Then the collection gets divided up in work units, grouped by test scope,
    and those work units get submitted to nodes.  Whenever a node finishes an
    item, it calls ``.mark_test_complete()`` which will trigger the scheduler
    to assign more work units if the number of pending tests for the node falls
    below a low-watermark.

    When created, ``numnodes`` defines how many nodes are expected to submit a
    collection. This is used to know when all nodes have finished collection.

    Attributes::

    :numnodes: The expected number of nodes taking part.  The actual number of
       nodes will vary during the scheduler's lifetime as nodes are added by
       the DSession as they are brought up and removed either because of a dead
       node or normal shutdown.  This number is primarily used to know when the
       initial collection is completed.

    :collection: The final list of tests collected by all nodes once it is
       validated to be identical between all the nodes.  It is initialised to
       None until ``.schedule()`` is called.

    :workqueue: Ordered dictionary that maps all available scopes with their
       associated tests (nodeid). Nodeids are in turn associated with their
       completion status. One entry of the workqueue is called a work unit.
       In turn, a collection of work unit is called a workload.

       ::

            workqueue = {
                '<full>/<path>/<to>/test_module.py': {
                    '<full>/<path>/<to>/test_module.py::test_case1': False,
                    '<full>/<path>/<to>/test_module.py::test_case2': False,
                    (...)
                },
                (...)
            }

    :assigned_work: Ordered dictionary that maps worker nodes with their
       assigned work units.

       ::

            assigned_work = {
                '<worker node A>': {
                    '<full>/<path>/<to>/test_module.py': {
                        '<full>/<path>/<to>/test_module.py::test_case1': False,
                        '<full>/<path>/<to>/test_module.py::test_case2': False,
                        (...)
                    },
                    (...)
                },
                (...)
            }

    :registered_collections: Ordered dictionary that maps worker nodes with
       their collection of tests gathered during test discovery.

       ::

            registered_collections = {
                '<worker node A>': [
                    '<full>/<path>/<to>/test_module.py::test_case1',
                    '<full>/<path>/<to>/test_module.py::test_case2',
                ],
                (...)
            }

    :log: A py.log.Producer instance.

    :config: Config object, used for handling hooks.
    """

    def __init__(self, config: pytest.Config, log: Producer | None = None) -> None:
        self.numnodes = len(parse_tx_spec_config(config))
        self.collection: list[str] | None = None

        self.workqueue: OrderedDict[str, dict[str, bool]] = OrderedDict()
        self.assigned_work: dict[WorkerController, dict[str, dict[str, bool]]] = {}
        self.registered_collections: dict[WorkerController, list[str]] = {}

        if log is None:
            self.log = Producer("loadscopesched")
        else:
            self.log = log.loadscopesched

        self.config = config
        # Opt-in crash recovery mode: when a node dies, take over only the
        # tests that were dispatched to it but never started. When disabled
        # the historical behaviour is kept: the whole unfinished scope unit,
        # including the crash item, is requeued.
        self.crash_takeover = bool(
            getattr(config.option, "loadscopecrashtakeover", False)
        )
        # Node -> nodeid whose pytest_runtest_logstart has been seen but whose
        # runtest_protocol_complete has not been processed yet.
        self._inflight: dict[WorkerController, str] = {}
        # Nodes that emitted at least one logstart event, so crash recovery can
        # rely on the started/not-started boundary instead of the fallback
        # order heuristic.
        self._start_tracked: set[WorkerController] = set()
        # Nodeids with a terminal crash settlement. Late notifications for
        # them must not trigger another dispatch.
        self._crashed_items: set[str] = set()

    @property
    def nodes(self) -> list[WorkerController]:
        """A list of all active nodes in the scheduler."""
        return list(self.assigned_work.keys())

    @property
    def collection_is_completed(self) -> bool:
        """Boolean indication initial test collection is complete.

        This is a boolean indicating all initial participating nodes have
        finished collection.  The required number of initial nodes is defined
        by ``.numnodes``.
        """
        return len(self.registered_collections) >= self.numnodes

    @property
    def tests_finished(self) -> bool:
        """Return True if all tests have been executed by the nodes."""
        if not self.collection_is_completed:
            return False

        if self.workqueue:
            return False

        for assigned_unit in self.assigned_work.values():
            if self._pending_of(assigned_unit) >= 2:
                return False

        return True

    @property
    def has_pending(self) -> bool:
        """Return True if there are pending test items.

        This indicates that collection has finished and nodes are still
        processing test items, so this can be thought of as
        "the scheduler is active".
        """
        if self.workqueue:
            return True

        for assigned_unit in self.assigned_work.values():
            if self._pending_of(assigned_unit) > 0:
                return True

        return False

    def add_node(self, node: WorkerController) -> None:
        """Add a new node to the scheduler.

        From now on the node will be assigned work units to be executed.

        Called by the ``DSession.worker_workerready`` hook when it successfully
        bootstraps a new node.
        """
        assert node not in self.assigned_work
        self.assigned_work[node] = {}

    def remove_node(self, node: WorkerController) -> str | None:
        """Remove a node from the scheduler.

        This should be called either when the node crashed or at shutdown time.
        In the former case any pending items assigned to the node will be
        re-scheduled.

        Called by the hooks:

        - ``DSession.worker_workerfinished``.
        - ``DSession.worker_errordown``.

        Return the item being executed while the node crashed or None if the
        node has no more pending items.
        """
        workload = self.assigned_work.pop(node, None)
        start_tracked = node in self._start_tracked
        inflight = self._inflight.pop(node, None)
        self._start_tracked.discard(node)

        if workload is None or not self._pending_of(workload):
            return None

        if self.crash_takeover:
            return self._remove_node_takeover(workload, start_tracked, inflight)
        return self._remove_node_legacy(workload)

    def _remove_node_legacy(
        self, workload: dict[str, dict[str, bool]]
    ) -> str:
        """Historical crash recovery.

        Identify the first pending item as the crash item and hand every
        unfinished work unit back to the queue, including the crash item
        itself (which gets re-executed).
        """
        # The node crashed, identify test that crashed
        for work_unit in workload.values():
            for nodeid, completed in work_unit.items():
                if not completed:
                    crashitem = nodeid
                    break
            else:
                continue
            break
        else:
            raise RuntimeError(
                "Unable to identify crashitem on a workload with pending items"
            )

        # Make uncompleted work units available again
        for scope, work_unit in workload.items():
            if any(not completed for completed in work_unit.values()):
                self.workqueue[scope] = work_unit

        for node in self.assigned_work:
            self._reschedule(node)

        return crashitem

    def _remove_node_takeover(
        self,
        workload: dict[str, dict[str, bool]],
        start_tracked: bool,
        inflight: str | None,
    ) -> str | None:
        """Crash recovery taking over only dispatched, unstarted tests.

        - Completed items keep their completed state and their reports; they
          are never dispatched again.
        - The item executing when the node was lost is returned as the crash
          item so the controller emits the usual crash report. It is not
          handed to another worker.
        - Items that were dispatched but never started are requeued as fresh
          work units and taken over by another node.
        """
        crashitem = self._identify_crash_item(workload, start_tracked, inflight)

        for scope, work_unit in workload.items():
            takeover_unit = {
                nodeid: False
                for nodeid, completed in work_unit.items()
                if not completed and nodeid != crashitem
            }
            if takeover_unit:
                self.workqueue[scope] = takeover_unit

        if crashitem is not None:
            self._crashed_items.add(crashitem)

        for node in self.assigned_work:
            self._reschedule(node)

        return crashitem

    @staticmethod
    def _identify_crash_item(
        workload: dict[str, dict[str, bool]],
        start_tracked: bool,
        inflight: str | None,
    ) -> str | None:
        """Identify the item in flight when a node was lost.

        With start tracking (real ``pytest_runtest_logstart`` events), the
        tracked in-flight item is the crash item; if no item was in flight the
        worker died between tests and every pending item is unstarted.

        Without start tracking (scheduler-level callers or unavailable
        events), fall back to the first pending nodeid in assignment order,
        which is the historical crash-item heuristic.
        """
        pending = [
            nodeid
            for work_unit in workload.values()
            for nodeid, completed in work_unit.items()
            if not completed
        ]
        if start_tracked:
            if inflight is not None and inflight in pending:
                return inflight
            return None
        return pending[0] if pending else None

    def add_node_collection(
        self,
        node: WorkerController,
        collection: Sequence[str],
        group_names: Sequence[str | None] | None = None,
    ) -> None:
        """Add the collected test items from a node.

        The collection is stored in the ``.registered_collections`` dictionary.

        Called by the hook:

        - ``DSession.worker_collectionfinish``.
        """
        # Check that add_node() was called on the node before
        assert node in self.assigned_work

        # A new node has been added later, perhaps an original one died.
        if self.collection_is_completed:
            # Assert that .schedule() should have been called by now
            assert self.collection

            # Check that the new collection matches the official collection
            if collection != self.collection:
                other_node = next(iter(self.registered_collections.keys()))

                msg = report_collection_diff(
                    self.collection, collection, other_node.gateway.id, node.gateway.id
                )
                self.log(msg)
                rep = pytest.CollectReport(
                    nodeid=node.gateway.id,
                    outcome="failed",
                    longrepr=msg,
                    result=[],
                )
                self.config.hook.pytest_collectreport(report=rep)
                # An unregistered node never gets work, so it would block the session from ending
                node.shutdown()
                return

        self.registered_collections[node] = list(collection)

    def mark_test_started(self, node: WorkerController, nodeid: str) -> None:
        """Record that a node started executing ``nodeid``.

        Called by the hook:

        - ``DSession.worker_logstart``.

        In crash-takeover mode this distinguishes the item running when the
        node was lost from items that were dispatched but have not started.
        """
        if node not in self.assigned_work:
            # Late logstart from a node already removed after a crash.
            return
        self._start_tracked.add(node)
        self._inflight[node] = nodeid

    def mark_test_complete(
        self, node: WorkerController, item_index: int, duration: float = 0
    ) -> None:
        """Mark test item as completed by node.

        Called by the hook:

        - ``DSession.worker_runtest_protocol_complete``.
        """
        collection = self.registered_collections.get(node)
        if collection is None or not 0 <= item_index < len(collection):
            # Completion notification for an unknown/late node or index.
            return
        nodeid = collection[item_index]

        if node not in self.assigned_work:
            # The node was already removed by crash recovery (or shutdown) and
            # its workload was settled. A late completion notification must
            # not mutate the requeued work or dispatch anything again.
            self._inflight.pop(node, None)
            return

        scope = self._split_scope(nodeid)
        work_unit = self.assigned_work[node].get(scope)
        if work_unit is None or nodeid not in work_unit:
            return

        work_unit[nodeid] = True
        if self._inflight.get(node) == nodeid:
            self._inflight.pop(node, None)
        self._reschedule(node)

    def mark_test_pending(self, item: str) -> NoReturn:
        raise NotImplementedError()

    def remove_pending_tests_from_node(
        self,
        node: WorkerController,
        indices: Sequence[int],
    ) -> None:
        raise NotImplementedError()

    def _assign_work_unit(self, node: WorkerController) -> None:
        """Assign a work unit to a node."""
        assert self.workqueue

        # Grab a unit of work
        scope, work_unit = self.workqueue.popitem(last=False)

        # Keep track of the assigned work
        assigned_to_node = self.assigned_work.setdefault(node, {})
        assigned_to_node[scope] = work_unit

        # Ask the node to execute the workload
        worker_collection = self.registered_collections[node]
        nodeids_indexes = [
            worker_collection.index(nodeid)
            for nodeid, completed in work_unit.items()
            if not completed
        ]
        if not nodeids_indexes:
            # Raise since this is an internal error that may result in a hanging worker
            # See #1323
            raise RuntimeError(
                "Trying to assign a work unit with no pending items to a node"
            )

        node.send_runtest_some(nodeids_indexes)

    def _split_scope(self, nodeid: str) -> str:
        """Determine the scope (grouping) of a nodeid.

        There are usually 3 cases for a nodeid::

            example/loadsuite/test/test_beta.py::test_beta0
            example/loadsuite/test/test_delta.py::Delta1::test_delta0
            example/loadsuite/epsilon/__init__.py::epsilon.epsilon

        #. Function in a test module.
        #. Method of a class in a test module.
        #. Doctest in a function in a package.

        This function will group tests with the scope determined by splitting
        the first ``::`` from the right. That is, classes will be grouped in a
        single work unit, and functions from a test module will be grouped by
        their module. In the above example, scopes will be::

            example/loadsuite/test/test_beta.py
            example/loadsuite/test/test_delta.py::Delta1
            example/loadsuite/epsilon/__init__.py
        """
        return nodeid.rsplit("::", 1)[0]

    def _pending_of(self, workload: dict[str, dict[str, bool]]) -> int:
        """Return the number of pending tests in a workload."""
        pending = sum(list(scope.values()).count(False) for scope in workload.values())
        return pending

    def _reschedule(self, node: WorkerController) -> None:
        """Maybe schedule new items on the node.

        If there are any globally pending work units left then this will check
        if the given node should be given any more tests.
        """
        # Do not add more work to a node shutting down
        if node.shutting_down:
            return

        # A replacement still collecting cannot map node ids to indexes yet;
        # it gets work once its own collection is registered
        if node not in self.registered_collections:
            return

        # Check that more work is available
        if not self.workqueue:
            node.shutdown()
            return

        self.log("Number of units waiting for node:", len(self.workqueue))

        # Check that the node is almost depleted of work
        # 2: Heuristic of minimum tests to enqueue more work
        if self._pending_of(self.assigned_work[node]) > 2:
            return

        # Pop one unit of work and assign it
        self._assign_work_unit(node)

    def schedule(self) -> None:
        """Initiate distribution of the test collection.

        Initiate scheduling of the items across the nodes.  If this gets called
        again later it behaves the same as calling ``._reschedule()`` on all
        nodes so that newly added nodes will start to be used.

        If ``.collection_is_completed`` is True, this is called by the hook:

        - ``DSession.worker_collectionfinish``.
        """
        assert self.collection_is_completed

        # Initial distribution already happened, reschedule on all nodes
        if self.collection is not None:
            for node in self.nodes:
                self._reschedule(node)
            # Ensure nodes have at least two work units if possible,
            # since workers need a "next item" before running the current one.
            # (A restarted worker has no item before calling _reschedule()
            # for the first time.)
            for node in self.nodes:
                self._reschedule(node)
            return

        # Check that all nodes collected the same tests
        if not self._check_nodes_have_same_collection():
            self.log("**Different tests collected, aborting run**")
            return

        # Collections are identical, create the final list of items
        self.collection = list(next(iter(self.registered_collections.values())))
        if not self.collection:
            return

        # Determine chunks of work (scopes)
        unsorted_workqueue: dict[str, dict[str, bool]] = {}
        for nodeid in self.collection:
            scope = self._split_scope(nodeid)
            work_unit = unsorted_workqueue.setdefault(scope, {})
            work_unit[nodeid] = False

        if self.config.option.loadscopereorder:
            # Insert tests scopes into work queue ordered by number of tests.
            for scope, nodeids in sorted(
                unsorted_workqueue.items(), key=lambda item: -len(item[1])
            ):
                self.workqueue[scope] = nodeids
        else:
            for scope, nodeids in unsorted_workqueue.items():
                self.workqueue[scope] = nodeids

        # A replacement for a worker that crashed before scheduling may still be collecting
        nodes = [node for node in self.nodes if node in self.registered_collections]

        # Avoid having more workers than work
        extra_nodes = len(nodes) - len(self.workqueue)

        if extra_nodes > 0:
            self.log(f"Shutting down {extra_nodes} nodes")

            for unused_node in nodes[-extra_nodes:]:
                del self.assigned_work[unused_node]

                self.log(f"Shutting down unused node {unused_node}")
                unused_node.shutdown()
            nodes = nodes[:-extra_nodes]

        # Assign initial workload
        for node in nodes:
            self._assign_work_unit(node)

        # Ensure nodes start with at least two work units if possible (#277)
        for node in nodes:
            self._reschedule(node)

        # Initial distribution sent all tests, start node shutdown
        if not self.workqueue:
            for node in self.nodes:
                node.shutdown()

    def _check_nodes_have_same_collection(self) -> bool:
        """Return True if all nodes have collected the same items.

        If collections differ, this method returns False while logging
        the collection differences and posting collection errors to
        pytest_collectreport hook.
        """
        node_collection_items = list(self.registered_collections.items())
        first_node, col = node_collection_items[0]
        same_collection = True

        for node, collection in node_collection_items[1:]:
            msg = report_collection_diff(
                col, collection, first_node.gateway.id, node.gateway.id
            )
            if not msg:
                continue

            same_collection = False
            self.log(msg)

            rep = pytest.CollectReport(
                nodeid=node.gateway.id,
                outcome="failed",
                longrepr=msg,
                result=[],
            )
            self.config.hook.pytest_collectreport(report=rep)

        return same_collection
