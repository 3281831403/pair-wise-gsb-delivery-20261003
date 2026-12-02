from __future__ import annotations

from collections.abc import Hashable
from collections.abc import Sequence

import pytest

from xdist.remote import Producer
from xdist.workermanage import WorkerController

from .loadscope import LoadScopeScheduling


class LoadGroupScheduling(LoadScopeScheduling):
    """Implement load scheduling across nodes, but grouping test by xdist_group mark.

    This class behaves very much like LoadScopeScheduling, but it groups tests by xdist_group mark
    instead of the module or class to which they belong to.
    """

    def __init__(self, config: pytest.Config, log: Producer | None = None) -> None:
        super().__init__(config, log)
        # Maps nodeids to their group identity: the sorted tuple of xdist_group
        # names computed by the workers at collection time. Kept separate from
        # the nodeids so reports and crash items always show the original
        # pytest nodeids.
        self._group_identities: dict[str, tuple[str, ...]] = {}
        if log is None:
            self.log = Producer("loadgroupsched")
        else:
            self.log = log.loadgroupsched

    def add_node_collection(
        self,
        node: WorkerController,
        collection: Sequence[str],
        group_names: Sequence[tuple[str, ...] | None] | None = None,
    ) -> None:
        if group_names is not None:
            assert len(collection) == len(group_names)
            for nodeid, identity in zip(collection, group_names, strict=True):
                if identity is not None:
                    self._group_identities.setdefault(nodeid, tuple(identity))
        super().add_node_collection(node, collection)

    def _split_scope(self, nodeid: str) -> Hashable:
        """Determine the scope (grouping) of a nodeid.

        Tests marked with ``xdist_group`` are grouped by the identity computed
        at collection time: the sorted tuple of group names of the item. Tests
        sharing the same identity form a single work unit, no matter in which
        order or how many times the marks were declared, and a single group
        name never collides with a combination of other group names.

        Tests without any ``xdist_group`` mark each form their own work unit,
        keyed by their nodeid.
        """
        return self._group_identities.get(nodeid, nodeid)
