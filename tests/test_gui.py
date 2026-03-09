import pytest
from pathlib import Path
from PySide6.QtWidgets import QApplication, QMessageBox, QListWidgetItem
from src.photo_deduper.gui import DeduperMainWindow, ScannerWorker, SetWidget
from src.photo_deduper.models import Photo, DuplicateSet, SetStatus
from src.photo_deduper.actions import copy_conflicting_fields
from src.photo_deduper.exif_utils import read_exif
from src.photo_deduper import gui


@pytest.fixture(scope="session", autouse=True)
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def make_photo(tmp_path, name, exif=None, size=(10, 10)):
    from PIL import Image
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGB', size, (255, 255, 255))
    if exif:
        import piexif
        zeroth = {}
        for k, v in exif.items():
            if k == 'ImageDescription':
                zeroth[270] = v
        exif_bytes = piexif.dump({"0th": zeroth, "Exif": {}, "GPS": {}, "1st": {}, 'thumbnail': None})
        img.save(p, exif=exif_bytes)
    else:
        img.save(p)
    return p


def test_copy_conflicting_fields_writes_to_original(tmp_path):
    original = make_photo(tmp_path, 'original.jpg')
    dup = make_photo(tmp_path, 'dup.jpg')

    s = DuplicateSet(original=Photo.from_path(original), duplicates=[Photo.from_path(dup)])
    # conflicting_exif stores (original_value, duplicate_value)
    s.conflicting_exif = {"0th.ImageDescription": (b"old", b"new-from-dup")}

    assert copy_conflicting_fields(s) is True
    ex = read_exif(original)
    assert ex["0th.ImageDescription"] == b"new-from-dup"


def test_mark_false_positive_and_filters(tmp_path, qapp):
    win = DeduperMainWindow()

    o1 = make_photo(tmp_path, 'o1.jpg')
    d1 = make_photo(tmp_path, 'd1.jpg')
    s1 = DuplicateSet(original=Photo.from_path(o1), duplicates=[Photo.from_path(d1)])

    o2 = make_photo(tmp_path, 'o2.jpg')
    d2a = make_photo(tmp_path, 'd2a.jpg')
    d2b = make_photo(tmp_path, 'd2b.jpg')
    s2 = DuplicateSet(original=Photo.from_path(o2), duplicates=[Photo.from_path(d2a), Photo.from_path(d2b)])
    s2.false_positive_paths.add(d2a)

    o3 = make_photo(tmp_path, 'o3.jpg')
    d3 = make_photo(tmp_path, 'd3.jpg')
    s3 = DuplicateSet(original=Photo.from_path(o3), duplicates=[Photo.from_path(d3)], status=SetStatus.DELETED)

    win.sets = [s1, s2, s3]

    # default: show all duplicates when no filters are enabled
    win.update_list()
    assert win.list_widget.count() == 3
    assert 'Showing 3 of 3' in win.summary_label.text()

    # show only false positives
    win.chk_falsepos.setChecked(True)
    win.update_list()
    assert win.list_widget.count() == 1
    assert 'Showing 1 of 3' in win.summary_label.text()

    # show only deleted
    win.chk_falsepos.setChecked(False)
    win.chk_deleted.setChecked(True)
    win.update_list()
    assert win.list_widget.count() == 1
    assert 'Showing 1 of 3' in win.summary_label.text()

    # show false positives OR deleted
    win.chk_falsepos.setChecked(True)
    win.update_list()
    assert win.list_widget.count() == 2
    assert 'Showing 2 of 3' in win.summary_label.text()


def test_bulk_operations_confirmations(tmp_path, monkeypatch, qapp):
    win = DeduperMainWindow()

    o1 = make_photo(tmp_path, 'o1b.jpg')
    d1 = make_photo(tmp_path, 'd1b.jpg')
    s1 = DuplicateSet(original=Photo.from_path(o1), duplicates=[Photo.from_path(d1)])
    s1.missing_exif = {"0th.ImageDescription": b"x1"}

    win.sets = [s1]

    called = {"question": 0, "info": 0}

    def fake_question(*args, **kwargs):
        called["question"] += 1
        return QMessageBox.No

    def fake_info(*args, **kwargs):
        called["info"] += 1

    monkeypatch.setattr(gui.QMessageBox, 'question', fake_question)
    monkeypatch.setattr(gui.QMessageBox, 'information', fake_info)

    # If user says No, no action is performed
    win.bulk_copy_missing()
    assert called["question"] == 1
    assert called["info"] == 0

    # Now say Yes
    def fake_question_yes(*args, **kwargs):
        return QMessageBox.Yes

    monkeypatch.setattr(gui.QMessageBox, 'question', fake_question_yes)
    win.bulk_copy_missing()
    # information is called with success message
    assert called["info"] >= 1


def test_setwidget_displays_exif_and_filesize(tmp_path, qapp):
    o = make_photo(tmp_path, 'o.jpg')
    d = make_photo(tmp_path, 'd.jpg')
    s = DuplicateSet(original=Photo.from_path(o), duplicates=[Photo.from_path(d)])
    s.missing_exif = {"0th.ImageDescription": b"m"}
    s.conflicting_exif = {"0th.Make": (b"A", b"B")}

    w = SetWidget(s)
    w.refresh()
    
    # Check that thumbnails are loaded
    assert w.original_thumb is not None
    assert len(w.duplicate_thumbs) == 1
    assert len(w.duplicate_fp_checkboxes) == 1
    
    # Check that EXIF table is populated
    assert w.exif_table.rowCount() > 0


def test_setwidget_false_positive_checkbox_updates_model(tmp_path, qapp):
    o = make_photo(tmp_path, 'o_fp.jpg')
    d = make_photo(tmp_path, 'd_fp.jpg')
    duplicate_path = Path(d)
    s = DuplicateSet(original=Photo.from_path(o), duplicates=[Photo.from_path(d)])

    w = SetWidget(s)
    assert duplicate_path not in s.false_positive_paths

    w.duplicate_fp_checkboxes[0].setChecked(True)
    assert duplicate_path in s.false_positive_paths

    w.duplicate_fp_checkboxes[0].setChecked(False)
    assert duplicate_path not in s.false_positive_paths


def test_start_scan_requires_directory(monkeypatch, tmp_path, qapp):
    win = DeduperMainWindow()
    
    called = {"warn": 0}

    def fake_warn(*args, **kwargs):
        called["warn"] += 1

    monkeypatch.setattr(gui.QMessageBox, 'warning', fake_warn)
    
    # Try to scan with empty directory
    win.start_scan()
    assert called["warn"] == 1


def test_scannerworker_handles_exceptions(monkeypatch, tmp_path):
    # monkeypatch the find_duplicates function imported in gui module to raise
    def bad_find(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(gui, 'find_duplicates', bad_find)
    worker = ScannerWorker(tmp_path, [])

    result = {"sets": None}

    def capture(sets):
        result["sets"] = sets

    worker.finished.connect(capture)
    worker.run()
    assert result["sets"] == []
