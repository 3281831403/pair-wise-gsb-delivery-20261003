Added explicit ``PriorityReceipt`` registration and priority-update APIs to
``PriorityQueue``, allowing one registered work item to change priority
without creating duplicate queue entries or unfinished-task counts; direct
priority-object ``put`` behavior remains unchanged.
