from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Iterator,
    List,
    Optional,
    Tuple,
    Union,
)

from .config import Config
from .exceptions import ExecutionFailure
from .parser import ParserContext, ParseResult
from .tasks import Call, Task
from .util import debug

if TYPE_CHECKING:
    from .collection import Collection
    from .runners import Result


@dataclass
class CallResult:
    """
    The outcome of executing a single `.Call`.

    One of these is recorded for every call that actually runs, and the same
    instance is shared by every request (including deduped pre/post tasks and
    aliases) that resolved to that call.

    :param call: The concrete `.Call` that was executed.
    :param value: The value returned by the task body.
    :param pre: `.CallResult` objects for the call's executed pre-tasks, in
        run order.
    :param post: `.CallResult` objects for the call's executed post-tasks, in
        run order.

    .. versionadded:: 3.1
    """

    call: "Call"
    value: Any = None
    pre: List["CallResult"] = field(default_factory=list)
    post: List["CallResult"] = field(default_factory=list)

    @property
    def task(self) -> "Task":
        """The `.Task` object underlying this call."""
        return self.call.task

    @property
    def kwargs(self) -> Dict[str, Any]:
        """The keyword arguments the task was called with."""
        return self.call.kwargs

    @property
    def args(self) -> Tuple[Any, ...]:
        """The task's positional arguments, excluding its `.Context`."""
        return self.call.args

    def __repr__(self) -> str:
        return "<CallResult {!r} => {!r}>".format(self.call, self.value)


class ResultMap:
    """
    Ordered, dual-view container of `.CallResult` objects.

    New code can iterate over or index this object by `.Call` to inspect each
    explicit request (calls with unhashable arguments such as lists or dicts
    are matched by equality, so callers never need hashable types). Existing
    code that only ever read the last result for a `.Task` object can keep
    indexing with task objects exactly like the plain dict returned by older
    Invoke versions.

    .. versionadded:: 3.1
    """

    def __init__(self, results: Optional[List[CallResult]] = None) -> None:
        self._results: List[CallResult] = list(results or [])

    def add(self, result: CallResult) -> None:
        """Record ``result`` in execution order.

        One entry is kept per actual execution; call-level deduplication is
        the executor's responsibility, so repeated calls only collapse when
        that behavior is enabled.
        """
        self._results.append(result)

    def _find(self, key: object) -> Optional[CallResult]:
        for result in self._results:
            if key is result.call or (
                isinstance(key, Call) and key == result.call
            ):
                return result
        return None

    def __getitem__(self, key: object) -> Any:
        # Call (or anything comparing equal to one) yields the rich record.
        result = self._find(key)
        if result is not None:
            return result
        if isinstance(key, Task):
            # Backward-compatible, last-wins task lookup returning bare value.
            for result in reversed(self._results):
                if result.task == key:
                    return result.value
        raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        if self._find(key) is not None:
            return True
        if isinstance(key, Task):
            return any(result.task == key for result in self._results)
        return False

    def __iter__(self) -> Iterator["Task"]:
        seen = set()
        ordered = []
        for result in self._results:
            task = result.task
            if task not in seen:
                seen.add(task)
                ordered.append(task)
        return iter(ordered)

    def __len__(self) -> int:
        return len(self._results)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, ResultMap):
            return self._results == other._results
        if isinstance(other, dict):
            # Emulate the historical plain-dict, task -> last value mapping.
            return self.to_dict() == other
        return NotImplemented

    def __ne__(self, other: object) -> bool:
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    def __repr__(self) -> str:
        return "<ResultMap: {!r}>".format(self._results)

    def get(self, key: object, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def keys(self) -> List["Task"]:
        """Task objects, in first-seen order (mirrors historical dict keys)."""
        return list(self)

    def values(self) -> List[Any]:
        """Bare return values, one per executed call, in run order."""
        return [result.value for result in self._results]

    def items(self) -> List[Tuple["Task", Any]]:
        """Task -> last value pairs (mirrors the historical dict items)."""
        return list(self.to_dict().items())

    def calls(self) -> List[CallResult]:
        """All `.CallResult` records, in execution order."""
        return list(self._results)

    def to_dict(self) -> Dict["Task", Any]:
        """Plain ``{task: last_value}`` dict matching the legacy type."""
        legacy: Dict["Task", Any] = {}
        for result in self._results:
            legacy[result.task] = result.value
        return legacy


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
    ) -> ResultMap:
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
            A `.ResultMap` holding one `.CallResult` per call that actually
            ran, keyable both by `.Call` (to inspect each explicit request and
            its pre/post calls) and, for backward compatibility, by `.Task`
            (returning that task's last return value, as the old plain dict
            did).

            Running the same task with different arguments therefore yields
            separate `.CallResult` entries instead of one overwriting the
            other, while a shared pre/post task that was deduplicated is still
            executed once and linked from every caller.

        :raises `.ExecutionFailure`:
            If a task body raises. The exception carries the partial
            `.ResultMap` of everything that ran beforehand plus the explicit
            calls that had not run yet.

        .. versionadded:: 1.0
        .. versionchanged:: 3.1
            Returns a `.ResultMap` keyed per call (in addition to the legacy
            per-task view) and surfaces partial results / not-run calls on
            failure via `.ExecutionFailure`.
        """
        # Normalize input
        debug("Examining top level tasks {!r}".format([x for x in tasks]))
        calls = self.normalize(tasks)
        debug("Tasks (now Calls) with kwargs: {!r}".format(calls))
        # Obtain copy of directly-given tasks since they should sometimes
        # behave differently
        direct = list(calls)
        # Expand pre/post tasks
        # TODO: may make sense to bundle expansion & deduping now eh?
        expanded = self.expand_calls(calls)
        # Get some good value for dedupe option, even if config doesn't have
        # the tree we expect. (This is a concession to testing.)
        try:
            dedupe = self.config.tasks.dedupe
        except AttributeError:
            dedupe = True
        # Dedupe across entire run now that we know about all calls in order
        calls = self.dedupe(expanded) if dedupe else expanded
        # Execute
        results = ResultMap()
        # Maps each concrete Call to its recorded CallResult so deduped
        # duplicates and pre/post links resolve to the single real execution.
        executed: Dict[int, CallResult] = {}
        # TODO: maybe clone initial config here? Probably not necessary,
        # especially given Executor is not designed to execute() >1 time at the
        # moment...
        for call in calls:
            autoprint = call in direct and call.autoprint
            debug("Executing {!r}".format(call))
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
            try:
                result = call.task(*args, **call.kwargs)
            except Exception as error:
                # Anything directly requested that never produced a record,
                # including the failing call itself, is reported as not run.
                not_run = [
                    pending
                    for pending in direct
                    if id(pending) not in executed
                ]
                raise ExecutionFailure(
                    original=error, results=results, not_run=not_run
                ) from error
            if autoprint:
                print(result)
            record = CallResult(call=call, value=result)
            results.add(record)
            executed[id(call)] = record
        # Resolve pre/post links now that every hook has had a chance to run;
        # post-tasks in particular execute after their parent call.
        for record in results.calls():
            record.pre = self._linked_results(record.call.pre, executed)
            record.post = self._linked_results(record.call.post, executed)
        return results

    def _linked_results(
        self,
        hooks: List[Union["Call", "Task"]],
        executed: Dict[int, CallResult],
    ) -> List[CallResult]:
        """
        Resolve a call's pre/post hooks to their actual `.CallResult` objects.

        Hooks are looked up by identity first and then `.Call` equality, so a
        deduplicated (or aliased) hook links to the one call that truly ran.
        Hooks expand transitively to their own pre/post calls.
        """
        linked: List[CallResult] = []
        for hook in hooks:
            hook_call = Call(hook) if isinstance(hook, Task) else hook
            record = executed.get(id(hook_call))
            if record is None:
                for candidate_id, candidate in executed.items():
                    if candidate.call == hook_call:
                        record = candidate
                        break
            if record is not None and record not in linked:
                linked.append(record)
        return linked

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
