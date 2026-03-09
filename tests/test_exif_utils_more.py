from pathlib import Path
from PIL import Image
import piexif
from src.photo_deduper.exif_utils import read_exif, write_exif_fields, compare_exif


def make_jpg(path: Path, exif_bytes=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGB', (10, 10), (255, 255, 255))
    if exif_bytes:
        img.save(path, exif=exif_bytes)
    else:
        img.save(path)


def make_exif_bytes(mapping: dict):
    # helper that writes simple ascii to 0th ImageDescription (tag 270) when requested
    zeroth = {}
    for k, v in mapping.items():
        if k == 'ImageDescription':
            zeroth[270] = v.encode('utf-8')
    exif_dict = {"0th": zeroth, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
    return piexif.dump(exif_dict)


def test_read_exif_returns_empty_for_no_exif(tmp_path):
    p = tmp_path / "a.jpg"
    make_jpg(p)
    ex = read_exif(p)
    assert isinstance(ex, dict)
    assert len(ex) == 0


def test_compare_exif_detects_missing_and_conflicts():
    truth = {"0th.ImageDescription": b"hello", "0th.Make": b"Cam"}
    dup = {"0th.ImageDescription": b"helloDifferent", "0th.Model": b"X100"}
    missing, conflicts = compare_exif(truth, dup)
    assert "0th.Model" in missing and missing["0th.Model"] == b"X100"
    assert "0th.ImageDescription" in conflicts and conflicts["0th.ImageDescription"][0] == b"hello"


def test_write_exif_adds_field_and_readable(tmp_path):
    p = tmp_path / "b.jpg"
    make_jpg(p)
    # write a known 0th tag
    ok = write_exif_fields(p, {"0th.ImageDescription": b"desc-from-test"})
    assert ok is True
    ex = read_exif(p)
    # the exact tag should now exist and equal the written bytes
    assert "0th.ImageDescription" in ex
    assert ex["0th.ImageDescription"] == b"desc-from-test"


def test_write_exif_normalizes_malformed_undefined_values(monkeypatch, tmp_path):
    p = tmp_path / "undefined_tag.jpg"
    make_jpg(p)

    captured = {}

    def fake_load(source):
        if isinstance(source, str):
            return {
                "0th": {},
                "Exif": {41729: 1},  # SceneType (UNDEFINED) malformed as int
                "GPS": {},
                "1st": {},
                "thumbnail": None,
            }
        return {
            "0th": {},
            "Exif": {},
            "GPS": {},
            "1st": {},
            "thumbnail": None,
        }

    def fake_dump(exif_dict):
        captured["scene_type"] = exif_dict["Exif"].get(41729)
        return b"EXIF"

    monkeypatch.setattr(piexif, "load", fake_load)
    monkeypatch.setattr(piexif, "dump", fake_dump)
    monkeypatch.setattr(piexif, "insert", lambda exif_bytes, path: None)

    ok = write_exif_fields(p, {"GPS.GPSLatitudeRef": b"N"})
    assert ok is True
    assert captured["scene_type"] == b"\x01"
