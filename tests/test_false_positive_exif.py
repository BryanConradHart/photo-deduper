"""Tests for false positive handling in EXIF computation."""
from pathlib import Path
from PIL import Image

from src.photo_deduper.models import Photo, DuplicateSet
from src.photo_deduper.scanner import compute_missing_and_conflicting_exif
from src.photo_deduper.actions import reload_exif_and_recalculate
from src.photo_deduper.exif_utils import write_exif_fields, read_exif


def make_photo_with_exif(path: Path, exif_dict: dict) -> Photo:
    """Create a JPEG with specific EXIF fields and return a Photo object."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGB', (100, 100), (200, 100, 50))
    img.save(path)
    
    # Write EXIF if provided (even if empty dict, to ensure file is created properly)
    if exif_dict is not None and len(exif_dict) > 0:
        write_exif_fields(path, exif_dict)
    
    # Read EXIF and create Photo
    exif = read_exif(path)
    return Photo.from_path(path, exif=exif)


def test_false_positives_excluded_from_missing_exif(tmp_path):
    """False positive duplicates should not contribute to missing EXIF fields."""
    orig = tmp_path / "orig.jpg"
    dup1 = tmp_path / "dup1.jpg"
    dup2_fp = tmp_path / "dup2.jpg"  # This will be marked false positive
    
    # Original has no EXIF
    photo_orig = make_photo_with_exif(orig, {})
    
    # Dup1 has Make field
    photo_dup1 = make_photo_with_exif(dup1, {"0th.Make": b"Canon"})
    
    # Dup2 (false positive) has Model field
    photo_dup2 = make_photo_with_exif(dup2_fp, {"0th.Model": b"EOS"})
    
    # Without false positive marking
    missing, _ = compute_missing_and_conflicting_exif(
        photo_orig, [photo_dup1, photo_dup2]
    )
    assert "0th.Make" in missing
    assert "0th.Model" in missing
    
    # With dup2 marked as false positive
    false_positives = {dup2_fp}
    missing, _ = compute_missing_and_conflicting_exif(
        photo_orig, [photo_dup1, photo_dup2], false_positives
    )
    assert "0th.Make" in missing
    assert "0th.Model" not in missing  # Should be excluded


def test_false_positives_excluded_from_conflicting_exif(tmp_path):
    """False positive duplicates should not contribute to conflicting EXIF fields."""
    orig = tmp_path / "orig.jpg"
    dup1 = tmp_path / "dup1.jpg"
    dup2_fp = tmp_path / "dup2.jpg"  # This will be marked false positive
    
    # Original has Make field
    photo_orig = make_photo_with_exif(orig, {"0th.Make": b"Canon"})
    
    # Dup1 has different Make
    photo_dup1 = make_photo_with_exif(dup1, {"0th.Make": b"Nikon"})
    
    # Dup2 (false positive) has yet another Make
    photo_dup2 = make_photo_with_exif(dup2_fp, {"0th.Make": b"Sony"})
    
    # Without false positive marking
    _, conflicting = compute_missing_and_conflicting_exif(
        photo_orig, [photo_dup1, photo_dup2]
    )
    assert "0th.Make" in conflicting
    # Last duplicate wins, so it should be Sony
    assert conflicting["0th.Make"][1] == b"Sony"
    
    # With dup2 marked as false positive
    false_positives = {dup2_fp}
    _, conflicting = compute_missing_and_conflicting_exif(
        photo_orig, [photo_dup1, photo_dup2], false_positives
    )
    assert "0th.Make" in conflicting
    # Should now be Nikon since Sony is excluded
    assert conflicting["0th.Make"][1] == b"Nikon"


def test_null_values_ignored_in_missing_exif(tmp_path):
    """Null values should not overwrite non-null values in missing EXIF."""
    orig = tmp_path / "orig.jpg"
    dup1 = tmp_path / "dup1.jpg"
    dup2 = tmp_path / "dup2.jpg"
    
    # Original has no EXIF
    photo_orig = make_photo_with_exif(orig, {})
    
    # Dup1 has Make field with good value
    photo_dup1 = make_photo_with_exif(dup1, {"0th.Make": b"Canon"})
    
    # Dup2 has no EXIF (simulating null values)
    photo_dup2 = make_photo_with_exif(dup2, {})
    
    # Process dup1 first (has value), then dup2 (has null)
    missing, _ = compute_missing_and_conflicting_exif(
        photo_orig, [photo_dup1, photo_dup2]
    )
    assert "0th.Make" in missing
    assert missing["0th.Make"] == b"Canon"  # Should keep the good value
    
    # Also test with dup2 first (null), then dup1 (has value)
    missing, _ = compute_missing_and_conflicting_exif(
        photo_orig, [photo_dup2, photo_dup1]
    )
    assert "0th.Make" in missing
    assert missing["0th.Make"] == b"Canon"  # Should still get the good value


def test_reload_exif_respects_false_positives(tmp_path):
    """reload_exif_and_recalculate should exclude false positives."""
    orig = tmp_path / "orig.jpg"
    dup1 = tmp_path / "dup1.jpg"
    dup2_fp = tmp_path / "dup2.jpg"
    
    # Create photos with EXIF
    photo_orig = make_photo_with_exif(orig, {})
    photo_dup1 = make_photo_with_exif(dup1, {"0th.Make": b"Canon"})
    photo_dup2 = make_photo_with_exif(dup2_fp, {"0th.Model": b"EOS"})
    
    dup_set = DuplicateSet(
        original=photo_orig,
        duplicates=[photo_dup1, photo_dup2]
    )
    dup_set.false_positive_paths.add(dup2_fp)
    
    reload_exif_and_recalculate(dup_set)
    
    # Model should not be in missing since dup2 is false positive
    assert "0th.Make" in dup_set.missing_exif
    assert "0th.Model" not in dup_set.missing_exif


def test_reload_exif_ignores_null_values(tmp_path):
    """reload_exif_and_recalculate should ignore null values in missing fields."""
    orig = tmp_path / "orig.jpg"
    dup1 = tmp_path / "dup1.jpg"
    dup2 = tmp_path / "dup2.jpg"
    
    # Create photos with EXIF
    photo_orig = make_photo_with_exif(orig, {})
    photo_dup1 = make_photo_with_exif(dup1, {"0th.Make": b"Canon"})
    photo_dup2 = make_photo_with_exif(dup2, {})
    
    dup_set = DuplicateSet(
        original=photo_orig,
        duplicates=[photo_dup1, photo_dup2]
    )
    
    reload_exif_and_recalculate(dup_set)
    
    # Should have the good value from dup1
    assert "0th.Make" in dup_set.missing_exif
    assert dup_set.missing_exif["0th.Make"] == b"Canon"
