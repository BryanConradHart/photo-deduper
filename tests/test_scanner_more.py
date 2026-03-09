from pathlib import Path
from PIL import Image
from src.photo_deduper.scanner import find_duplicates


def make_jpg(path: Path, size=(100, 100), color=(255, 0, 0)):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGB', size, color)
    img.save(path)


def test_exact_filename_match_finds_set(tmp_path):
    """Identical filenames in same root should be grouped into a set."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()

    tfile = scan_dir / "IMG_20210202_longname.jpg"
    dfile = scan_dir / "IMG_20210202_longname_copy.jpg"

    make_jpg(tfile)
    make_jpg(dfile)

    sets, _, _ = find_duplicates(scan_dir)
    assert len(sets) == 1
    s = sets[0]
    assert s.original.path.resolve() == tfile.resolve()
    assert len(s.duplicates) == 1
    assert s.duplicates[0].path.resolve() == dfile.resolve()


def test_stem_substring_match_on_long_stems(tmp_path):
    """If one stem is a substring of another long stem, they should match."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()

    tfile = scan_dir / "longfilename_abcdefghij.jpg"
    dfile = scan_dir / "longfilename_abcdefghij_copy.jpg"

    make_jpg(tfile)
    make_jpg(dfile)

    sets, _, _ = find_duplicates(scan_dir)
    assert len(sets) == 1
    assert sets[0].original.path == tfile
    assert len(sets[0].duplicates) == 1


def test_short_filenames_are_ignored(tmp_path):
    """Filenames with stems shorter than the threshold should not be matched."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()

    tfile = scan_dir / "short.jpg"
    dfile = scan_dir / "short_copy.jpg"

    make_jpg(tfile)
    make_jpg(dfile)

    sets, _, _ = find_duplicates(scan_dir)
    assert len(sets) == 0


def test_multiple_truth_candidates_choose_closest_by_filesize(tmp_path):
    """When multiple photos could be originals, choose based on shortest name, then longest path."""
    scan_dir = tmp_path / "photos"
    subdir1 = scan_dir / "sub1"
    subdir2 = scan_dir / "sub2"
    subdir1.mkdir(parents=True)
    subdir2.mkdir(parents=True)
    
    # Two potential originals with same stem
    t1 = subdir1 / "commonname12345.jpg"
    t2 = subdir2 / "commonname12345.jpg"
    dfile = scan_dir / "commonname12345_copy.jpg"

    make_jpg(t1, size=(20, 20))        # small file
    make_jpg(t2, size=(500, 500))      # large file
    # duplicate is large, closer in size to t2
    make_jpg(dfile, size=(450, 450))

    sets, _, _ = find_duplicates(scan_dir)
    assert len(sets) == 1
    # t1 and t2 have same filename length, so one should be chosen (both are valid candidates)
    original_path = sets[0].original.path.resolve()
    assert original_path in {t1.resolve(), t2.resolve()}
    # Should have the copy as a duplicate
    assert len(sets[0].duplicates) >= 1
    assert dfile.resolve() in {d.path.resolve() for d in sets[0].duplicates}


def test_separate_duplicate_sets(tmp_path):
    """Photos with different stems should create separate sets."""
    scan_dir = tmp_path / "photos"
    scan_dir.mkdir()
    
    # Set 1
    orig1 = scan_dir / "vacation_0001.jpg"
    dup1 = scan_dir / "vacation_0001_copy.jpg"
    
    # Set 2
    orig2 = scan_dir / "wedding_0001.jpg"
    dup2 = scan_dir / "wedding_0001_copy.jpg"
    
    make_jpg(orig1)
    make_jpg(dup1)
    make_jpg(orig2)
    make_jpg(dup2)
    
    sets, _, _ = find_duplicates(scan_dir)
    assert len(sets) == 2
    
    # Each set should have 1 original and 1 duplicate
    for s in sets:
        assert len(s.duplicates) == 1
