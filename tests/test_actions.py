from pathlib import Path
from PIL import Image
from src.photo_deduper.actions import delete_duplicate, delete_all_duplicates, copy_missing_fields, bulk_copy_missing, bulk_delete_duplicates
from src.photo_deduper.models import Photo, DuplicateSet, SetStatus
from src.photo_deduper.exif_utils import read_exif


def make_jpg(path: Path, size=(100, 100), color=(200, 100, 50), exif_bytes=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGB', size, color)
    if exif_bytes:
        img.save(path, exif=exif_bytes)
    else:
        img.save(path)


def test_copy_missing_fields_writes_to_original(tmp_path):
    original_path = tmp_path / "original" / "orig.jpg"
    dup_path = tmp_path / "dup" / "dup.jpg"
    make_jpg(original_path)
    make_jpg(dup_path)

    duplicate_set = DuplicateSet(
        original=Photo.from_path(original_path),
        duplicates=[Photo.from_path(dup_path)]
    )
    duplicate_set.missing_exif = {"0th.ImageDescription": b"from-dup"}

    assert copy_missing_fields(duplicate_set) is True
    ex = read_exif(original_path)
    assert "0th.ImageDescription" in ex and ex["0th.ImageDescription"] == b"from-dup"


def test_delete_duplicate_removes_file_and_updates_set(tmp_path):
    orig_path = tmp_path / "orig.jpg"
    dup_path = tmp_path / "dup.jpg"
    make_jpg(orig_path)
    make_jpg(dup_path)

    duplicate_set = DuplicateSet(
        original=Photo.from_path(orig_path),
        duplicates=[Photo.from_path(dup_path)]
    )
    
    assert dup_path.exists()
    assert delete_duplicate(duplicate_set, 0) is True
    assert not dup_path.exists()
    assert len(duplicate_set.duplicates) == 0
    assert duplicate_set.status == SetStatus.DELETED


def test_delete_all_duplicates_removes_all(tmp_path):
    orig_path = tmp_path / "orig.jpg"
    dup1_path = tmp_path / "dup1.jpg"
    dup2_path = tmp_path / "dup2.jpg"
    make_jpg(orig_path)
    make_jpg(dup1_path)
    make_jpg(dup2_path)

    duplicate_set = DuplicateSet(
        original=Photo.from_path(orig_path),
        duplicates=[Photo.from_path(dup1_path), Photo.from_path(dup2_path)]
    )
    
    assert dup1_path.exists() and dup2_path.exists()
    deleted = delete_all_duplicates(duplicate_set)
    assert deleted == 2
    assert not dup1_path.exists() and not dup2_path.exists()
    assert len(duplicate_set.duplicates) == 0
    assert duplicate_set.status == SetStatus.DELETED


def test_bulk_copy_and_bulk_delete_operate_on_collections(tmp_path):
    orig1 = tmp_path / "orig1.jpg"
    dup1 = tmp_path / "dup1.jpg"
    orig2 = tmp_path / "orig2.jpg"
    dup2 = tmp_path / "dup2.jpg"
    for p in (orig1, dup1, orig2, dup2):
        make_jpg(p)

    s1 = DuplicateSet(original=Photo.from_path(orig1), duplicates=[Photo.from_path(dup1)])
    s1.missing_exif = {"0th.ImageDescription": b"x1"}

    s2 = DuplicateSet(original=Photo.from_path(orig2), duplicates=[Photo.from_path(dup2)])
    s2.missing_exif = {"0th.ImageDescription": b"x2"}

    done = bulk_copy_missing([s1, s2])
    assert len(done) == 2
    assert read_exif(orig1)["0th.ImageDescription"] == b"x1"
    assert read_exif(orig2)["0th.ImageDescription"] == b"x2"

    # now bulk delete duplicates
    total_deleted = bulk_delete_duplicates([s1, s2])
    assert total_deleted == 2
    assert not dup1.exists() and not dup2.exists()


def test_false_positive_set_skipped_in_bulk_delete(tmp_path):
    orig = tmp_path / "orig.jpg"
    dup = tmp_path / "dup.jpg"
    make_jpg(orig)
    make_jpg(dup)

    duplicate_set = DuplicateSet(
        original=Photo.from_path(orig),
        duplicates=[Photo.from_path(dup)]
    )
    duplicate_set.false_positive_paths.add(dup)
    
    deleted = bulk_delete_duplicates([duplicate_set])
    assert deleted == 0
    assert dup.exists()  # Should still exist


def test_delete_all_duplicates_skips_false_positive_files(tmp_path):
    orig = tmp_path / "orig.jpg"
    dup1 = tmp_path / "dup1.jpg"
    dup2 = tmp_path / "dup2.jpg"
    dup3 = tmp_path / "dup3.jpg"
    for p in (orig, dup1, dup2, dup3):
        make_jpg(p)

    duplicate_set = DuplicateSet(
        original=Photo.from_path(orig),
        duplicates=[Photo.from_path(dup1), Photo.from_path(dup2), Photo.from_path(dup3)],
    )
    duplicate_set.false_positive_paths.add(dup2)

    deleted = delete_all_duplicates(duplicate_set)
    assert deleted == 2
    assert not dup1.exists()
    assert dup2.exists()
    assert not dup3.exists()
    assert len(duplicate_set.duplicates) == 1
    assert duplicate_set.duplicates[0].path == dup2
    assert duplicate_set.status == SetStatus.NEW
