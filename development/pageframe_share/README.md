# Page-frame sharing capture

`pageframe_share.c` is a small Linux fixture for checking whether identical
virtual memory ranges really use the same physical page.  It prints the parent
PID, child PID, and four target virtual addresses before the child reaches its
first checkpoint.

## What the fixture makes visible

- `shared`: written once before `fork`, inherited copy-on-write.
- `control`: the child unmaps the inherited page and maps that same virtual
  address again with the same byte value.  The VMA and content match the
  parent, but the physical page does not.
- `kept`: inherited copy-on-write and never written by the child, so it remains
  shared through the pre-exit checkpoint.
- `unresident`: mapped but never touched, so it has no populated page-table
  entry.

The child writes a changed value to `shared` and then writes the original value
back.  Writing back does not undo the copy-on-write split: the second sample
must still report a different frame.  The same is done to `control`.

## Build and run

Inside the guest:

```sh
gcc -g -O0 -o pageframe_share pageframe_share.c
gdb -q -x pageframe_share.gdb --args ./pageframe_share
```

The GDB script records each resume and stop time in `gdb-pageframe.log`.
At each `SIGSTOP`, take one QEMU sample before resuming:

1. `shared-and-control`: `shared` and `kept` are shared; `control` is split
   despite equal content; `unresident` is not resident.
2. `after-write-back`: `shared` and `control` are split even though their bytes
   match the original value; `kept` is still shared.
3. `before-exit`: independently re-check the still-shared `kept` relation.
4. `after-exit`: the child PID is gone; the sample must not inherit the old
   child frame from `before-exit`.

Use QEMU's monitor or QMP to capture the current guest RAM, for example:

```text
dump-guest-memory -p /tmp/pageframe-1.elf
```

or, for raw physical memory:

```text
pmemsave 0 0x70000000 /tmp/pageframe-1.raw
```

Record the GDB stop time alongside each sample path so the report can be tied
to the exact stop point.

## Analyze one sample

Run the page-frame view against one image and the addresses printed by the
fixture:

```sh
vol -f pageframe-1.elf linux.proc.PageFrames \
    --pid PARENT_PID CHILD_PID \
    --address SHARED CONTROL KEPT UNRESIDENT
```

`Mapping=present` with equal `PFN` values is a same-image `Relation=shared`.
Different PFNs produce `Relation=split`.  A non-present PTE produces
`Mapping=not-resident` and is never counted as shared.  A parent entry that
points at page-table bytes absent from the dump produces
`Mapping=missing-page-table` and `Relation=unconfirmed`.

The report is intentionally scoped to one image.  PFNs from separate QEMU
samples are not directly comparable.  Run the plugin separately for each
capture; for the post-exit capture the old child PID must appear as
`process-not-found`, not as a frame copied from the earlier report.

The original `linux.proc.Maps` view is unchanged and can still be run on its
own.  `PageFrames` translates only the requested pages for the selected PIDs;
it does not walk each process's complete VMA list or scan its full address
space.
