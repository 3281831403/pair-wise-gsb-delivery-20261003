Batch Operations
================

Batch operations are supported using context managers, and iterators. The DynamoDB API has limits for each batch operation
that it supports, but PynamoDB removes the need implement your own grouping or pagination. Instead, it handles
pagination for you automatically.


.. note::

    DynamoDB limits batch write operations to 25 `PutRequests` and `DeleteRequests` combined. `PynamoDB` automatically
    groups your writes 25 at a time for you.

Suppose that you have defined a `Thread` Model for the examples below.

.. code-block:: python

    from pynamodb.models import Model
    from pynamodb.attributes import (
        UnicodeAttribute, NumberAttribute
    )


    class Thread(Model):
        class Meta:
            table_name = 'Thread'

        forum_name = UnicodeAttribute(hash_key=True)
        subject = UnicodeAttribute(range_key=True)
        views = NumberAttribute(default=0)


Batch Writes
^^^^^^^^^^^^

Here is an example using a context manager for a bulk write operation:

.. code-block:: python

    with Thread.batch_write() as batch:
        items = [Thread('forum-{0}'.format(x), 'subject-{0}'.format(x)) for x in range(1000)]
        for item in items:
            batch.save(item)

Resumable Batch Writes
^^^^^^^^^^^^^^^^^^^^^^

:meth:`~pynamodb.models.Model.batch_write` clears its pending queue before each request and only remembers the
last set of unprocessed items. If a response cannot be read, or if the process stops mid-batch, there is no durable
record of which operations actually succeeded.

:meth:`~pynamodb.models.Model.resumable_batch_write` returns a :class:`~pynamodb.batch.ResumableBatchWrite` that
keeps an inspectable :class:`~pynamodb.batch.BatchWriteState`. Every operation is tracked through an explicit
:class:`~pynamodb.batch.BatchOperationStatus`:

* ``PENDING`` operations have never been sent.
* ``IN_FLIGHT`` operations were sent, but their response was never read.
* ``CONFIRMED`` operations were processed by DynamoDB and are never sent again.
* ``UNPROCESSED`` operations were explicitly rejected by DynamoDB, and the raw ``UnprocessedItems`` entry is kept
  as evidence in :attr:`~pynamodb.batch.BatchWriteState.unprocessed_items`.

Confirmed operations never move backwards and are never resent. When something remains unresolved, persist the
state and continue the same logical batch later. Unprocessed items are resubmitted using the original evidence;
the pending payloads are not regenerated when a response is read.

.. code-block:: python

    with Thread.resumable_batch_write() as batch:
        batch.save(thread_a)
        batch.save(thread_b)

    state = batch.state
    if not state.is_settled:
        # Persist ``state`` somewhere durable, then continue the same batch.
        Thread.resumable_batch_write(state=state).resubmit()

The transport is abstracted behind an executor protocol. The default
:class:`~pynamodb.batch.TableConnectionBatchWriteExecutor` records every request it actually sent in
``batch.executor.sent_requests``, providing a local audit trail of the operations that were dispatched.

The legacy :meth:`~pynamodb.models.Model.batch_write` behavior (automatic commits, retries, and errors) is
unchanged; the two writers do not share state.

Batch Gets
^^^^^^^^^^

Here is an example using an iterator for retrieving items in bulk:

.. code-block:: python

    item_keys = [('forum-{0}'.format(x), 'subject-{0}'.format(x)) for x in range(1000)]
    for item in Thread.batch_get(item_keys):
        print(item)

Query Filters
^^^^^^^^^^^^^

You can query items from your table using a simple syntax:

.. code-block:: python

    for item in Thread.query('ForumName', Thread.subject.startswith('mygreatprefix')):
        print("Query returned item {0}".format(item))

Additionally, you can filter the results before they are returned using condition expressions:

.. code-block:: python

    for item in Thread.query('ForumName', Thread.subject == 'Subject', Thread.views > 0):
        print("Query returned item {0}".format(item))



Query filters use the condition expression syntax (see :ref:`conditions`).

.. note::

    DynamoDB only allows the following conditions on range keys: `==`, `<`, `<=`, `>`, `>=`, `between`, and `startswith`.
    DynamoDB does not allow multiple conditions using range keys.


Scan Filters
^^^^^^^^^^^^

Scan filters have the same syntax as Query filters, but support all condition expressions:

.. code-block:: python

    >>> for item in Thread.scan(Thread.forum_name.startswith('Prefix') & (Thread.views > 10)):
            print(item)

Limiting results
^^^^^^^^^^^^^^^^

Both `Scan` and `Query` results can be limited to a maximum number of items using the `limit` argument.

.. code-block:: python

    for item in Thread.query('ForumName', Thread.subject.startswith('mygreatprefix'), limit=5):
        print("Query returned item {0}".format(item))
