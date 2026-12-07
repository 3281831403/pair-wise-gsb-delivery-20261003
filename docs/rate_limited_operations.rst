Rate-Limited Operation
======================

`Scan`, `Query` and `Count` operations can be rate-limited based on the consumed capacities returned from DynamoDB.
Simply specify the `rate_limit` argument when calling these methods. Rate limited batch writes are not currently supported,
but if you would like to see it in a future version, please add a feature request for it in Issues.

.. note::

    Rate-limiting is only meant to slow operations down to conform to capacity limitations.
    Rate-limiting can not be used to speed operations up. Specifying a higher rate-limit that exceeds the possible
    writing speed allowed by the environment, will not have any effect.

Example Usage
^^^^^^^^^^^^^

Suppose that you have defined a `User` Model for the examples below.

.. code-block:: python

    from pynamodb.models import Model
    from pynamodb.attributes import (
        UnicodeAttribute
    )


    class User(Model):
        class Meta:
            table_name = 'Users'

        id = UnicodeAttribute(hash_key=True)
        name = UnicodeAttribute(range_key=True)


Here is an example using `rate-limit` in while scanning the `User` model

.. code-block:: python

    # Using only 5 RCU per second
    for user in User.scan(rate_limit=5):
        print("User id: {}, name: {}".format(user.id, user.name))


Query
^^^^^

You can use `rate-limit` when querying items from your table:

.. code-block:: python

    # Using only 15 RCU per second
    for user in User.query('id1', User.name.startswith('re'), rate_limit = 15):
        print("Query returned user {0}".format(user))


Count
^^^^^

You can use `rate-limit` when counting items in your table:

.. code-block:: python

    # Using only 15 RCU per second
    count = User.count(rate_limit=15)
    print("Count : {}".format(count))


Budgeting by Capacity Source
^^^^^^^^^^^^^^^^^^^^^^^^^^^^

When a query runs against a secondary index, the ``ConsumedCapacity`` receipt can
carry both a shared aggregate (``CapacityUnits`` at the top level, for example
``5``) and itemized components (``Table.CapacityUnits`` of ``2`` and
``GlobalSecondaryIndexes`` ``<index>`` ``CapacityUnits`` of ``3``). The aggregate
already includes the components, so the numbers must not be added together.

Pass a :class:`~pynamodb.pagination.RateLimit` declaration as ``rate_limit`` to
charge the budget against the actual source you care about:

.. code-block:: python

    from pynamodb.pagination import RateLimit

    # Charge only the index component (3 units in the example), not the shared
    # total (5) and never total + table + index.
    index_budget = RateLimit(rate=5, source='index', index_name='GameTitleIndex')
    for user in GameUser.GameTitleIndex.query('re', rate_limit=index_budget):
        print(user)

The supported sources are ``'total'`` (the shared aggregate -- the same behaviour
as the legacy numeric ``rate_limit=5``), ``'table'`` (``Table.CapacityUnits``) and
``'index'`` (the requested index's ``GlobalSecondaryIndexes`` /
``LocalSecondaryIndexes`` entry). When ``index_name`` is omitted for an index
source, the request's ``index_name`` (or the only index itemized in the receipt)
is used.

Every fetched page is accounted for, including pages that return no items after a
filter: a page with ``Count=0`` still records its consumed capacity, so an empty
output page is never missed. The next page request keeps the verified
``ExclusiveStartKey`` (the page's ``LastEvaluatedKey``) and the same index
dimension.

Reading the Receipt
^^^^^^^^^^^^^^^^^^

The limiter and iterator expose the parsed receipt and the decision made for each
page:

.. code-block:: python

    iterator = GameUser.query('id1', index_name='GameTitleIndex',
                              rate_limit=RateLimit(rate=5, source='index'))
    page = next(iterator)

    report = iterator.last_report          # ConsumedCapacityReport
    report.total                            # 5  -- the shared total, kept explicit
    report.table                            # 2  -- table component (or None)
    report.indexes                          # {'GameTitleIndex': 3}
    report.used_sources                     # ('total', 'table', 'index')

    iterator.last_decision.units            # 3  -- what the index budget actually paid
    iterator.cumulative_consumed           # confirmed charge across fetched pages
    iterator.source_totals                # per-block confirmed totals (overlapping)

The per-block totals are observability data: because the total overlaps the
components, the budget charge is ``cumulative_consumed`` (the selected source
only), while ``source_totals`` retains every block exactly as the service sent
it.

When the Service Only Returns the Total
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

If a receipt lacks a comparable item for the declared source (for example only
``{'CapacityUnits': 5}`` for an index-scoped budget, or a breakdown for a
different index), the ``on_missing`` declaration chooses the conclusion:

* ``on_missing='total'`` (the default) -- keep a total-based limit by charging
  the shared aggregate;
* ``on_missing='wait'`` -- apply deterministic backpressure against the available
  total and continue the scan; ``decision.waiting`` is True and
  ``decision.wait_seconds`` reports the wait;
* ``on_missing='stop'`` (or ``strict=True``) -- raise
  :class:`~pynamodb.exceptions.CapacitySourceUnavailable` carrying the
  :class:`~pynamodb.pagination.CapacityDecision`; the scan stops with an explicit
  reason instead of charging the wrong component.

A controllable clock can be injected for tests via ``time_module`` (or the
``clock`` alias), and fixed receipts can be returned by a fake operation; no
request needs to reach AWS.

Confirmed Cumulative Usage and Closing
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The confirmed cumulative amounts are never reset by the per-window pacing bucket
and remain readable after the iterator or budget is closed or the read is aborted
(for example by breaking out of the loop):

.. code-block:: python

    result = GameUser.scan(rate_limit=RateLimit(rate=5, source='index'))
    for user in result:
        if some_condition(user):
            break
    result.close()
    result.cumulative_consumed   # units confirmed for every page fetched so far
    result.source_totals         # per-dimension confirmed blocks

Each query owns its own budget, so two consecutive queries of different
dimensions (a table query and an index query) that share one client/connection
never deduct each other's quota. The legacy numeric ``rate_limit`` mode is
unchanged and continues to pace against the shared total.
    
