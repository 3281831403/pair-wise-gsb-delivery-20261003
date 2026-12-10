"""Public window-update API for overlap-safe native DOF edits."""

from .local_window_update import (
    DEFAULT_CHUNK_BYTES,
    WindowUpdate,
    WindowUpdateError,
    LocalFieldUpdater,
    WindowTransaction,
    WindowUpdater,
    SafeWindowUpdater,
    as_window_array,
    commit_prepared,
    install_local_window_update_methods,
    local_field_transaction,
    observe_windows,
    snapshot_windows,
    update_local_fields,
    update_local_windows,
    update_overlapping_windows,
    update_window_views,
    update_windows,
    safe_update,
    safe_update_windows,
    apply_window_updates,
    commit_window_updates,
    window_observations,
)

UpdateLocalFields = update_local_fields
UpdateLocalWindows = update_local_windows
UpdateWindows = update_windows
SafeUpdateWindows = safe_update_windows
CommitWindowUpdates = commit_window_updates
SafeUpdate = safe_update
LocalWindowUpdater = LocalFieldUpdater
WindowUpdateManager = LocalFieldUpdater

__all__ = [
    "DEFAULT_CHUNK_BYTES",
    "WindowUpdate",
    "WindowUpdateError",
    "LocalFieldUpdater",
    "WindowTransaction",
    "WindowUpdater",
    "SafeWindowUpdater",
    "as_window_array",
    "commit_prepared",
    "install_local_window_update_methods",
    "local_field_transaction",
    "observe_windows",
    "snapshot_windows",
    "update_local_fields",
    "update_local_windows",
    "update_overlapping_windows",
    "update_window_views",
    "update_windows",
    "safe_update",
    "safe_update_windows",
    "apply_window_updates",
    "commit_window_updates",
    "window_observations",
    "UpdateLocalFields",
    "UpdateLocalWindows",
    "UpdateWindows",
    "SafeUpdateWindows",
    "CommitWindowUpdates",
    "SafeUpdate",
    "LocalWindowUpdater",
    "WindowUpdateManager",
]
