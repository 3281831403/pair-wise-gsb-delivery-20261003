Overlay Filesystem
==================

An :class:`~fs.overlayfs.OverlayFS` combines two filesystems into one
unified view: a *lower* filesystem that is treated as read-only, and an
*upper* filesystem that absorbs every write.

Reads are served from the upper filesystem first and fall back to the
lower one. When a resource is removed through the view, a *whiteout*
marker is recorded instead of physically deleting the lower copy. The
marker hides the resource from every query on that mount (existence
checks, reads, directory scans and metadata lookups), while the lower
filesystem stays untouched so that other views keep seeing the original
data. Re-creating a path with the same name clears its whiteout, and a
re-created directory starts empty rather than resurrecting descendants
that were never re-added.

.. autoclass:: fs.overlayfs.OverlayFS
    :members:
