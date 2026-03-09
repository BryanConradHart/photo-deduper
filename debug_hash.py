"""Debug script to investigate why visual hashing fails for two obviously different photos."""
from PIL import Image, ImageOps
import imagehash
from pathlib import Path

p1 = Path(r'\\vault\bryan\home-media\archive\2007\Aug 19 and 26\Picture 023.jpg')
p2 = Path(r'\\vault\bryan\home-media\archive\2007\July 28\Picture 023.jpg')

print(f"File 1 exists: {p1.exists()}")
print(f"File 2 exists: {p2.exists()}")
print()

# Raw (no EXIF rotation)
with Image.open(p1) as img1:
    h1 = imagehash.dhash(img1)
    print(f"Image 1 raw:  size={img1.size}, dhash={h1}")

with Image.open(p2) as img2:
    h2 = imagehash.dhash(img2)
    print(f"Image 2 raw:  size={img2.size}, dhash={h2}")

dist = h1 - h2
print(f"Raw dhash distance: {dist}  (threshold=15, similar={dist <= 15})")
print()

# With EXIF rotation applied
with Image.open(p1) as img1:
    img1_fixed = ImageOps.exif_transpose(img1)
    h1_fixed = imagehash.dhash(img1_fixed)
    print(f"Image 1 EXIF: size={img1_fixed.size}, dhash={h1_fixed}")

with Image.open(p2) as img2:
    img2_fixed = ImageOps.exif_transpose(img2)
    h2_fixed = imagehash.dhash(img2_fixed)
    print(f"Image 2 EXIF: size={img2_fixed.size}, dhash={h2_fixed}")

dist_fixed = h1_fixed - h2_fixed
print(f"EXIF dhash distance: {dist_fixed}  (threshold=15, similar={dist_fixed <= 15})")
print()

# Try other hash algorithms
with Image.open(p1) as img1:
    ph1 = imagehash.phash(img1)
    ah1 = imagehash.average_hash(img1)

with Image.open(p2) as img2:
    ph2 = imagehash.phash(img2)
    ah2 = imagehash.average_hash(img2)

print(f"phash distance (raw): {ph1 - ph2}")
print(f"ahash distance (raw): {ah1 - ah2}")

# EXIF-corrected other hashes
with Image.open(p1) as img1:
    img1f = ImageOps.exif_transpose(img1)
    ph1f = imagehash.phash(img1f)
    ah1f = imagehash.average_hash(img1f)

with Image.open(p2) as img2:
    img2f = ImageOps.exif_transpose(img2)
    ph2f = imagehash.phash(img2f)
    ah2f = imagehash.average_hash(img2f)

print(f"phash distance (EXIF): {ph1f - ph2f}")
print(f"ahash distance (EXIF): {ah1f - ah2f}")
print()

# Check EXIF orientation tags
import piexif
for label, path in [("Image 1", p1), ("Image 2", p2)]:
    try:
        exif_dict = piexif.load(str(path))
        orientation = exif_dict.get("0th", {}).get(piexif.ImageIFD.Orientation, "not set")
        print(f"{label} EXIF Orientation: {orientation}")
    except Exception as e:
        print(f"{label} EXIF Orientation: error - {e}")
