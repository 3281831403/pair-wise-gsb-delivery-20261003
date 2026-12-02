# Channel serial RPC queue

`Channel._rpc` keeps at most one reply-expecting synchronous RPC active on a channel. `_blocking` stores the expected reply method name, `_active_rpc` stores the entry whose frame was accepted by `_send_method`, and `_blocked` is the FIFO deque of entries waiting for the slot.

A queue entry is normally `[method, callback, acceptable_replies]`. Entries created with an error sink append the callable as a fourth element, `[method, callback, acceptable_replies, on_error]`; the optional fourth element keeps existing three-element entries and direct `_rpc` callers compatible.

For a reply, `_rpc` registers `Channel._on_synchronous_complete` before the request's user callback. `CallbackManager` runs the serial pump first. The pump clears the completed slot, pops the FIFO head, and calls `_rpc` for that entry. A launched request with acceptable replies sets `_blocking` and `_active_rpc`, which stops the pump; a nowait request with no replies does not occupy the slot and the pump continues. The completed request's user callback runs after the internal callback returns, inside the same `CallbackManager.process` call.

## Ordering invariants

Submission order is FIFO, including reentrant submission. The pump pops the head before it launches anything. In the A, B, C scenario, the A reply launches B and then C before A's user callback runs. If that callback submits D, C already owns the slot, so D appends after C in `_blocked` and cannot overtake it.

One item's launch failure terminates only that item. The pump catches `Exception` from `_rpc` per entry and delivers it through `_fail_rpc_entry`. `_rpc` sets `_blocking` only after `_send_method` returns, so a failure before registration leaves the slot free and the loop advances to the next entry. A raising error sink is logged and contained by `_fail_rpc_entry`. If the pump let a launch exception escape, `CallbackManager.process` would stop invoking the remaining callbacks in the dispatch list, including the just-completed request's user callback, and later queue entries would remain stranded.

The direct idle call path still raises. When `_rpc` is called with the slot free, `_send_method` runs before `_blocking`, `_active_rpc`, or reply callbacks are set, so a local encoding or send error propagates to that caller unchanged and the optional `on_error` sink is not used. The sink exists for entries that were accepted into the FIFO and therefore cannot report a later drain failure through the original call stack.

## Failure boundary

The send boundary separates two terminal outcomes. If `_send_method` raises while launching a queued entry, the frame was rejected by the local send path; the original exception is delivered to that entry's sink. If `_send_method` returns, the frame was handed to the connection output path. A close before the reply then makes the outcome unprovable.

`_transition_to_closed` calls `_fail_outstanding_rpcs` before dispatching `_on_channel_close` callbacks and before `_cleanup` replaces the `CallbackManager`. The active entry receives `pika.exceptions.RpcRequestOutcomeUnknown` because the broker may have processed it. Every still-queued entry receives `pika.exceptions.RpcRequestNotSent` because its frame never reached the connection. Both exceptions carry the closing reason as `reason` and `__cause__`; neither request is retried or resent in place.

For a normal `Channel.CloseOk`, the serial-completion pump clears `_active_rpc` before `Channel._on_closeok` transitions the channel to closed, so the completed close is not reported as an unknown outcome. When the broker sends `Channel.Close` while the client is already closing, `_drain_blocked_methods_on_remote_close` terminates drained non-close entries as not sent and uses a queued client `Channel.Close` to drive the meta-close transition.

## Scope

The queue mechanism and `on_error` parameter live on `Channel._rpc`, so every synchronous RPC shares the ordering and isolation guarantees. The public keyword is wired through `Channel.basic_qos`, the configuration-refresh entry point in the deciding scenario. Other public RPC methods keep their existing success-callback and channel-close contract; exposing per-item error sinks on every callback-bearing method is a separate API expansion.

The classification trusts the `Channel._send_method` boundary. In production that boundary is `Connection._send_method`, which marshals the frame before handing bytes to the adapter, so a marshal error is provably pre-write. A partial socket write inside an adapter is not separately observable here; if the send call raises, the pump treats it as a launch failure, while a later connection-loss close classifies an entry whose send call returned as outcome unknown.

The rejected shortcut is to catch a queued send exception and continue the pump without recording terminal failure for that entry. It preserves A and C success callbacks but leaves B with no visible outcome and no queue reconciliation, which is the original defect moved one layer down.
