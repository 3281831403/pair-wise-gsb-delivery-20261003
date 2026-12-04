import io
import json
import pickle
import warnings
from zipfile import ZipFile

import pytest

from zipp import ArchiveVersionChanged, Path, Reference


def zip_bytes(entries):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return buffer.getvalue()


def test_file_reference_matches_reopened_version_and_rejects_replacement(tmp_path):
    archive_path = tmp_path / "archive.zip"
    old_archive = zip_bytes([("a", "old")])
    new_archive = zip_bytes([("a", "new")])
    archive_path.write_bytes(old_archive)

    with ZipFile(archive_path) as first_archive:
        first_path = Path(first_archive, "a")
        first_reference = first_path.reference()
        assert first_path.read_text() == "old"

    with ZipFile(archive_path) as second_archive:
        second_path = Path(second_archive, "a")
        second_reference = second_path.reference()
        assert second_path.read_text() == "old"

    assert first_reference == second_reference
    assert hash(first_reference) == hash(second_reference)
    assert len({first_reference, second_reference}) == 1
    assert Reference.from_json(first_reference.to_json()) == first_reference
    assert pickle.loads(pickle.dumps(first_reference)) == first_reference

    manifest = json.dumps(
        [first_reference.to_dict(), second_reference.to_dict()]
    )
    saved_references = [
        Reference.from_dict(record) for record in json.loads(manifest)
    ]
    assert saved_references[0] == saved_references[1]

    archive_path.write_bytes(new_archive)
    with ZipFile(archive_path) as replacement_archive:
        new_path = Path(replacement_archive, "a")
        new_reference = new_path.reference()
        assert new_path.read_text() == "new"
        assert new_reference.read_text(replacement_archive) == "new"

    assert first_reference != new_reference
    assert first_reference.archive_id == new_reference.archive_id
    assert first_reference.version != new_reference.version

    with ZipFile(archive_path) as current_archive:
        assert first_reference.matches(current_archive) is False
        assert new_reference.matches(current_archive) is True
        with pytest.raises(ArchiveVersionChanged):
            first_reference.check(current_archive)
        with pytest.raises(ArchiveVersionChanged):
            first_reference.read_bytes(current_archive)
        assert new_reference.read_bytes(current_archive) == b"new"


def test_path_equality_and_hash_remain_root_based(tmp_path):
    archive_path = tmp_path / "archive.zip"
    archive_path.write_bytes(zip_bytes([("a", "content")]))

    with ZipFile(archive_path) as first_root, ZipFile(archive_path) as second_root:
        first_path = Path(first_root, "a")
        second_path = Path(second_root, "a")

        assert first_path != second_path
        assert len({first_path, second_path}) == 2
        assert {first_path: "seen"}.get(second_path) is None

        same_root_path = Path(first_root, "a")
        assert first_path == same_root_path
        assert hash(first_path) == hash(same_root_path)
        assert len({first_path, same_root_path}) == 1


def test_independent_bytesio_archives_do_not_share_default_reference():
    archive = zip_bytes([("a", "same bytes")])

    with ZipFile(io.BytesIO(archive)) as first, ZipFile(
        io.BytesIO(archive)
    ) as second:
        first_reference = Path(first, "a").reference()
        second_reference = Path(second, "a").reference()

        assert first_reference != second_reference
        assert first_reference.archive_id != second_reference.archive_id
        assert first_reference.matches(second) is False
        assert first_reference.read_bytes(first) == b"same bytes"
        assert second_reference.read_bytes(second) == b"same bytes"


def test_application_can_supply_stable_archive_identity_and_version():
    archive = zip_bytes([("a", "content")])

    with ZipFile(io.BytesIO(archive)) as first, ZipFile(
        io.BytesIO(archive)
    ) as second:
        first_reference = Path(first, "a").reference(
            archive_id="processor-archive", version=1
        )
        second_reference = Path(second, "a").reference(
            archive_id="processor-archive", version=1
        )
        next_version = Path(second, "a").reference(
            archive_id="processor-archive", version=2
        )

    assert first_reference == second_reference
    assert first_reference.archive_id == "processor-archive"
    assert first_reference.version == 1
    assert first_reference != next_version
    assert Reference.from_dict(first_reference.to_dict()) == first_reference


def test_duplicate_member_names_can_be_selected_by_explicit_locator():
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with ZipFile(buffer, "w") as archive:
            archive.writestr("a", "first")
            archive.writestr("a", "second")

    with ZipFile(io.BytesIO(buffer.getvalue())) as archive:
        root = Path(archive)
        duplicates = [
            reference for reference in root.references() if reference.name == "a"
        ]

        assert len(duplicates) == 2
        first_reference, second_reference = duplicates
        assert first_reference.index == 0
        assert second_reference.index == 1
        assert first_reference.offset != second_reference.offset
        assert first_reference != second_reference
        assert first_reference.read_bytes(archive) == b"first"
        assert second_reference.read_bytes(archive) == b"second"

        by_index_first = root.reference(index=0, locator="index")
        by_index_second = root.reference(index=1, locator="index")
        assert by_index_first == first_reference
        assert by_index_second == second_reference
        assert by_index_first.read_bytes(archive) == b"first"
        assert by_index_second.read_bytes(archive) == b"second"

        by_info_second = root.reference(
            info=archive.infolist()[1], locator="offset"
        )
        assert by_info_second == second_reference
        assert by_info_second.read_bytes(archive) == b"second"

        by_name = Path(archive, "a").reference(locator="name")
        assert by_name.locator == "name"
        assert by_name.read_bytes(archive) == b"second"


def test_reference_does_not_open_a_filename_automatically():
    reference = Reference("archive.zip", "a", version="version-1")

    with pytest.raises(TypeError, match="open zipp.Path"):
        reference.matches("archive.zip")
    with pytest.raises(TypeError):
        reference.open("archive.zip")

    restored = Reference.from_dict(reference.to_dict())
    assert restored == reference


def test_from_dict_accepts_nested_manifest_identity_shape():
    reference = Reference.from_dict(
        {
            "schema": "processor-manifest/1",
            "archive": {"id": "stable-archive", "generation": 7},
            "member": {"name": "a", "index": 3, "offset": 128},
        }
    )

    assert reference.archive_id == "stable-archive"
    assert reference.version == 7
    assert reference.name == "a"
    assert reference.index == 3
    assert reference.offset == 128
