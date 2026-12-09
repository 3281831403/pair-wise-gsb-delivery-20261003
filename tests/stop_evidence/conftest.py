import os
import uuid


def writable_file_path(prefix: str = "stop-evidence") -> str:
    """Return a unique file path inside a sandbox-writable root.

    The sandbox in this environment permits new files directly inside the
    configured writable roots but not files inside newly created
    subdirectories, so the helper intentionally does not create a directory.
    """

    root = os.environ.get("STOP_EVIDENCE_TMP") or os.getcwd()
    return os.path.join(root, "%s-%s.jsonl" % (prefix, uuid.uuid4().hex))
