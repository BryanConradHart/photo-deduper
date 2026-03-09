#!/usr/bin/env python3
"""Test EXIF extraction methods"""

import sys
from pathlib import Path
from PIL import Image
import piexif

# Add src to path
sys.path.insert(0, str(Path(__file__).parent / 'src'))

from src.photo_deduper.exif_utils import read_exif

# Copy the extraction methods from gui.py to test them without GUI dependencies
def _get_date_taken(exif_data: dict) -> str:
    """Extract date from EXIF data"""
    for field in ['Exif.DateTimeOriginal', 'Exif.DateTimeDigitized', '0th.DateTime']:
        if field in exif_data and exif_data[field]:
            value = exif_data[field]
            if isinstance(value, bytes):
                datetime_str = value.decode('utf-8')
            else:
                datetime_str = str(value)
            if ':' in datetime_str and len(datetime_str) >= 10:
                return datetime_str[:10].replace(':', '-')
    return "—"

def _get_time_taken(exif_data: dict) -> str:
    """Extract time from EXIF data"""
    for field in ['Exif.DateTimeOriginal', 'Exif.DateTimeDigitized', '0th.DateTime']:
        if field in exif_data and exif_data[field]:
            value = exif_data[field]
            if isinstance(value, bytes):
                datetime_str = value.decode('utf-8')
            else:
                datetime_str = str(value)
            if ' ' in datetime_str and len(datetime_str) >= 19:
                return datetime_str[11:19]
    return "—"

def _get_gps_info(exif_data: dict) -> str:
    """Extract GPS coordinates from EXIF data"""
    lat = exif_data.get('GPS.GPSLatitude')
    lon = exif_data.get('GPS.GPSLongitude')
    lat_ref = exif_data.get('GPS.GPSLatitudeRef')
    lon_ref = exif_data.get('GPS.GPSLongitudeRef')
    
    if lat and lon:
        def to_degrees(value):
            if isinstance(value, (tuple, list)) and len(value) >= 3:
                try:
                    d = float(value[0][0]) / float(value[0][1])
                    m = float(value[1][0]) / float(value[1][1])
                    s = float(value[2][0]) / float(value[2][1])
                    return d + (m / 60.0) + (s / 3600.0)
                except (ZeroDivisionError, TypeError, ValueError):
                    return None
            return None
        
        lat_deg = to_degrees(lat)
        lon_deg = to_degrees(lon)
        
        if lat_deg is not None and lon_deg is not None:
            lat_dir = lat_ref.decode('utf-8') if isinstance(lat_ref, bytes) else str(lat_ref) if lat_ref else 'N'
            lon_dir = lon_ref.decode('utf-8') if isinstance(lon_ref, bytes) else str(lon_ref) if lon_ref else 'E'
            return f"{lat_deg:.6f}°{lat_dir}, {lon_deg:.6f}°{lon_dir}"
    
    return "—"

# Create a test image with known EXIF data
def create_test_image():
    # Create a simple image
    img = Image.new('RGB', (100, 100), color='red')
    
    # Create EXIF data
    exif_dict = {
        "0th": {
            piexif.ImageIFD.DateTime: b"2023:12:25 14:30:45",
        },
        "Exif": {
            piexif.ExifIFD.DateTimeOriginal: b"2023:12:25 14:30:45",
            piexif.ExifIFD.DateTimeDigitized: b"2023:12:25 14:31:00",
        },
        "GPS": {
            piexif.GPSIFD.GPSLatitudeRef: b"N",
            piexif.GPSIFD.GPSLatitude: ((40, 1), (42, 1), (51, 1)),
            piexif.GPSIFD.GPSLongitudeRef: b"W",
            piexif.GPSIFD.GPSLongitude: ((74, 1), (0, 1), (21, 1)),
        }
    }
    
    exif_bytes = piexif.dump(exif_dict)
    img.save("test_image.jpg", exif=exif_bytes)
    return "test_image.jpg"

# Test the extraction
test_file = create_test_image()
print(f"Created test image: {test_file}")

# Read EXIF data
exif_data = read_exif(test_file)
print(f"\nEXIF data keys: {list(exif_data.keys())}")
print("\nEXIF data:")
for key, value in exif_data.items():
    print(f"  {key}: {value}")

# Test the extraction methods
print("\n" + "="*60)
print("Testing extraction methods:")
print("="*60)

date_taken = _get_date_taken(exif_data)
time_taken = _get_time_taken(exif_data)
gps_info = _get_gps_info(exif_data)

print(f"\nDate Taken: {date_taken}")
print(f"Expected:   2023-12-25")
print(f"Match:      {date_taken == '2023-12-25'}")

print(f"\nTime Taken: {time_taken}")
print(f"Expected:   14:30:45")
print(f"Match:      {time_taken == '14:30:45'}")

print(f"\nGPS Info:   {gps_info}")
print(f"Expected:   40.714167°N, 74.005833°W")
print(f"Match:      {gps_info == '40.714167°N, 74.005833°W'}")

# Clean up
Path(test_file).unlink()
print(f"\nCleaned up test file: {test_file}")

# Summary
print("\n" + "="*60)
if (date_taken == '2023-12-25' and time_taken == '14:30:45' and 
    gps_info == '40.714167°N, 74.005833°W'):
    print("✓ All tests passed!")
else:
    print("✗ Some tests failed")
print("="*60)
