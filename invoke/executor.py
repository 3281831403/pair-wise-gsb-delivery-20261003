from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union

from .config import Config
from .exceptions import ScopeFailure, TaskError
from .parser import ParserContext, ParseResult
from .tasks import Call, Scope, Task
from .util import debug

if TYPE_CHECKING:
    from .collection import Collection
    from .runners import Result


class _ScopeEnter:
    """Internal event marker: a resource scope is about to be acquired."""

    def __init__(self, scope: "Scope") -> None:
        self.scope = scope

    def __repr__(self) -> str:
        return "<_ScopeEnter {!r}>".format(self.scope)


class _ScopeExit:
    """Internal event marker: a consumer has left a resource scope."""

    def __init__(self, scope: "Scope") -> None:
        self.scope = scope

    def __repr__(self) -> str:
        return "<_ScopeExit {!r}>".format(self.scope)


class _ScopedCall:
    """A task `.Call` paired with the resource scopes active around it."""

    def __init__(self, call: "Call", scopes: Tuple["Scope", ...]) -> None:
        self.call = call
        self.scopes = scopes

    def __repr__(self) -> str:
        return "<_ScopedCall {!r}, scopes={!r}>".format(
            self.call,
            [scope.name for scope in self.scopes],
        )


class Executor:
    """
    An execution strategy for Task objects.

    Subclasses may override various extension points to change, add or remove
    behavior.

    .. versionadded:: 1.0
    """

    def __init__(
        self,
        collection: "Collection",
        config: Optional["Config"] = None,
        core: Optional["ParseResult"] = None,
    ) -> None:
        """
        Initialize executor with handles to necessary data structures.

        :param collection:
            A `.Collection` used to look up requested tasks (and their default
            config data, if any) by name during execution.

        :param config:
            An optional `.Config` holding configuration state. Defaults to an
            empty `.Config` if not given.

        :param core:
            An optional `.ParseResult` holding parsed core program arguments.
            Defaults to ``None``.

        .. versionchanged:: 3.0
            The ``core`` attribute now defaults to an 'empty' `.ParseResult` if
            ``None`` was given.
        """
        self.collection = collection
        self.config = config if config is not None else Config()
        self.core = core if core is not None else ParseResult()

    def execute(
        self, *tasks: Union[str, Tuple[str, Dict[str, Any]], ParserContext]
    ) -> Dict["Task", "Result"]:
        """
        Execute one or more ``tasks`` in sequence.

        :param tasks:
            An all-purpose iterable of "tasks to execute", each member of which
            may take one of the following forms:

            **A string** naming a task from the Executor's `.Collection`. This
            name may contain dotted syntax appropriate for calling namespaced
            tasks, e.g. ``subcollection.taskname``. Such tasks are executed
            without arguments.

            **A two-tuple** whose first element is a task name string (as
            above) and whose second element is a dict suitable for use as
            ``**kwargs`` when calling the named task. E.g.::

                [
                    ('task1', {}),
                    ('task2', {'arg1': 'val1'}),
                    ...
                ]

            is equivalent, roughly, to::

                task1()
                task2(arg1='val1')

            **A `.ParserContext`** instance, whose ``.name`` attribute is used
            as the task name and whose ``.as_kwargs`` attribute is used as the
            task kwargs (again following the above specifications).

            .. note::
                When called without any arguments at all (i.e. when ``*tasks``
                is empty), the default task from ``self.collection`` is used
                instead, if defined.

        :returns:
            A dict mapping task objects to their return values.

            This dict may include pre- and post-tasks if any were executed. For
            example, in a collection with a ``build`` task depending on another
            task named ``setup``, executing ``build`` will result in a dict
            with two keys, one for ``build`` and one for ``setup``.

        .. versionadded:: 1.0
        """
        # Normalize input
        debug("Examining top level tasks {!r}".format([x for x in tasks]))
        calls = self.normalize(tasks)
        debug("Tasks (now Calls) with kwargs: {!r}".format(calls))
        # Obtain copy of directly-given tasks since they should sometimes
        # behave differently
        direct = list(calls)
        # Expand into an event stream of task calls plus resource-scope
        # entry/exit markers, then execute the stream with guaranteed cleanup.
        # Scope markers are planned on the unexpanded call tree so their
        # boundaries survive pre/post flattening and dedupe.
        events, post_calls = self.plan_scope_events(calls)
        results = {}
        # Active scope instances, each paired with its active consumer count.
        active: Dict[Scope, int] = {}
        # Scopes whose acquisition failed; their consumer events are skipped.
        dead: set = set()
        # First body/post failure encountered; never overwritten.
        primary: Optional[TaskError] = None
        # Independent (scope, call, cause) tuples from release tasks.
        cleanup_failures: List[Tuple[Scope, Call, BaseException]] = []
        # TODO: maybe clone initial config here? Probably not necessary,
        # especially given Executor is not designed to execute() >1 time at the
        # moment...
        for event in events:
            if isinstance(event, _ScopeEnter):
                scope = event.scope
                if scope in active:
                    active[scope] += 1
                    debug("Reusing active scope {!r}".format(scope))
                    continue
                if scope in dead:
                    continue
                active[scope] = 1
                debug("Acquiring scope {!r}".format(scope))
                try:
                    self._run_call(scope.acquire, direct, results)
                except Exception as exc:
                    # The resource was never obtained, so no release is owed.
                    debug(
                        "Scope {!r} acquisition failed: {!r}".format(
                            scope, exc
                        )
                    )
                    active.pop(scope, None)
                    dead.add(scope)
                    if primary is None:
                        primary = TaskError(
                            scope.acquire.task, "acquire", exc
                        )
                continue
            if isinstance(event, _ScopeExit):
                scope = event.scope
                if scope not in active or scope in dead:
                    # Acquisition failed earlier; nothing to release.
                    continue
                active[scope] -= 1
                if active[scope] > 0:
                    debug(
                        "Scope {!r} still in use ({} consumer(s))".format(
                            scope, active[scope]
                        )
                    )
                    continue
                active.pop(scope, None)
                debug("Releasing scope {!r}".format(scope))
                for release_call in scope.release:
                    try:
                        self._run_call(release_call, direct, results)
                    except Exception as exc:
                        debug(
                            "Scope {!r} release failed: {!r}".format(
                                scope, exc
                            )
                        )
                        cleanup_failures.append((scope, release_call, exc))
                continue
            call = event.call
            if any(scope in dead for scope in event.scopes):
                debug(
                    "Skipping {!r}; its scope was never acquired".format(call)
                )
                continue
            debug("Executing {!r}".format(call))
            phase = "post" if call in post_calls else "body"
            try:
                self._run_call(call, direct, results)
            except Exception as exc:
                debug("Call {!r} failed: {!r}".format(call, exc))
                if primary is None:
                    primary = TaskError(call.task, phase, exc)
                continue
        involved_scopes = any(
            isinstance(event, (_ScopeEnter, _ScopeExit)) for event in events
        )
        if involved_scopes and (
            primary is not None or cleanup_failures
        ):
            raise ScopeFailure(primary, cleanup_failures)
        if primary is not None:
            # No resource scope was involved; preserve historical behavior by
            # letting the original task exception propagate unchanged.
            raise primary.cause
        return results

    def _run_call(
        self,
        call: "Call",
        direct: List["Call"],
        results: Dict["Task", "Result"],
    ) -> Any:
        autoprint = call in direct and call.autoprint
        # Hand in reference to our config, which will preserve user
        # modifications across the lifetime of the session.
        config = self.config
        # But make sure we reset its task-sensitive levels each time
        # (collection & shell env)
        # TODO: load_collection needs to be skipped if task is anonymous
        # (Fabric 2 or other subclassing libs only)
        collection_config = self.collection.configuration(call.called_as)
        config.load_collection(collection_config)
        config.load_shell_env()
        debug("Finished loading collection & shell env configs")
        # Get final context from the Call (which will know how to generate
        # an appropriate one; e.g. subclasses might use extra data from
        # being parameterized), handing in this config for use there.
        context = call.make_context(config, core_parse_result=self.core)
        args = (context, *call.args)
        result = call.task(*args, **call.kwargs)
        if autoprint:
            print(result)
        # TODO: handle the non-dedupe case / the same-task-different-args
        # case, wherein one task obj maps to >1 result.
        results[call.task] = result
        return result

    def normalize(
        self,
        tasks: Tuple[
            Union[str, Tuple[str, Dict[str, Any]], ParserContext], ...
        ],
    ) -> List["Call"]:
        """
        Transform arbitrary task list w/ various types, into `.Call` objects.

        See docstring for `~.Executor.execute` for details.

        .. versionadded:: 1.0
        """
        calls = []
        for task in tasks:
            name: Optional[str]
            if isinstance(task, str):
                name = task
                kwargs = {}
            elif isinstance(task, ParserContext):
                name = task.name
                kwargs = task.as_kwargs
            else:
                name, kwargs = task
            c = Call(self.collection[name], kwargs=kwargs, called_as=name)
            calls.append(c)
        if not tasks and self.collection.default is not None:
            calls = [Call(self.collection[self.collection.default])]
        return calls

    def dedupe(self, calls: List["Call"]) -> List["Call"]:
        """
        Deduplicate a list of `tasks <.Call>`.

        :param calls: An iterable of `.Call` objects representing tasks.

        :returns: A list of `.Call` objects.

        .. versionadded:: 1.0
        """
        deduped = []
        debug("Deduplicating tasks...")
        for call in calls:
            if call not in deduped:
                debug("{!r}: no duplicates found, ok".format(call))
                deduped.append(call)
            else:
                debug("{!r}: found in list already, skipping".format(call))
        return deduped

    def expand_calls(self, calls: List["Call"]) -> List["Call"]:
        """
        Expand a list of `.Call` objects into a near-final list of same.

        The default implementation of this method simply adds a task's
        pre/post-task list before/after the task itself, as necessary.

        Subclasses may wish to do other things in addition (or instead of) the
        above, such as multiplying the `calls <.Call>` by argument vectors or
        similar.

        .. versionadded:: 1.0
        """
        ret = []
        for call in calls:
            # Normalize to Call (this method is sometimes called with pre/post
            # task lists, which may contain 'raw' Task objects)
            if isinstance(call, Task):
                call = Call(call)
            debug("Expanding task-call {!r}".format(call))
            # TODO: this is where we _used_ to call Executor.config_for(call,
            # config)...
            # TODO: now we may need to preserve more info like where the call
            # came from, etc, but I feel like that shit should go _on the call
            # itself_ right???
            # TODO: we _probably_ don't even want the config in here anymore,
            # we want this to _just_ be about the recursion across pre/post
            # tasks or parameterization...?
            ret.extend(self.expand_calls(call.pre))
            ret.append(call)
            ret.extend(self.expand_calls(call.post))
        return ret

    def plan_scope_events(
        self, calls: List["Call"]
    ) -> Tuple[List[Any], List["Call"]]:
        """
        Turn the requested call tree into a scope-aware execution stream.

        The returned stream interleaves `_ScopeEnter` / `_ScopeExit` markers
        around the calls that consume each declared `.Scope`, while regular
        task calls are wrapped in `_ScopedCall` (recording which scopes are
        active at that point). A scope shared by several consumers gets one
        enter marker per consumer, but its reference count ensures release
        runs only after the last consumer leaves.

        Pre/post expansion and dedupe (matching the historical flat behavior)
        are applied to the regular task calls within this walk, so scope
        boundaries are not lost during flattening.

        The second return value lists calls that originate from a task's
        ``post`` list, used to label failure phases accurately.
        """
        try:
            dedupe = self.config.tasks.dedupe
        except AttributeError:
            dedupe = True
        events: List[Any] = []
        post_calls: List["Call"] = []
        seen: List["Call"] = []
        # Flatten first, remembering the scopes active around each call and
        # whether the call is a post-task. Markers are then inserted based on
        # first/last occurrence, so a shared scope spans every consumer while
        # still releasing in LIFO order for nested scopes.
        flat: List[Tuple["Call", Tuple["Scope", ...], bool]] = []

        def walk(
            stream: List[Any],
            active: Tuple["Scope", ...],
            is_post: bool = False,
        ) -> Tuple["Scope", ...]:
            # Returns the scopes introduced within this stream that must stay
            # alive for the enclosing host region (scopes opened by pre-tasks).
            introduced: Tuple["Scope", ...] = ()
            for item in stream:
                if isinstance(item, Task):
                    item = Call(item)
                if isinstance(item, Scope):
                    scope = item
                    walk([scope.acquire], active + (scope,))
                    if scope not in active and scope not in introduced:
                        introduced += (scope,)
                    continue
                if dedupe and item in seen:
                    debug("{!r}: found in list already, skipping".format(item))
                    continue
                seen.append(item)
                entered = tuple(
                    scope
                    for scope in item.task.scopes
                    if scope not in active
                )
                walk(item.pre, active + entered)
                # Even when a pre-task is deduped away here, scopes it would
                # have opened remain active for this host region.
                pre_scopes = self._scope_closure(item.pre)
                current = active + entered + tuple(
                    scope
                    for scope in pre_scopes
                    if scope not in active and scope not in entered
                )
                flat.append((item, current, is_post))
                if is_post and item not in post_calls:
                    post_calls.append(item)
                walk(item.post, current, is_post=True)
                introduced += tuple(
                    scope
                    for scope in entered
                    if scope not in introduced
                )
            return introduced

        walk(calls, ())
        # First/last flat index at which each scope is active.
        first_index: Dict[Scope, int] = {}
        last_index: Dict[Scope, int] = {}
        for index, (_, active_scopes, _) in enumerate(flat):
            for scope in active_scopes:
                if scope not in first_index:
                    first_index[scope] = index
                last_index[scope] = index
        for index, (call_obj, active_scopes, _) in enumerate(flat):
            entering = [
                scope
                for scope in active_scopes
                if first_index[scope] == index
            ]
            for scope in entering:
                events.append(_ScopeEnter(scope))
            events.append(_ScopedCall(call_obj, active_scopes))
            exiting = [
                scope
                for scope in active_scopes
                if last_index[scope] == index
            ]
            for scope in reversed(exiting):
                events.append(_ScopeExit(scope))
        return events, post_calls

    def _scope_closure(self, stream: List[Any]) -> Tuple["Scope", ...]:
        """
        Collect every `.Scope` opened anywhere within ``stream``'s task tree.

        Used to keep a host task inside scopes whose acquiring pre-task is
        deduped away at the host's own position (because an earlier consumer
        already ran that pre-task).
        """
        found: Tuple["Scope", ...] = ()
        for item in stream:
            if isinstance(item, Task):
                item = Call(item)
            if isinstance(item, Scope):
                if item not in found:
                    found += (item,)
                nested = self._scope_closure([item.acquire])
            else:
                nested = self._scope_closure(
                    list(item.pre) + list(item.post)
                )
                nested += tuple(item.task.scopes)
            for scope in nested:
                if scope not in found:
                    found += (scope,)
        return found
