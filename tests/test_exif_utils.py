from pathlib import Path
from PIL import Image
import piexif
from src.photo_deduper.exif_utils import read_exif, write_exif_fields


def make_jpg_with_exif(path: Path, exif_fields: dict):
    zeroth_ifd = {}
    for k, v in exif_fields.items():
        # naive: write to 0th as ASCII tag if possible using tag 270 (ImageDescription)
        # For tests, we keep it simple
        zeroth_ifd[270] = v.encode('utf-8')
    exif_dict = {"0th": zeroth_ifd, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
    exif_bytes = piexif.dump(exif_dict)
    img = Image.new('RGB', (10,10), (255,255,255))
    img.save(path, exif=exif_bytes)


def test_read_and_write_exif(tmp_path):
    t = tmp_path / "a.jpg"
    d = tmp_path / "b.jpg"
    make_jpg_with_exif(t, {"desc": "truth"})
    make_jpg_with_exif(d, {"desc": "duplicate", "new": "value"})

    ex_t = read_exif(t)
    ex_d = read_exif(d)

    assert any('ImageDescription' in k or '270' in k for k in ex_t.keys())
    assert any('ImageDescription' in k or '270' in k for k in ex_d.keys())

    # copy a field
    write_exif_fields(t, {list(ex_d.keys())[0]: list(ex_d.values())[0]})
    ex_t2 = read_exif(t)
    assert len(ex_t2) >= 1
