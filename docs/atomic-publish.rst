Atomic publication with operation credentials
=============================================

`portalocker.open_atomic` writes a complete temporary file beside the
destination and publishes it with an operation that refuses an existing
target. Publication failure keeps the complete staging file and names its
location on the raised error.

That primitive does not itself decide whether a later submission is a retry
of the same logical operation or a different publisher that happens to write
the same bytes. `portalocker.AtomicPublishCoordinator` adds an explicit
identity-based collaboration layer. Give every attempt for one logical
publication the same stable ``operation_id``:

.. code-block:: python

    import portalocker

    result = portalocker.publish_atomic(
        'manifests/release.json',
        operation_id='release-2026-12-08-001',
        record_directory='state/publish-records',
        payload=manifest_bytes,
    )

    if result.status is portalocker.PublishStatus.PUBLISHED:
        print('published at', result.target)
    elif result.status is portalocker.PublishStatus.RECOVERED:
        print('previous conclusion at', result.target)
    elif result.status is portalocker.PublishStatus.CONFLICT:
        print('destination owned by another operation', result.target)
        print('preserved evidence', result.credential.staging)
    else:
        print('manual review required', result.reason)

A successful result contains a `portalocker.PublishCredential`. The credential
binds the operation identity to the absolute target and parent paths and to
the device/inode identities observed for the published file and any preserved
staging file. Recovery verifies those identities on disk. It never compares
payload bytes to infer success and never follows a moved or replaced parent
into a new destination.

The local JSON record is written atomically in ``record_directory`` and is
protected by a per-operation lock. The credential object is also portable:
it can be passed to a later coordinator as ``credential=`` when the local
record directory is unavailable. If the bound parent or file identity changed,
or a recorded staging name now refers to a different file identity, the
result is ``PublishStatus.MANUAL_REVIEW`` instead of publishing or adopting
the current path.

For low-level use without the coordinator, continue to use
`portalocker.open_atomic`. Its no-overwrite guarantee and preserved staging
behavior remain unchanged.
