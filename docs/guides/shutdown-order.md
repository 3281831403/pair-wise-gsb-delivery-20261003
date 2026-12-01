# Shutdown order

By default,
[`ActorRegistry.stop_all()`][pykka.ActorRegistry.stop_all]
stops the actors in the reverse of the order they were started.
That is fine for simple programs,
but as soon as a consumer uses a dependee from its
[`on_stop()`][pykka.Actor.on_stop] hook,
for example by calling
[`ask()`][pykka.ActorRef.ask] on the dependee,
the start order may be the exact opposite of the order you need.

## Dependency ordered shutdown

Pass `dependencies` to [`stop_all()`][pykka.ActorRegistry.stop_all]
to describe which actor uses which other actor.
Each relation is a `(consumer, dependee)` pair.
A dependee is only asked to stop
after *all* of its consumers have terminated,
so a consumer can keep using its dependees right up until it stops.
Consumers that do not depend on each other are stopped in parallel,
so a slow branch does not hold up unrelated branches.

The relations can be given as an iterable of pairs,
or as a mapping from each consumer to its dependees.
A mapping value may be a single member or an iterable of members:

```py
pykka.ActorRegistry.stop_all(
    dependencies={
        a: [b],
        c: b,
    },
)
```

Each member may be an [`ActorRef`][pykka.ActorRef],
an [`Actor`][pykka.Actor],
an [`ActorProxy`][pykka.ActorProxy],
or a string holding the actor's URN or class name.

## Invalid dependency graphs

The relations are resolved and validated
before any stop request is sent to any actor.
If a relation refers to an actor that is not running,
if the graph contains a cycle,
or if the same relationship is described in conflicting ways,
[`stop_all()`][pykka.ActorRegistry.stop_all]
raises [`ActorRegistryDependencyError`][pykka.ActorRegistryDependencyError]
and leaves the registry untouched.

The exception carries the offending info
so you can point at exactly what needs fixing:

- `unknown_members`: relation members that are not running actors.
- `cycles`: dependency cycles, as the list of actors along each cycle.
- `conflicts`: relations that describe the same relationship in
  contradictory ways, including an actor depending on itself or two actors
  depending on each other.

## Protected dependees

If a consumer does not terminate,
for example because its stop request times out or raises,
its dependees are left running instead of being stopped.
The returned [`ActorRegistryStopResult`][pykka.ActorRegistryStopResult]
lists these actors in `blocked`,
and lists the consumers that failed in `failures`.
Unrelated branches are still stopped.
A consumer that was already stopped counts as terminated,
so its dependees are still stopped.

## Example

The following example has two consumers, `A` and `C`,
that both use `B` from their `on_stop()` hooks.
`B` is registered last,
so a default shutdown would stop it first and break both consumers.

```title="examples/dependency_shutdown.py"
--8<-- "examples/dependency_shutdown.py"
```

Running the example shows that `B` keeps answering
while `A` has stopped and `C` is still stopping,
and that `B` is only stopped once `C` is done too:

```console
$ uv run examples/dependency_shutdown.py
Registered order: ['Service', 'Service', 'Service']

Stopping C...
  C asks B answers ping
Stopping A...
  A asks B answers ping
Stopped A

A has stopped, C is still stopping, B answers: B answers ping

Stopped C
Stopping B...
Stopped B

Shutdown result: [True, True, True]
Registry after shutdown: []
```
