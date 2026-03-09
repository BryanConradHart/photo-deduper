"""Tests for glob-based original selection and reselection."""
from pathlib import Path
from PIL import Image
from src.photo_deduper.scanner import find_duplicates, reselect_originals, choose_original
from src.photo_deduper.models import Photo


def make_jpg(path: Path, size=(100, 100), color=(255, 0, 0)):
    """Create a test JPEG file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGB', size, color)
    img.save(path)


def test_choose_original_glob_priority(tmp_path):
    """File matching glob pattern should be prioritized as original over shorter filename."""
    scan_dir = tmp_path / "photos"
    originals_dir = scan_dir / "originals"
    originals_dir.mkdir(parents=True)
    
    # Create files with matching stems: one with shorter name, one in originals/ folder
    short_name = scan_dir / "photo_archive.jpg"
    long_in_originals = originals_dir / "photo_archive_backup.jpg"
    
    make_jpg(short_name)
    make_jpg(long_in_originals)
    
    # Without glob, short_name should be original (shorter filename)
    sets, _, _ = find_duplicates(scan_dir)
    assert len(sets) == 1
    assert sets[0].original.path == short_name
    
    # With glob matching originals/*, long_in_originals should be original
    sets, _, _ = find_duplicates(scan_dir, original_globs=['originals/*'])
    assert len(sets) == 1
    assert sets[0].original.path == long_in_originals


def test_choose_original_glob_with_tiebreak(tmp_path):
    """When multiple files match glob, shortest name wins, then longest path."""
    scan_dir = tmp_path / "photos"
    originals1 = scan_dir / "originals1"
    originals2 = scan_dir / "originals2"
    originals1.mkdir(parents=True)
    originals2.mkdir(parents=True)
    
    # Files with matching stems - both match the glob pattern
    file1 = originals1 / "photo_long_name.jpg"
    file2 = originals2 / "photo_long.jpg"  # Shorter name
    other = scan_dir / "photo_long_copy.jpg"
    
    make_jpg(file1)
    make_jpg(file2)
    make_jpg(other)
    
    # With glob 'originals*/*', both file1 and file2 match
    # file2 should win (shorter name)
    sets, _, _ = find_duplicates(scan_dir, original_globs=['originals*/*'])
    assert len(sets) == 1
    assert sets[0].original.path == file2


def test_choose_original_no_glob_match_fallback(tmp_path):
    """When no files match glob, fall back to normal behavior (shortest name)."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()
    
    short = scan_dir / "photo_short.jpg" 
    long = scan_dir / "photo_short_backup.jpg"
    
    make_jpg(short)
    make_jpg(long)
    
    # Glob that doesn't match any files
    sets, _, _ = find_duplicates(scan_dir, original_globs=['nonexistent/*'])
    assert len(sets) == 1
    # Should fall back to shortest name
    assert sets[0].original.path == short


def test_choose_original_multiple_globs(tmp_path):
    """Multiple glob patterns should all be checked."""
    scan_dir = tmp_path / "photos"
    originals = scan_dir / "originals"
    camera = scan_dir / "Camera"
    originals.mkdir(parents=True)
    camera.mkdir(parents=True)
    
    file_orig = originals / "photo_archive_long.jpg"
    file_camera = camera / "photo_archive_longer.jpg"
    file_other = scan_dir / "photo_archive.jpg"
    
    make_jpg(file_orig)
    make_jpg(file_camera)
    make_jpg(file_other)
    
    # Both originals/* and Camera/* should match
    sets, _, _ = find_duplicates(scan_dir, original_globs=['originals/*', 'Camera/*'])
    assert len(sets) == 1
    # Among matched files, file_other has shortest name but doesn't match glob,
    # so among glob matches, file_orig is shortest
    assert sets[0].original.path == file_orig


def test_choose_original_deep_path_glob(tmp_path):
    """Glob patterns with ** should match deep paths."""
    scan_dir = tmp_path / "photos"
    deep_orig = scan_dir / "a" / "b" / "originals" / "photo_long_name.jpg"
    shallow = scan_dir / "photo_long.jpg"
    
    deep_orig.parent.mkdir(parents=True)
    make_jpg(deep_orig)
    make_jpg(shallow)
    
    # **/ should match at any depth
    sets, _, _ = find_duplicates(scan_dir, original_globs=['**/originals/*'])
    assert len(sets) == 1
    assert sets[0].original.path == deep_orig


def test_reselect_originals_swaps_correctly(tmp_path):
    """Reselecting originals should swap original and duplicates."""
    scan_dir = tmp_path / "photos"
    originals_dir = scan_dir / "originals"
    originals_dir.mkdir(parents=True)
    
    short = scan_dir / "photo_archive.jpg"
    long_in_originals = originals_dir / "photo_archive_backup.jpg"
    
    make_jpg(short)
    make_jpg(long_in_originals)
    
    # Initially scan without glob
    sets, _, hashes = find_duplicates(scan_dir)
    assert len(sets) == 1
    assert sets[0].original.path == short
    assert len(sets[0].duplicates) == 1
    assert sets[0].duplicates[0].path == long_in_originals
    
    # Reselect with glob
    reselect_originals(sets, glob_patterns=['originals/*'], base_dir=scan_dir, hashes=hashes)
    
    # Now long_in_originals should be original
    assert sets[0].original.path == long_in_originals
    assert len(sets[0].duplicates) == 1
    assert sets[0].duplicates[0].path == short


def test_reselect_originals_recomputes_exif(tmp_path):
    """Reselecting originals should recompute EXIF diffs."""
    scan_dir = tmp_path / "photos"
    originals_dir = scan_dir / "originals"
    originals_dir.mkdir(parents=True)
    
    short = scan_dir / "photo_archive.jpg"
    long_in_originals = originals_dir / "photo_archive_backup.jpg"
    
    make_jpg(short)
    make_jpg(long_in_originals)
    
    # Initial scan
    sets, _, hashes = find_duplicates(scan_dir)
    assert len(sets) == 1
    
    # Note the original missing/conflicting fields before reselection
    # (In this test they'll both be empty since we're using test images without EXIF,
    # but the recomputation should still happen)
    
    # Reselect
    reselect_originals(sets, glob_patterns=['originals/*'], base_dir=scan_dir, hashes=hashes)
    
    # Visual distances should be recomputed
    assert sets[0].max_visual_distance is not None
    assert len(sets[0].visual_distances) == 1


def test_reselect_originals_preserves_false_positive_paths(tmp_path):
    """Reselecting originals should preserve locked fields and valid per-file false-positive markers."""
    scan_dir = tmp_path / "photos"
    originals_dir = scan_dir / "originals"
    originals_dir.mkdir(parents=True)
    
    short = scan_dir / "photo_archive.jpg"
    long_in_originals = originals_dir / "photo_archive_backup.jpg"
    copy = scan_dir / "photo_archive_copy.jpg"
    
    make_jpg(short)
    make_jpg(long_in_originals)
    make_jpg(copy)
    
    # Initial scan
    sets, _, hashes = find_duplicates(scan_dir)
    assert len(sets) == 1
    
    # Mark one duplicate as false positive and add locked fields
    sets[0].false_positive_paths.add(copy)
    sets[0].locked_fields.add('DateTime')
    
    # Reselect
    reselect_originals(sets, glob_patterns=['originals/*'], base_dir=scan_dir, hashes=hashes)
    
    # Locked fields and false-positive markers should be preserved
    assert 'DateTime' in sets[0].locked_fields
    assert copy in sets[0].false_positive_paths
    
    # But original should have changed
    assert sets[0].original.path == long_in_originals


def test_choose_original_function_directly():
    """Test the choose_original function directly with Photo objects."""
    from src.photo_deduper.models import Photo
    
    # Create test photos
    p1 = Photo(path=Path("/photos/photo.jpg"), filename="photo.jpg", filesize=1000)
    p2 = Photo(path=Path("/photos/originals/photo_backup.jpg"), filename="photo_backup.jpg", filesize=1000)
    p3 = Photo(path=Path("/photos/photo_copy.jpg"), filename="photo_copy.jpg", filesize=1000)
    
    photos = [p1, p2, p3]
    base_dir = Path("/photos")
    
    # Without glob, p1 should be chosen (shortest name)
    original = choose_original(photos, [], base_dir)
    assert original.path == p1.path
    
    # With glob matching originals/*, p2 should be chosen
    original = choose_original(photos, ['originals/*'], base_dir)
    assert original.path == p2.path


def test_glob_with_extension_pattern(tmp_path):
    """Glob patterns with file extensions should work correctly."""
    scan_dir = tmp_path / "photos"
    originals_dir = scan_dir / "originals"
    originals_dir.mkdir(parents=True)
    
    short = scan_dir / "photo_archive.jpg"
    long_in_originals = originals_dir / "photo_archive_backup.jpg"
    
    make_jpg(short)
    make_jpg(long_in_originals)
    
    # Use glob with explicit .jpg extension
    sets, _, _ = find_duplicates(scan_dir, original_globs=['originals/*.jpg'])
    assert len(sets) == 1
    assert sets[0].original.path == long_in_originals
