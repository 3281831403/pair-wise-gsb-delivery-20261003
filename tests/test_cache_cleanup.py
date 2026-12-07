import pickle
from pathlib import Path

from cloudpathlib.cache import CacheEntryStatus
from tests.conftest import CloudProviderTestRig


def _persistent_client(rig: CloudProviderTestRig, tmpdir):
    return rig.client_class(
        file_cache_mode="persistent",
        local_cache_dir=tmpdir,
        **rig.required_client_kwargs,
    )


def _status_by_name(client) -> dict:
    return {
        candidate.local_path.name: candidate
        for candidate in client.cache_candidates()
    }


def test_cache_candidates_report_three_states(rig: CloudProviderTestRig, tmpdir):
    client = _persistent_client(rig, tmpdir)

    idle = rig.create_cloud_path("cleanup/idle.txt", client=client)
    borrowed = rig.create_cloud_path("cleanup/borrowed.txt", client=client)
    draft = rig.create_cloud_path("cleanup/draft.txt", client=client)

    idle.write_text("idle")
    idle.read_text()  # downloaded, handle closed, no pending changes
    borrowed.write_text("borrowed")
    draft.write_text("base")

    read_handle = borrowed.open("r")
    assert read_handle.read() == "borrowed"

    write_handle = draft.open("w")
    write_handle.write("uncommitted draft")

    candidates = _status_by_name(client)
    assert candidates["idle.txt"].status is CacheEntryStatus.idle
    assert candidates["borrowed.txt"].status is CacheEntryStatus.borrowed
    assert candidates["draft.txt"].status is CacheEntryStatus.dirty
    assert candidates["idle.txt"].is_reclaimable
    assert not candidates["borrowed.txt"].is_reclaimable
    assert not candidates["draft.txt"].is_reclaimable

    write_handle.close()
    read_handle.close()


def test_clear_cache_candidates_only_reclaims_idle(rig: CloudProviderTestRig, tmpdir):
    client = _persistent_client(rig, tmpdir)

    idle = rig.create_cloud_path("cleanup/idle.txt", client=client)
    borrowed = rig.create_cloud_path("cleanup/borrowed.txt", client=client)
    draft = rig.create_cloud_path("cleanup/draft.txt", client=client)

    idle.write_text("idle")
    idle.read_text()
    borrowed.write_text("borrowed")
    draft.write_text("base")

    read_handle = borrowed.open("r")
    write_handle = draft.open("w")
    write_handle.write("uncommitted draft")

    report = client.clear_cache_candidates()

    assert [candidate.cloud_path for candidate in report.removed] == [str(idle)]
    assert {candidate.cloud_path for candidate in report.skipped} == {
        str(borrowed),
        str(draft),
    }
    assert {candidate.status for candidate in report.skipped} == {
        CacheEntryStatus.borrowed,
        CacheEntryStatus.dirty,
    }
    assert report.errors == []

    # only the idle file is reclaimed; borrowed bytes and the draft stay intact
    assert not idle._local.exists()
    assert borrowed._local.exists()
    assert draft._local.exists()
    read_handle.seek(0)
    assert read_handle.read() == "borrowed"

    write_handle.close()  # uploads the draft, clearing the dirty state
    read_handle.close()
    assert draft.read_text() == "uncommitted draft"

    # once the borrow/draft are released, a second pass re-evaluates and reclaims them
    second = client.clear_cache_candidates()
    assert {candidate.cloud_path for candidate in second.removed} == {
        str(borrowed),
        str(draft),
    }
    assert not borrowed._local.exists()
    assert not draft._local.exists()


def test_shared_local_entity_has_single_candidate(rig: CloudProviderTestRig, tmpdir):
    client = _persistent_client(rig, tmpdir)

    first = rig.create_cloud_path("cleanup/shared.txt", client=client)
    second = rig.create_cloud_path("cleanup/shared.txt", client=client)
    assert first._local == second._local

    first.write_text("shared")
    first.read_text()
    second.read_text()

    shared = [c for c in client.cache_candidates() if c.cloud_path == str(first)]
    assert len(shared) == 1
    assert shared[0].status is CacheEntryStatus.idle

    # a borrow through one instance protects the single shared entity for both
    handle = second.open("r")
    shared = [c for c in client.cache_candidates() if c.cloud_path == str(first)]
    assert len(shared) == 1
    assert shared[0].status is CacheEntryStatus.borrowed

    report = client.clear_cache_candidates()
    assert report.removed == []
    assert first._local.exists()
    handle.close()


def test_dirty_even_when_another_instance_only_reads(rig: CloudProviderTestRig, tmpdir):
    client = _persistent_client(rig, tmpdir)

    writer = rig.create_cloud_path("cleanup/mixed.txt", client=client)
    reader = rig.create_cloud_path("cleanup/mixed.txt", client=client)
    writer.write_text("base")
    writer.read_text()
    reader.read_text()

    read_handle = reader.open("r")
    write_handle = writer.open("w")
    write_handle.write("pending")

    candidate = next(c for c in client.cache_candidates() if c.cloud_path == str(writer))
    # dirty (data loss risk) takes precedence over the read-only borrow
    assert candidate.status is CacheEntryStatus.dirty

    report = client.clear_cache_candidates()
    assert report.removed == []
    assert writer._local.exists()

    write_handle.close()
    read_handle.close()


def test_stale_preview_is_reverified_before_removal(rig: CloudProviderTestRig, tmpdir):
    client = _persistent_client(rig, tmpdir)

    target = rig.create_cloud_path("cleanup/previewed.txt", client=client)
    target.write_text("preview")
    target.read_text()

    preview = client.cache_candidates()
    previewed = next(c for c in preview if c.cloud_path == str(target))
    assert previewed.status is CacheEntryStatus.idle

    # a new borrow happens between the preview and the commit
    handle = target.open("r")
    report = client.clear_cache_candidates(preview)

    skipped = next(c for c in report.skipped if c.cloud_path == str(target))
    assert skipped.status is CacheEntryStatus.borrowed
    assert report.removed == []
    assert target._local.exists()
    handle.close()


def test_io_error_keeps_earlier_conclusions(rig: CloudProviderTestRig, tmpdir, monkeypatch):
    client = _persistent_client(rig, tmpdir)

    paths = []
    for name in ("a.txt", "b.txt", "c.txt"):
        cloud_path = rig.create_cloud_path(f"cleanup/{name}", client=client)
        cloud_path.write_text(name)
        cloud_path.read_text()
        paths.append(cloud_path)

    original_unlink = Path.unlink

    def flaky_unlink(self, *args, **kwargs):
        if self.name == "b.txt":
            raise PermissionError("simulated sharing violation")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)

    report = client.clear_cache_candidates()

    assert {candidate.local_path.name for candidate, _ in report.errors} == {"b.txt"}
    assert {candidate.local_path.name for candidate in report.removed} == {
        "a.txt",
        "c.txt",
    }
    assert paths[1]._local.exists()  # the failed file and its data survive
    assert not paths[0]._local.exists()
    assert not paths[2]._local.exists()

    # the same limit re-run now reclaims the previously failed (still idle) file
    monkeypatch.undo()
    second = client.clear_cache_candidates()
    assert [candidate.local_path.name for candidate in second.removed] == ["b.txt"]
    assert not paths[1]._local.exists()


def test_dry_run_does_not_delete(rig: CloudProviderTestRig, tmpdir):
    client = _persistent_client(rig, tmpdir)

    cloud_path = rig.create_cloud_path("cleanup/dry.txt", client=client)
    cloud_path.write_text("dry")
    cloud_path.read_text()

    report = client.clear_cache_candidates(dry_run=True)

    assert report.dry_run is True
    assert [candidate.cloud_path for candidate in report.removed] == [str(cloud_path)]
    assert cloud_path._local.exists()


def test_idempotent_repeated_cleanup(rig: CloudProviderTestRig, tmpdir):
    client = _persistent_client(rig, tmpdir)

    cloud_path = rig.create_cloud_path("cleanup/once.txt", client=client)
    cloud_path.write_text("once")
    cloud_path.read_text()

    first = client.clear_cache_candidates()
    assert [candidate.cloud_path for candidate in first.removed] == [str(cloud_path)]

    second = client.clear_cache_candidates()
    assert second.removed == []
    assert second.skipped == []
    assert second.errors == []


def test_clear_cache_still_removes_everything(rig: CloudProviderTestRig, tmpdir):
    # the explicit, immediate cleanup path must keep its original behavior
    client = _persistent_client(rig, tmpdir)

    cloud_path = rig.create_cloud_path("cleanup/force.txt", client=client)
    cloud_path.write_text("force")
    cloud_path.read_text()
    assert cloud_path._local.exists()

    client.clear_cache()
    assert list(client.cache_candidates()) == []
    assert not cloud_path._local.exists()


def test_unpickled_path_registers_for_cache_tracking(rig: CloudProviderTestRig, tmpdir):
    # the rig's default client is what an unpickled path re-attaches to
    client = rig.client_class(**rig.required_client_kwargs)
    client.set_as_default_client()
    try:
        cloud_path = rig.create_cloud_path("cleanup/pickled.txt", client=client)
        cloud_path.write_text("pickle me")
        cloud_path.read_text()

        restored = pickle.loads(pickle.dumps(cloud_path))
        # resolving the client lazily registers the restored object for cache tracking
        assert restored.client is client

        handle = restored.open("r")
        candidate = next(
            c for c in client.cache_candidates() if c.cloud_path == str(cloud_path)
        )
        assert candidate.status is CacheEntryStatus.borrowed
        handle.close()
    finally:
        rig.client_class._default_client = None
