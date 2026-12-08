# Trust Audit for Named Declarations

Lean accepts a declaration as long as it elaborates. A proof closed with `sorry` only emits a
warning, and a declaration with no warning of its own can still be vacuous because it depends on
another declaration that contains a placeholder. Checking only the source text of the target is
not enough: the relevant declaration may live in another module that is already compiled, and the
project may also contain unrelated unfinished declarations.

`DeclarationTrustAudit` answers the narrower question for one named declaration: **is its
transitive dependency closure fully accounted for, or does it reach a placeholder, an uninspected
external reference, or an unfinished scan?** Regular syntax checking through `server.run` remains
unchanged.

## Setup

```python
from lean_interact import LeanREPLConfig, LeanServer
from lean_interact.project import LocalProject
from lean_interact.trust import DeclarationTrustAudit, TrustStatus

config = LeanREPLConfig(project=LocalProject(directory="path/to/project"))
server = LeanServer(config)

audit = DeclarationTrustAudit(
    server,
    # Assumptions the caller explicitly accepts as trusted.
    trusted_axioms={"MyProject.trusted_white_list"},
)
```

The audit elaborates each project source file once with declaration extraction enabled and caches
the resulting dependency graph. It does not modify project files.

## Query one declaration

```python
result = audit.check("MyProject.main")

if result.status is TrustStatus.DEPENDS_ON_PLACEHOLDER:
    for path in result.placeholder_paths:
        print(" -> ".join(path.nodes))
```

The path starts at the queried declaration and ends at the declaration whose own proof contains
`sorry` / `admit`. This is reported even when the target declaration itself has no warning.

Statuses:

- `TRUSTED`: every reachable project declaration is complete, and any referenced assumptions are
  whitelisted.
- `DEPENDS_ON_PLACEHOLDER`: the closure reaches a placeholder proof. `placeholder_paths` exposes
  the full chain.
- `UNVERIFIED`: no placeholder was found, but the closure reachable from the target contains an
  external reference or an unreadable file. `unverified_paths` still contains the concrete chain
  that could be determined.
- `NOT_FOUND`: the requested declaration is not declared in any audited project file.
- `UNKNOWN`: the audit could not complete for the affected closure, for example because a source
  file elaboration timed out.

Short names are resolved with the referrer's namespace, so a helper in another namespace with the
same short name is not accidentally implicated.

## Batch checks

`check_many` uses the same scan and the same cached node closures. Checking several targets that
share dependencies does not re-elaborate the project or re-walk the shared closure for every
target.

```python
results = audit.check_many(
    ["MyProject.main", "MyProject.helper", "MyProject.length_lemma"]
)
```

## Refresh after editing

Source signatures are checked lazily, so replacing a placeholder with a real proof is picked up by
the next query. The next verdict reflects the new kernel-checked source, and the project can still
be checked independently with `server.run`.

```python
# Optional explicit refresh, especially for long-lived audits:
audit.scan(force=True)
assert audit.check("MyProject.main").status is TrustStatus.TRUSTED
```

Use `audit.scan_report()` to inspect per-file timeouts, read errors, and Lean errors behind an
`UNKNOWN` or `UNVERIFIED` result.
