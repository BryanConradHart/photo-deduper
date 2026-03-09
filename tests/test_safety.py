"""
Safety tests: These tests verify critical safety invariants:

1. EXIF operations NEVER modify image pixel data
2. EXIF operations NEVER re-encode the JPEG image content
3. Delete operations NEVER delete the original photo
4. Delete operations ONLY delete duplicate photos

These invariants must NEVER be violated.
"""
import hashlib
from pathlib import Path
from PIL import Image
import piexif
import pytest

from src.photo_deduper.exif_utils import write_exif_fields, read_exif
from src.photo_deduper.actions import (
    delete_duplicate,
    delete_all_duplicates,
    copy_missing_fields,
    copy_conflicting_fields,
    bulk_copy_missing,
    bulk_copy_conflicting,
    bulk_delete_duplicates,
)
from src.photo_deduper.models import Photo, DuplicateSet, SetStatus


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_jpg(path: Path, size=(100, 100), color=(200, 100, 50), exif_bytes=None):
    """Create a JPEG file with optional EXIF data."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    if exif_bytes:
        img.save(path, exif=exif_bytes)
    else:
        img.save(path)


def make_jpg_with_exif(path: Path, exif_dict: dict, size=(100, 100), color=(200, 100, 50)):
    """Create a JPEG file with specific EXIF fields."""
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "Interop": {}}
    exif.update(exif_dict)
    exif_bytes = piexif.dump(exif)
    img = Image.new("RGB", size, color)
    img.save(path, exif=exif_bytes)


def get_jpeg_image_data(path: Path) -> bytes:
    """Extract the compressed image data from a JPEG file.
    
    Returns everything from the SOS marker (0xFFDA) onward.
    This is the actual compressed image pixel data. If the image is
    not re-encoded, these bytes will be byte-for-byte identical.
    piexif.insert() only modifies APP1 (EXIF) before SOS, so
    everything from SOS onward must be unchanged.
    """
    with open(path, "rb") as f:
        data = f.read()
    sos_pos = data.find(b'\xff\xda')
    if sos_pos == -1:
        raise ValueError(f"No SOS marker found in {path}")
    return data[sos_pos:]


def hash_jpeg_image_data(path: Path) -> str:
    """Get SHA-256 hash of JPEG image data (from SOS marker onward)."""
    return hashlib.sha256(get_jpeg_image_data(path)).hexdigest()


def make_duplicate_set(tmp_path, original_name="original.jpg", dup_names=None,
                       original_exif=None, dup_exifs=None,
                       missing=None, conflicting=None):
    """Helper to create a DuplicateSet with real files."""
    if dup_names is None:
        dup_names = ["duplicate1.jpg"]
    if dup_exifs is None:
        dup_exifs = [None] * len(dup_names)
    
    orig_path = tmp_path / "originals" / original_name
    if original_exif:
        make_jpg_with_exif(orig_path, original_exif)
    else:
        make_jpg(orig_path)
    
    dup_paths = []
    for i, name in enumerate(dup_names):
        dp = tmp_path / "dups" / name
        if dup_exifs[i]:
            make_jpg_with_exif(dp, dup_exifs[i])
        else:
            make_jpg(dp)
        dup_paths.append(dp)
    
    ds = DuplicateSet(
        original=Photo.from_path(orig_path),
        duplicates=[Photo.from_path(p) for p in dup_paths],
    )
    if missing:
        ds.missing_exif = missing
    if conflicting:
        ds.conflicting_exif = conflicting
    return ds


# ===========================================================================
# TEST: write_exif_fields preserves image pixel data
# ===========================================================================

class TestExifWritePreservesImageData:
    """CRITICAL: Verify that write_exif_fields NEVER modifies image pixel data."""

    def test_write_exif_preserves_image_data_hash(self, tmp_path):
        """Image data hash must be identical before and after EXIF write."""
        path = tmp_path / "test.jpg"
        make_jpg(path, size=(200, 150), color=(100, 150, 200))
        
        hash_before = hash_jpeg_image_data(path)
        
        write_exif_fields(path, {"0th.ImageDescription": b"test description"})
        
        hash_after = hash_jpeg_image_data(path)
        assert hash_before == hash_after, \
            "SAFETY VIOLATION: Image pixel data was modified by EXIF write!"

    def test_write_multiple_fields_preserves_image_data(self, tmp_path):
        """Writing multiple EXIF fields must not alter image data."""
        path = tmp_path / "test.jpg"
        make_jpg(path, size=(300, 200), color=(50, 100, 150))
        
        hash_before = hash_jpeg_image_data(path)
        
        write_exif_fields(path, {
            "0th.ImageDescription": b"description",
            "0th.Make": b"TestCamera",
            "0th.Model": b"TestModel",
            "Exif.DateTimeOriginal": b"2024:01:15 10:30:00",
        })
        
        hash_after = hash_jpeg_image_data(path)
        assert hash_before == hash_after, \
            "SAFETY VIOLATION: Image pixel data was modified by multi-field EXIF write!"

    def test_write_gps_fields_preserves_image_data(self, tmp_path):
        """Writing GPS EXIF fields must not alter image data."""
        path = tmp_path / "test.jpg"
        make_jpg(path, size=(200, 200), color=(200, 50, 100))
        
        hash_before = hash_jpeg_image_data(path)
        
        write_exif_fields(path, {
            "GPS.GPSLatitude": ((40, 1), (44, 1), (55, 1)),
            "GPS.GPSLatitudeRef": b"N",
            "GPS.GPSLongitude": ((73, 1), (59, 1), (11, 1)),
            "GPS.GPSLongitudeRef": b"W",
        })
        
        hash_after = hash_jpeg_image_data(path)
        assert hash_before == hash_after, \
            "SAFETY VIOLATION: Image pixel data was modified by GPS EXIF write!"

    def test_write_exif_preserves_file_size_approximately(self, tmp_path):
        """EXIF-only changes should not cause large file size changes (>100KB)."""
        path = tmp_path / "test.jpg"
        make_jpg(path, size=(200, 150), color=(100, 150, 200))
        
        size_before = path.stat().st_size
        
        write_exif_fields(path, {"0th.ImageDescription": b"test description"})
        
        size_after = path.stat().st_size
        diff = abs(size_after - size_before)
        assert diff < 100 * 1024, \
            f"SAFETY VIOLATION: File size changed by {diff} bytes after EXIF write. " \
            f"This suggests the image was re-encoded."

    def test_write_exif_does_not_use_pillow_save(self, tmp_path, monkeypatch):
        """Ensure write_exif_fields does NOT call Image.save() (which re-encodes)."""
        path = tmp_path / "test.jpg"
        make_jpg(path)
        
        save_called = []
        original_save = Image.Image.save
        
        def patched_save(self, *args, **kwargs):
            save_called.append(True)
            return original_save(self, *args, **kwargs)
        
        monkeypatch.setattr(Image.Image, "save", patched_save)
        
        write_exif_fields(path, {"0th.ImageDescription": b"test"})
        
        assert len(save_called) == 0, \
            "SAFETY VIOLATION: write_exif_fields called Image.save(), which re-encodes the JPEG!"

    def test_write_exif_uses_piexif_insert(self, tmp_path, monkeypatch):
        """Ensure write_exif_fields uses piexif.insert() for metadata-only writes."""
        path = tmp_path / "test.jpg"
        make_jpg(path)
        
        insert_called = []
        original_insert = piexif.insert
        
        def patched_insert(*args, **kwargs):
            insert_called.append(True)
            return original_insert(*args, **kwargs)
        
        monkeypatch.setattr(piexif, "insert", patched_insert)
        
        write_exif_fields(path, {"0th.ImageDescription": b"test"})
        
        assert len(insert_called) == 1, \
            "write_exif_fields must use piexif.insert() for safe EXIF-only modifications."

    def test_repeated_exif_writes_preserve_image_data(self, tmp_path):
        """Multiple successive EXIF writes must not degrade image data."""
        path = tmp_path / "test.jpg"
        make_jpg(path, size=(200, 150), color=(100, 150, 200))
        
        hash_original = hash_jpeg_image_data(path)
        
        for i in range(5):
            write_exif_fields(path, {"0th.ImageDescription": f"write {i}".encode()})
        
        hash_after = hash_jpeg_image_data(path)
        assert hash_original == hash_after, \
            "SAFETY VIOLATION: Repeated EXIF writes degraded image data!"


# ===========================================================================
# TEST: Delete operations never delete the original
# ===========================================================================

class TestDeleteNeverDeletesOriginal:
    """CRITICAL: Verify that delete operations NEVER delete the original photo."""

    def test_delete_duplicate_never_deletes_original(self, tmp_path):
        """delete_duplicate must never delete the original file."""
        ds = make_duplicate_set(tmp_path)
        original_path = ds.original.path
        
        delete_duplicate(ds, 0)
        
        assert original_path.exists(), \
            "SAFETY VIOLATION: Original photo was deleted!"

    def test_delete_all_duplicates_never_deletes_original(self, tmp_path):
        """delete_all_duplicates must never delete the original file."""
        ds = make_duplicate_set(tmp_path, dup_names=["dup1.jpg", "dup2.jpg", "dup3.jpg"])
        original_path = ds.original.path
        
        delete_all_duplicates(ds)
        
        assert original_path.exists(), \
            "SAFETY VIOLATION: Original photo was deleted by delete_all_duplicates!"

    def test_delete_duplicate_blocks_if_path_matches_original(self, tmp_path):
        """If a duplicate's path somehow equals the original's path, deletion must be blocked."""
        orig_path = tmp_path / "photo.jpg"
        make_jpg(orig_path)
        
        # Create a malformed DuplicateSet where a "duplicate" has the same path as original
        original = Photo.from_path(orig_path)
        fake_dup = Photo.from_path(orig_path)  # Same path!
        ds = DuplicateSet(original=original, duplicates=[fake_dup])
        
        result = delete_duplicate(ds, 0)
        
        assert result is False, \
            "SAFETY VIOLATION: delete_duplicate should refuse to delete when path matches original!"
        assert orig_path.exists(), \
            "SAFETY VIOLATION: Original photo was deleted despite safety check!"

    def test_bulk_delete_never_deletes_originals(self, tmp_path):
        """bulk_delete_duplicates must never delete any original photos."""
        sets = []
        original_paths = []
        for i in range(3):
            sub = tmp_path / f"set{i}"
            ds = make_duplicate_set(sub, dup_names=[f"dup{i}.jpg"])
            sets.append(ds)
            original_paths.append(ds.original.path)
        
        bulk_delete_duplicates(sets)
        
        for orig_path in original_paths:
            assert orig_path.exists(), \
                f"SAFETY VIOLATION: Original photo {orig_path} was deleted by bulk delete!"

    def test_delete_only_removes_specified_duplicate(self, tmp_path):
        """delete_duplicate must only remove the specified duplicate, not others."""
        ds = make_duplicate_set(tmp_path, dup_names=["dup1.jpg", "dup2.jpg", "dup3.jpg"])
        dup2_path = ds.duplicates[1].path
        dup3_path = ds.duplicates[2].path
        
        # Delete first duplicate
        delete_duplicate(ds, 0)
        
        assert ds.original.path.exists(), "Original was deleted!"
        assert dup2_path.exists(), "Wrong duplicate was deleted!"
        assert dup3_path.exists(), "Wrong duplicate was deleted!"

    def test_delete_all_only_removes_duplicates(self, tmp_path):
        """delete_all_duplicates must delete ALL duplicates but NEVER the original."""
        ds = make_duplicate_set(tmp_path, dup_names=["dup1.jpg", "dup2.jpg"])
        original_path = ds.original.path
        dup_paths = [d.path for d in ds.duplicates]
        
        count = delete_all_duplicates(ds)
        
        assert count == 2
        assert original_path.exists(), "SAFETY VIOLATION: Original was deleted!"
        for dp in dup_paths:
            assert not dp.exists(), f"Duplicate {dp} should have been deleted"


# ===========================================================================
# TEST: EXIF copy operations only modify the original, never duplicates
# ===========================================================================

class TestExifCopyTargetsOriginalOnly:
    """CRITICAL: EXIF copy operations must only modify the original file."""

    def test_copy_missing_fields_only_modifies_original(self, tmp_path):
        """copy_missing_fields must only write to the original, not to duplicates."""
        ds = make_duplicate_set(tmp_path, dup_names=["dup1.jpg"])
        dup_hash_before = hash_jpeg_image_data(ds.duplicates[0].path)
        dup_size_before = ds.duplicates[0].path.stat().st_size
        ds.missing_exif = {"0th.ImageDescription": b"from-dup"}
        
        copy_missing_fields(ds)
        
        # Duplicate must be completely untouched
        dup_hash_after = hash_jpeg_image_data(ds.duplicates[0].path)
        dup_size_after = ds.duplicates[0].path.stat().st_size
        assert dup_hash_before == dup_hash_after, \
            "SAFETY VIOLATION: Duplicate's image data was modified!"
        assert dup_size_before == dup_size_after, \
            "SAFETY VIOLATION: Duplicate's file size changed!"

    def test_copy_conflicting_fields_only_modifies_original(self, tmp_path):
        """copy_conflicting_fields must only write to the original, not to duplicates."""
        ds = make_duplicate_set(tmp_path, dup_names=["dup1.jpg"])
        dup_hash_before = hash_jpeg_image_data(ds.duplicates[0].path)
        ds.conflicting_exif = {"0th.ImageDescription": (b"orig-val", b"dup-val")}
        
        copy_conflicting_fields(ds)
        
        dup_hash_after = hash_jpeg_image_data(ds.duplicates[0].path)
        assert dup_hash_before == dup_hash_after, \
            "SAFETY VIOLATION: Duplicate's image data was modified by conflict copy!"

    def test_copy_missing_preserves_original_image_data(self, tmp_path):
        """Copying missing EXIF fields must not alter the original's image pixel data."""
        ds = make_duplicate_set(tmp_path)
        orig_hash_before = hash_jpeg_image_data(ds.original.path)
        ds.missing_exif = {"0th.ImageDescription": b"new-value"}
        
        copy_missing_fields(ds)
        
        orig_hash_after = hash_jpeg_image_data(ds.original.path)
        assert orig_hash_before == orig_hash_after, \
            "SAFETY VIOLATION: Original's image data was modified during EXIF copy!"

    def test_copy_conflicting_preserves_original_image_data(self, tmp_path):
        """Copying conflicting EXIF fields must not alter the original's image pixel data."""
        ds = make_duplicate_set(tmp_path)
        orig_hash_before = hash_jpeg_image_data(ds.original.path)
        ds.conflicting_exif = {"0th.ImageDescription": (b"old", b"new")}
        
        copy_conflicting_fields(ds)
        
        orig_hash_after = hash_jpeg_image_data(ds.original.path)
        assert orig_hash_before == orig_hash_after, \
            "SAFETY VIOLATION: Original's image data was modified during conflict copy!"

    def test_bulk_copy_missing_only_modifies_originals(self, tmp_path):
        """bulk_copy_missing must only modify original files, never duplicates."""
        sets = []
        dup_hashes = []
        for i in range(3):
            sub = tmp_path / f"set{i}"
            ds = make_duplicate_set(sub, dup_names=[f"dup{i}.jpg"])
            ds.missing_exif = {"0th.ImageDescription": f"missing-{i}".encode()}
            sets.append(ds)
            dup_hashes.append(hash_jpeg_image_data(ds.duplicates[0].path))
        
        bulk_copy_missing(sets)
        
        for i, ds in enumerate(sets):
            dup_hash_after = hash_jpeg_image_data(ds.duplicates[0].path)
            assert dup_hashes[i] == dup_hash_after, \
                f"SAFETY VIOLATION: Duplicate in set {i} was modified by bulk_copy_missing!"

    def test_bulk_copy_conflicting_only_modifies_originals(self, tmp_path):
        """bulk_copy_conflicting must only modify original files, never duplicates."""
        sets = []
        dup_hashes = []
        for i in range(3):
            sub = tmp_path / f"set{i}"
            ds = make_duplicate_set(sub, dup_names=[f"dup{i}.jpg"])
            ds.conflicting_exif = {"0th.ImageDescription": (b"old", f"new-{i}".encode())}
            sets.append(ds)
            dup_hashes.append(hash_jpeg_image_data(ds.duplicates[0].path))
        
        bulk_copy_conflicting(sets)
        
        for i, ds in enumerate(sets):
            dup_hash_after = hash_jpeg_image_data(ds.duplicates[0].path)
            assert dup_hashes[i] == dup_hash_after, \
                f"SAFETY VIOLATION: Duplicate in set {i} was modified by bulk_copy_conflicting!"


# ===========================================================================
# TEST: EXIF operations actually work correctly
# ===========================================================================

class TestExifWriteCorrectness:
    """Verify that EXIF writes actually succeed and can be read back."""

    def test_written_field_is_readable(self, tmp_path):
        """A field written via write_exif_fields should be readable via read_exif."""
        path = tmp_path / "test.jpg"
        make_jpg(path)
        
        write_exif_fields(path, {"0th.ImageDescription": b"hello world"})
        
        exif = read_exif(path)
        assert exif.get("0th.ImageDescription") == b"hello world"

    def test_existing_exif_preserved_after_write(self, tmp_path):
        """Writing new EXIF fields must not destroy existing EXIF fields."""
        path = tmp_path / "test.jpg"
        exif_dict = {"0th": {piexif.ImageIFD.Make: b"OriginalMake"}}
        make_jpg_with_exif(path, exif_dict)
        
        # Verify original field exists
        exif = read_exif(path)
        assert exif.get("0th.Make") == b"OriginalMake"
        
        # Write a new field
        write_exif_fields(path, {"0th.ImageDescription": b"new desc"})
        
        # Both fields should exist
        exif = read_exif(path)
        assert exif.get("0th.Make") == b"OriginalMake", \
            "SAFETY VIOLATION: Existing EXIF field was destroyed!"
        assert exif.get("0th.ImageDescription") == b"new desc"
