from PIL import Image
from src.photo_deduper.utils import fast_dhash, fast_dhash_vertical, combined_hash_distance


def _make_half_split(size=(64, 64), left_white=True) -> Image.Image:
    width, height = size
    img = Image.new("L", size, 0)
    for x in range(width):
        value = 255 if (x < width // 2) == left_white else 0
        for y in range(height):
            img.putpixel((x, y), value)
    return img


def _make_horizontal_split(size=(64, 64), top_white=True) -> Image.Image:
    width, height = size
    img = Image.new("L", size, 0)
    for y in range(height):
        value = 255 if (y < height // 2) == top_white else 0
        for x in range(width):
            img.putpixel((x, y), value)
    return img


def test_combined_distance_identical_is_zero():
    img = _make_half_split(left_white=True)
    h_a = fast_dhash(img)
    v_a = fast_dhash_vertical(img)
    h_b = fast_dhash(img)
    v_b = fast_dhash_vertical(img)
    assert combined_hash_distance(h_a, v_a, h_b, v_b) == 0


def test_combined_distance_detects_difference():
    img_a = _make_half_split(left_white=True)
    img_b = _make_half_split(left_white=False)
    h_a = fast_dhash(img_a)
    v_a = fast_dhash_vertical(img_a)
    h_b = fast_dhash(img_b)
    v_b = fast_dhash_vertical(img_b)
    assert combined_hash_distance(h_a, v_a, h_b, v_b) > 0


def test_combined_distance_between_orientations_is_nonzero():
    img_a = _make_half_split(left_white=True)
    img_b = _make_horizontal_split(top_white=True)
    h_a = fast_dhash(img_a)
    v_a = fast_dhash_vertical(img_a)
    h_b = fast_dhash(img_b)
    v_b = fast_dhash_vertical(img_b)
    assert combined_hash_distance(h_a, v_a, h_b, v_b) >= 8
