import shutil
from pathlib import Path
from PIL import Image
import piexif
from src.photo_deduper.scanner import find_duplicates


def make_jpg(path: Path, size=(100,100), color=(255,0,0), exif_bytes=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGB', size, color)
    if exif_bytes:
        img.save(path, exif=exif_bytes)
    else:
        img.save(path)


def test_simple_duplicate(tmp_path):
    """Scan single directory and find duplicates within it."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()
    
    original = scan_dir / "IMG_20200101_000000_abcd.jpg"
    duplicate = scan_dir / "IMG_20200101_000000_abcd_copy.jpg"

    make_jpg(original)
    make_jpg(duplicate)

    sets, _, _ = find_duplicates(scan_dir, max_size_diff=200000)
    assert len(sets) == 1
    s = sets[0]
    assert s.original.path == original
    assert len(s.duplicates) == 1
    assert s.duplicates[0].path == duplicate


def test_size_threshold(tmp_path):
    """Files with size difference exceeding threshold should not match."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()
    
    original = scan_dir / "verylongname0001.jpg"
    duplicate = scan_dir / "verylongname0001_copy.jpg"

    # create two files with different sizes
    make_jpg(original, size=(10,10))
    # larger file
    make_jpg(duplicate, size=(500,500))

    sets, _, _ = find_duplicates(scan_dir, max_size_diff=1000)
    assert len(sets) == 0


def test_multiple_duplicates_of_same_original(tmp_path):
    """One original can have multiple duplicates."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()
    
    original = scan_dir / "photo_20210101.jpg"
    dup1 = scan_dir / "photo_20210101_v1.jpg"
    dup2 = scan_dir / "photo_20210101_v2.jpg"
    
    make_jpg(original)
    make_jpg(dup1)
    make_jpg(dup2)
    
    sets, _, _ = find_duplicates(scan_dir)
    assert len(sets) == 1
    s = sets[0]
    assert s.original.path == original
    assert len(s.duplicates) == 2
    assert {d.path for d in s.duplicates} == {dup1, dup2}


def test_original_selection_shortest_name(tmp_path):
    """Original is the one with shortest filename."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()
    
    short = scan_dir / "photo_archive.jpg"  # shortest filename
    long = scan_dir / "photo_archive_backup.jpg"  # longer filename, same stem
    
    make_jpg(short)
    make_jpg(long)
    
    sets, _, _ = find_duplicates(scan_dir)
    assert len(sets) == 1
    assert sets[0].original.path == short
    assert len(sets[0].duplicates) == 1


def test_original_selection_longest_path_for_ties(tmp_path):
    """When filenames are equal, choose longest path."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()
    
    subdir = scan_dir / "subdir"
    subdir.mkdir()
    
    # Same filename but one in subdir (longer path)
    root_file = scan_dir / "samename.jpg"
    sub_file = subdir / "samename.jpg"
    
    make_jpg(root_file)
    make_jpg(sub_file)
    
    sets, _, _ = find_duplicates(scan_dir)
    assert len(sets) == 1
    # The one with longer path should be original
    assert sets[0].original.path == sub_file
    assert len(sets[0].duplicates) == 1


def test_visual_distance_ordering(tmp_path):
    """Duplicate sets should be ordered by max visual distance (descending)."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()
    
    # Create three duplicate sets with different visual characteristics
    # Set 1: Very similar images (low distance)
    set1_orig = scan_dir / "similar_photo.jpg"
    set1_dup = scan_dir / "similar_photo_copy.jpg"
    make_jpg(set1_orig, color=(100, 100, 100))
    make_jpg(set1_dup, color=(101, 101, 101))  # Almost identical
    
    # Set 2: Moderately different images (medium distance)
    set2_orig = scan_dir / "medium_photo.jpg"
    set2_dup = scan_dir / "medium_photo_copy.jpg"
    make_jpg(set2_orig, color=(50, 100, 150))
    make_jpg(set2_dup, color=(100, 150, 200))  # Somewhat different
    
    # Set 3: Very different images (high distance)
    set3_orig = scan_dir / "different_photo.jpg"
    set3_dup = scan_dir / "different_photo_copy.jpg"
    make_jpg(set3_orig, color=(0, 0, 0))
    make_jpg(set3_dup, color=(255, 255, 255))  # Very different
    
    sets, _, _ = find_duplicates(scan_dir)
    
    # Should have 3 sets
    assert len(sets) == 3
    
    # All sets should have max_visual_distance calculated
    for s in sets:
        assert s.max_visual_distance is not None
    
    # Sets should be ordered by descending max_visual_distance
    # (highest distance = lowest confidence = shown first)
    for i in range(len(sets) - 1):
        assert sets[i].max_visual_distance >= sets[i + 1].max_visual_distance


def test_visual_distance_tiebreaker(tmp_path):
    """When visual distances are equal, sort by original filepath."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()
    
    # Create two duplicate sets with identical visual characteristics
    # Set 1: path starts with 'a'
    set1_orig = scan_dir / "a_photo_first.jpg"
    set1_dup = scan_dir / "a_photo_first_copy.jpg"
    make_jpg(set1_orig, color=(128, 128, 128))
    make_jpg(set1_dup, color=(128, 128, 128))  # Identical
    
    # Set 2: path starts with 'z'
    set2_orig = scan_dir / "z_photo_second.jpg"
    set2_dup = scan_dir / "z_photo_second_copy.jpg"
    make_jpg(set2_orig, color=(128, 128, 128))
    make_jpg(set2_dup, color=(128, 128, 128))  # Identical
    
    sets, _, _ = find_duplicates(scan_dir)
    
    # Should have 2 sets
    assert len(sets) == 2
    
    # Both should have the same (or very similar) max_visual_distance
    assert abs(sets[0].max_visual_distance - sets[1].max_visual_distance) < 2
    
    # Should be sorted by original path (lexicographic)
    assert str(sets[0].original.path) < str(sets[1].original.path)
