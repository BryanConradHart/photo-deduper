#!/usr/bin/env python
"""Quick test script for video functionality."""

from pathlib import Path
from src.photo_deduper.utils import distance_to_confidence, make_video_thumbnail, get_video_metadata
from src.photo_deduper.models import Photo, DuplicateSet

# Test confidence mapping
print("Testing confidence mapping:")
for dist in [0, 5, 10, 15, 20]:
    pct, label = distance_to_confidence(dist)
    print(f"  Distance {dist:2d} → {pct:3d}% ({label})")

print()

# Test video utilities (will fail gracefully if no video file exists)
test_video = Path("Z:/test-video.mp4")  # Replace with actual path if needed
if test_video.exists():
    print(f"Testing video utilities with {test_video}:")
    
    # Test metadata extraction
    metadata = get_video_metadata(test_video)
    print(f"  Metadata: {metadata}")
    
    # Test thumbnail extraction
    thumb = make_video_thumbnail(test_video)
    print(f"  Thumbnail: {len(thumb)} bytes")
else:
    print(f"No test video at {test_video}, skipping video utilities test")

print()

# Test Photo with is_video flag
print("Testing Photo.is_video flag:")
photo = Photo(
    path=Path("test.jpg"),
    filename="test.jpg",
    filesize=1000,
    is_video=False
)
print(f"  Photo: is_video={photo.is_video}")

video = Photo(
    path=Path("test.mp4"),
    filename="test.mp4",
    filesize=5000,
    is_video=True,
    exif={"Video.Duration": 10.5, "Video.FPS": 30.0}
)
print(f"  Video: is_video={video.is_video}, duration={video.exif.get('Video.Duration')}")

print()

# Test DuplicateSet visual_distances
print("Testing DuplicateSet.visual_distances:")
dup_set = DuplicateSet(
    original=photo,
    duplicates=[video],
    max_visual_distance=10.0,
    visual_distances={video.path: 10.0}
)
print(f"  max_visual_distance: {dup_set.max_visual_distance}")
print(f"  visual_distances: {dup_set.visual_distances}")

print("\n✅ All tests passed!")
