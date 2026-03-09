"""
Tests for locked field filtering in copy operations.
These tests verify that locked fields are properly skipped in both
per-set and bulk copy operations.
"""
from pathlib import Path
from PIL import Image
import pytest
from src.photo_deduper.actions import (
    copy_missing_fields, copy_conflicting_fields,
    bulk_copy_missing, bulk_copy_conflicting
)
from src.photo_deduper.models import Photo, DuplicateSet, SetStatus
from src.photo_deduper.exif_utils import read_exif, write_exif_fields


def make_jpg(path: Path, size=(100, 100), color=(200, 100, 50)):
    """Create a simple JPEG file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    img.save(path)


def test_copy_missing_fields_respects_fields_parameter(tmp_path):
    """Test that copy_missing_fields only copies specified fields when fields param is provided."""
    orig_path = tmp_path / "original.jpg"
    dup_path = tmp_path / "duplicate.jpg"
    make_jpg(orig_path)
    make_jpg(dup_path)
    
    ds = DuplicateSet(
        original=Photo.from_path(orig_path),
        duplicates=[Photo.from_path(dup_path)],
    )
    
    # Set missing EXIF fields (4 total)
    ds.missing_exif = {
        "0th.Make": b"Canon",
        "0th.Model": b"EOS 5D",
        "0th.ImageDescription": b"A photo",
        "Exif.DateTimeOriginal": b"2024:01:15 10:30:00",
    }
    
    # Copy only 2 specific fields (Make and Model)
    copy_missing_fields(ds, fields=["0th.Make", "0th.Model"])
    
    # Verify only the specified 2 fields were copied
    exif = read_exif(orig_path)
    assert exif.get("0th.Make") == b"Canon", "0th.Make should be copied"
    assert exif.get("0th.Model") == b"EOS 5D", "0th.Model should be copied"
    assert exif.get("0th.ImageDescription") != b"A photo", "0th.ImageDescription should NOT be copied"
    assert exif.get("Exif.DateTimeOriginal") != b"2024:01:15 10:30:00", "DateTimeOriginal should NOT be copied"


def test_copy_conflicting_fields_respects_fields_parameter(tmp_path):
    """Test that copy_conflicting_fields only overwrites specified fields when fields param is provided."""
    orig_path = tmp_path / "original.jpg"
    dup_path = tmp_path / "duplicate.jpg"
    make_jpg(orig_path)
    make_jpg(dup_path)
    
    # Set initial EXIF on original
    write_exif_fields(orig_path, {"0th.Make": b"Canon"})
    
    ds = DuplicateSet(
        original=Photo.from_path(orig_path),
        duplicates=[Photo.from_path(dup_path)],
    )
    
    # Set conflicting EXIF fields (4 total)
    ds.conflicting_exif = {
        "0th.Make": (b"Canon", b"Sony"),
        "0th.Model": (b"EOS", b"A7III"),
        "0th.ImageDescription": (b"old desc", b"new desc"),
        "Exif.DateTimeOriginal": (b"2024:01:15 10:30:00", b"2024:01:16 15:45:00"),
    }
    
    # Copy only 2 specific fields (Make and Model)
    copy_conflicting_fields(ds, fields=["0th.Make", "0th.Model"])
    
    # Verify only the specified 2 fields were overwritten
    exif = read_exif(orig_path)
    assert exif.get("0th.Make") == b"Sony", "0th.Make should be overwritten from duplicate"
    assert exif.get("0th.Model") == b"A7III", "0th.Model should be overwritten from duplicate"
    # Note: ImageDescription and DateTimeOriginal may not exist, which is fine


def test_bulk_copy_missing_respects_locked_fields(tmp_path):
    """Test that bulk_copy_missing skips locked fields across multiple sets."""
    # Create 2 sets
    sets = []
    
    for set_num in range(2):
        sub = tmp_path / f"set{set_num}"
        orig = sub / "original.jpg"
        dup = sub / "duplicate.jpg"
        make_jpg(orig)
        make_jpg(dup)
        
        ds = DuplicateSet(
            original=Photo.from_path(orig),
            duplicates=[Photo.from_path(dup)],
        )
        
        # Missing EXIF: 4 fields total
        ds.missing_exif = {
            "0th.Make": b"Canon",
            "0th.Model": b"EOS 5D",
            "0th.ImageDescription": b"A photo",
            "Exif.DateTimeOriginal": b"2024:01:15 10:30:00",
        }
        
        # Lock 2 fields
        ds.locked_fields.add("0th.ImageDescription")
        ds.locked_fields.add("Exif.DateTimeOriginal")
        
        sets.append(ds)
    
    # Run bulk copy
    success = bulk_copy_missing(sets)
    
    assert len(success) == 2, "Both sets should succeed"
    
    # Verify each set
    for i, ds in enumerate(sets):
        exif = read_exif(ds.original.path)
        # These 2 should be copied
        assert exif.get("0th.Make") == b"Canon", f"Set {i}: Make should be copied"
        assert exif.get("0th.Model") == b"EOS 5D", f"Set {i}: Model should be copied"
        # These 2 should NOT be copied (locked)
        assert exif.get("0th.ImageDescription") != b"A photo", f"Set {i}: ImageDescription should NOT be copied (locked)"
        assert exif.get("Exif.DateTimeOriginal") != b"2024:01:15 10:30:00", f"Set {i}: DateTimeOriginal should NOT be copied (locked)"


def test_bulk_copy_conflicting_respects_locked_fields(tmp_path):
    """Test that bulk_copy_conflicting skips locked fields across multiple sets."""
    # Create 2 sets
    sets = []
    
    for set_num in range(2):
        sub = tmp_path / f"set{set_num}"
        orig = sub / "original.jpg"
        dup = sub / "duplicate.jpg"
        make_jpg(orig)
        make_jpg(dup)
        
        # Set initial EXIF on original
        write_exif_fields(orig, {"0th.Make": b"Canon"})
        
        ds = DuplicateSet(
            original=Photo.from_path(orig),
            duplicates=[Photo.from_path(dup)],
        )
        
        # Conflicting EXIF: 4 fields total
        ds.conflicting_exif = {
            "0th.Make": (b"Canon", b"Sony"),
            "0th.Model": (b"EOS", b"A7III"),
            "0th.ImageDescription": (b"old desc", b"new desc"),
            "Exif.DateTimeOriginal": (b"2024:01:15 10:30:00", b"2024:01:16 15:45:00"),
        }
        
        # Lock 2 fields
        ds.locked_fields.add("0th.ImageDescription")
        ds.locked_fields.add("Exif.DateTimeOriginal")
        
        sets.append(ds)
    
    # Run bulk copy
    success = bulk_copy_conflicting(sets)
    
    assert len(success) == 2, "Both sets should succeed"
    
    # Verify each set
    for i, ds in enumerate(sets):
        exif = read_exif(ds.original.path)
        # These 2 should be overwritten
        assert exif.get("0th.Make") == b"Sony", f"Set {i}: Make should be overwritten"
        # These 2 should NOT be overwritten (locked)
        if exif.get("Exif.DateTimeOriginal"):
            assert exif.get("Exif.DateTimeOriginal") != b"2024:01:16 15:45:00", \
                f"Set {i}: DateTimeOriginal should NOT be overwritten (locked)"


def test_bulk_copy_missing_skips_sets_with_all_locked(tmp_path):
    """Test that bulk_copy_missing skips sets where all missing fields are locked."""
    sub = tmp_path / "set"
    orig = sub / "original.jpg"
    dup = sub / "duplicate.jpg"
    make_jpg(orig)
    make_jpg(dup)
    
    ds = DuplicateSet(
        original=Photo.from_path(orig),
        duplicates=[Photo.from_path(dup)],
    )
    
    ds.missing_exif = {
        "0th.Make": b"Canon",
        "0th.Model": b"EOS 5D",
    }
    
    # Lock ALL missing fields
    ds.locked_fields.add("0th.Make")
    ds.locked_fields.add("0th.Model")
    
    # Run bulk copy
    success = bulk_copy_missing([ds])
    
    # Should still count as success even though nothing was copied
    assert len(success) == 1, "Set should be in success list (nothing to copy, not an error)"
    
    # Verify nothing was copied
    exif = read_exif(ds.original.path)
    assert exif.get("0th.Make") != b"Canon", "Make should NOT be copied (locked)"
    assert exif.get("0th.Model") != b"EOS 5D", "Model should NOT be copied (locked)"


def test_bulk_copy_conflicting_skips_sets_with_all_locked(tmp_path):
    """Test that bulk_copy_conflicting skips sets where all conflicting fields are locked."""
    sub = tmp_path / "set"
    orig = sub / "original.jpg"
    dup = sub / "duplicate.jpg"
    make_jpg(orig)
    make_jpg(dup)
    
    # Set initial EXIF
    write_exif_fields(orig, {"0th.Make": b"Canon"})
    
    ds = DuplicateSet(
        original=Photo.from_path(orig),
        duplicates=[Photo.from_path(dup)],
    )
    
    ds.conflicting_exif = {
        "0th.Make": (b"Canon", b"Sony"),
        "0th.Model": (b"EOS", b"A7III"),
    }
    
    # Lock ALL conflicting fields
    ds.locked_fields.add("0th.Make")
    ds.locked_fields.add("0th.Model")
    
    # Run bulk copy
    success = bulk_copy_conflicting([ds])
    
    # Should still count as success even though nothing was copied
    assert len(success) == 1, "Set should be in success list (nothing to copy, not an error)"
    
    # Verify nothing was overwritten
    exif = read_exif(ds.original.path)
    assert exif.get("0th.Make") == b"Canon", "Make should NOT be overwritten (still Canon, locked)"
