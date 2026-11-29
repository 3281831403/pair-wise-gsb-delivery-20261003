"""Reproducible Dulwich stash diagnostic.

Scenario A (success): file staged from base, then modified unstaged;
stash_push -> inspect stash commit/parents blobs -> stash_pop from clean
base -> verify index, worktree, stash list item by item.

Scenario B (conflict): same push, then a *commit* of a different version
of the same line, then pop. Record return/exception, HEAD, index status,
and whether the stash entry survived.

Run:  .venv/Scripts/python.exe stash_diagnostic.py
"""

import os
import shutil
import tempfile
import traceback

# Deterministic identity for every commit dulwich creates (incl. the
# dangling "Index stash" commit). get_user_identity() consults these
# before config, and _get_default_identity() needs USER/EMAIL as a
# last-resort fallback on hosts without a passwd database.
for _k, _v in (
    ("GIT_COMMITTER_NAME", "Diag"),
    ("GIT_COMMITTER_EMAIL", "diag@example.com"),
    ("GIT_AUTHOR_NAME", "Diag"),
    ("GIT_AUTHOR_EMAIL", "diag@example.com"),
    ("USER", "diag"),
    ("EMAIL", "diag@example.com"),
):
    os.environ.setdefault(_k, _v)

from dulwich import porcelain
from dulwich.repo import Repo
from dulwich.stash import Stash

FILENAME = "demo.txt"
BASE = b"base\n"
STAGED = b"staged\n"
UNSTAGED = b"unstaged\n"
OTHER = b"other\n"

AUTHOR = b"Diag <diag@example.com>"


def section(title):
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


def make_repo():
    path = tempfile.mkdtemp(prefix="dulwich-stash-diag-")
    repo = porcelain.init(path)
    # deterministic identity, independent of user/global config
    cfg = repo.get_config()
    cfg.set((b"user",), b"name", b"Diag")
    cfg.set((b"user",), b"email", b"diag@example.com")
    cfg.write_to_path()
    return path, repo


def write_file(repo, data):
    with open(os.path.join(repo.path, FILENAME), "wb") as f:
        f.write(data)


def read_file(repo):
    with open(os.path.join(repo.path, FILENAME), "rb") as f:
        return f.read()


def commit_all(repo, message):
    porcelain.add(repo, FILENAME)
    return porcelain.commit(
        repo, message=message, author=AUTHOR, committer=AUTHOR
    )


def tree_blob(repo, commit_sha, name=FILENAME.encode()):
    """Blob sha of `name` in the tree of commit `commit_sha`."""
    commit = repo[commit_sha]
    tree = repo[commit.tree]
    mode, sha = tree[name]
    return sha


def blob_text(repo, sha):
    return repo[sha].data


def index_state(repo):
    """Readable index snapshot: {path: (stage, sha, worktree-bytes-match)}."""
    idx = repo.open_index()
    out = {}
    for path, entry in idx.items():
        sha = entry.sha if hasattr(entry, "sha") else entry[-1].sha
        stage_attr = getattr(entry, "stage", 0)
        stage = stage_attr() if callable(stage_attr) else stage_attr
        out[path.decode()] = (stage, sha.decode())
    return out


def stash_overview(repo):
    stash = Stash.from_repo(repo)
    entries = stash.stashes()
    print(f"  stash entries: {len(entries)}")
    for i, e in enumerate(entries):
        print(f"    stash@{{{i}}}: old={e.old_sha.decode()[:8]} "
              f"new={e.new_sha.decode()[:8]} msg={e.message!r}")
    return entries


def describe_stash_commit(repo, stash_sha):
    """Explain which blob each parent/tree of the stash commit carries."""
    section("Stash object anatomy (where each blob comes from)")
    stash_commit = repo[stash_sha]
    print(f"  stash commit : {stash_sha.decode()[:8]}  msg={stash_commit.message!r}")
    head_sha = repo.refs[b"HEAD"]
    p = stash_commit.parents
    print(f"  parents[0]   : {p[0].decode()[:8]}  (base commit the stash sits on)")
    if len(p) > 1:
        print(f"  parents[1]   : {p[1].decode()[:8]}  (dangling 'Index stash' commit)")
    print(f"  HEAD         : {head_sha.decode()[:8]}  (unchanged by push)")

    head_blob = tree_blob(repo, head_sha)
    stash_blob = tree_blob(repo, stash_sha)
    idx_blob = tree_blob(repo, p[1]) if len(p) > 1 else None

    print(f"  HEAD  tree blob : {head_blob.decode()[:8]} = {blob_text(repo, head_blob)!r}"
          "   <- content that came from the last commit")
    if idx_blob:
        print(f"  index tree blob: {idx_blob.decode()[:8]} = {blob_text(repo, idx_blob)!r}"
              "   <- content that was STAGED (git add)")
    print(f"  stash tree blob: {stash_blob.decode()[:8]} = {blob_text(repo, stash_blob)!r}"
          "   <- content read from the WORKING FILE (unstaged)")
    print("  => stash commit tree = worktree state; parents[1] tree = index state;")
    print("     parents[0] = HEAD at push time (base for any future merge).")


def build_stash(repo):
    """base commit -> staged edit -> unstaged edit -> stash_push."""
    write_file(repo, BASE)
    base_sha = commit_all(repo, b"base")
    write_file(repo, STAGED)
    porcelain.add(repo, FILENAME)          # staged
    write_file(repo, UNSTAGED)             # unstaged, worktree only
    print(f"  pre-push : HEAD={base_sha.decode()[:8]} "
          f"index={index_state(repo)} worktree={read_file(repo)!r}")
    porcelain.stash_push(repo)             # <-- stock logic, untouched
    print(f"  post-push: worktree={read_file(repo)!r} index={index_state(repo)}")
    return base_sha


def scenario_success():
    section("SCENARIO A: push then pop from a clean base")
    path, repo = make_repo()
    try:
        base_sha = build_stash(repo)
        entries = stash_overview(repo)
        describe_stash_commit(repo, entries[0].new_sha)

        head_before = repo.refs[b"HEAD"]
        result = porcelain.stash_pop(repo)  # <-- stock logic, untouched
        section("SCENARIO A: post-pop verification")
        print(f"  pop returned : {result!r}")
        print(f"  HEAD before  : {head_before.decode()[:8]}")
        print(f"  HEAD after   : {repo.refs[b'HEAD'].decode()[:8]}  (must be equal)")
        idx = index_state(repo)
        print(f"  index        : {idx}")
        staged_blob = blob_text(repo, idx[FILENAME][1].encode())
        print(f"  index blob   : {staged_blob!r}  (expect {STAGED!r} = staged content)")
        print(f"  worktree     : {read_file(repo)!r}  (expect {UNSTAGED!r} = unstaged content)")
        print(f"  HEAD tree    : {blob_text(repo, tree_blob(repo, repo.refs[b'HEAD']))!r}"
              "  (expect base)")
        stash_overview(repo)
        status = porcelain.status(repo)
        print(f"  porcelain.status: staged={status.staged} unstaged={status.unstaged} "
              f"untracked={status.untracked}")
        ok = (read_file(repo) == UNSTAGED and staged_blob == STAGED
              and repo.refs[b"HEAD"] == base_sha and len(Stash.from_repo(repo)) == 0)
        print(f"  SCENARIO A VERDICT: {'PASS' if ok else 'FAIL'}")
    finally:
        shutil.rmtree(path, ignore_errors=True)


def scenario_conflict():
    section("SCENARIO B: pop after HEAD moved (same line changed upstream)")
    path, repo = make_repo()
    try:
        build_stash(repo)
        entries = stash_overview(repo)
        stash_sha = entries[0].new_sha
        describe_stash_commit(repo, stash_sha)

        # upstream moves: commit a *different* version of the same line
        write_file(repo, OTHER)
        new_head = commit_all(repo, b"conflicting upstream change")
        print(f"\n  upstream committed {OTHER!r}; HEAD={new_head.decode()[:8]}")

        head_before = repo.refs[b"HEAD"]
        n_stash_before = len(Stash.from_repo(repo))
        result, exc = None, None
        try:
            result = porcelain.stash_pop(repo)  # <-- stock logic, untouched
        except Exception:
            exc = traceback.format_exc()
        section("SCENARIO B: pop outcome")
        print(f"  returned     : {result!r}")
        print(f"  exception    : {exc or 'None'}")
        print(f"  HEAD before  : {head_before.decode()[:8]}")
        print(f"  HEAD after   : {repo.refs[b'HEAD'].decode()[:8]}")
        print(f"  stash entries: {n_stash_before} -> {len(Stash.from_repo(repo))}")
        print(f"  index        : {index_state(repo)}")
        print(f"  worktree     : {read_file(repo)!r}")
        print(f"  HEAD tree    : {blob_text(repo, tree_blob(repo, repo.refs[b'HEAD']))!r}")
        status = porcelain.status(repo)
        print(f"  porcelain.status: staged={status.staged} unstaged={status.unstaged} "
              f"untracked={status.untracked}")
        print(f"  NOTE: stash commit {stash_sha.decode()[:8]} still exists in the")
        print(f"        object store even though the reflog entry was dropped;")
        print(f"        recovery is possible via that sha until gc.")
    finally:
        shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    scenario_success()
    scenario_conflict()
