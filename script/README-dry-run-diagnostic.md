# Dry-run observability diagnostic

Run from the repository root:

```sh
ruby script/diagnose_dry_run.rb
```

Optionally provide an output directory:

```sh
ruby script/diagnose_dry_run.rb path/to/output
```

The script creates isolated temporary projects and does not change RSpec's
default runner behavior. It:

1. Runs a real seed suite to create an `examples.txt` persistence file.
2. Copies that state into separate directories for `--dry-run` and a normal run.
3. Runs both entries through `--only-failures`, compares represented examples,
   JSON statuses, execution markers, persistence changes, and exit codes.
4. Runs both entries with a metadata filter that selects no examples.
5. Writes `report.json` and exits non-zero if the expected observations differ.

## Reading the observations

Selection question: "was this example selected?"

- Inspect `report.json` at `failed_rerun.<entry>.json_examples` and
  `failed_rerun.<entry>.json_summary.example_count`.
- A definition-time marker proves the spec file was loaded, not that an example
  was selected or executed.
- `--only-failures` uses the persistence file to narrow files; tag filters can
  still remove every candidate.

Execution question: "did this user code actually run?"

- Inspect `failed_rerun.<entry>.markers` and side effects produced by hooks or
  example bodies. The normal entry contains the outer context hook and target
  markers; the dry-run entry contains only the shared-example definition marker.
- The normal entry's exit code and JSON failure status reflect what executed.
- The zero-candidate entries load the spec file but execute no hooks or
  examples.

Do not treat a dry-run's synthetic `passed` example status, zero failures, or
exit code `0` as evidence that user code ran or that the target failure was
fixed. Use a normal run for that question.
