from PIL import Image
from pathlib import Path
from typing import Tuple, Dict, Any
import io
import logging

logger = logging.getLogger(__name__)

# Try to import cv2 at module level for better error reporting
_HAS_CV2 = False
try:
    import cv2
    _HAS_CV2 = True
except Exception as e:
    logger.warning(f"opencv-python import failed: {e}. Video features will be disabled. "
                   f"If you need video support, try: pip install 'numpy<2' --force-reinstall")


def fast_dhash(image: Image.Image, hash_size: int = 8) -> int:
    """Compute horizontal difference hash as an integer."""
    small = image.resize((hash_size + 1, hash_size), Image.LANCZOS).convert("L")
    pixels = list(small.getdata())
    width = hash_size + 1
    bits = 0
    for row in range(hash_size):
        row_offset = row * width
        for col in range(hash_size):
            bits = (bits << 1) | (1 if pixels[row_offset + col] < pixels[row_offset + col + 1] else 0)
    return bits


def fast_dhash_vertical(image: Image.Image, hash_size: int = 8) -> int:
    """Compute vertical difference hash as an integer."""
    small = image.resize((hash_size, hash_size + 1), Image.LANCZOS).convert("L")
    pixels = list(small.getdata())
    width = hash_size
    bits = 0
    for col in range(hash_size):
        for row in range(hash_size):
            idx = row * width + col
            bits = (bits << 1) | (1 if pixels[idx] < pixels[idx + width] else 0)
    return bits


def combined_hash_distance(h_a: int, v_a: int, h_b: int, v_b: int) -> int:
    """Combined Hamming distance for horizontal + vertical hashes."""
    return bin(h_a ^ h_b).count('1') + bin(v_a ^ v_b).count('1')


def make_thumbnail(path: Path, size: Tuple[int, int] = (300, 300)) -> bytes:
    with Image.open(path) as im:
        im.thumbnail(size)
        buf = io.BytesIO()
        im.save(buf, format="JPEG")
        return buf.getvalue()


def distance_to_confidence(distance: float, threshold: float = 6.0) -> Tuple[int, str]:
    """Convert visual hash distance to confidence percentage and label.
    
    Args:
        distance: Hamming distance (0-threshold, where 0 is identical)
        threshold: Maximum distance considered a match (default 6)
    
    Returns:
        (confidence_percent: int, label: str)
        Possible labels: "Exact Match", "Very High", "High", "Medium", "Low"
    """
    if distance < 0:
        distance = 0
    if distance > threshold:
        distance = threshold
    
    # Linear confidence: 100% at distance 0, 0% at threshold
    confidence_pct = max(0, int(100 - (distance / threshold) * 100))
    
    if confidence_pct >= 95:
        label = "Exact Match"
    elif confidence_pct >= 80:
        label = "Very High"
    elif confidence_pct >= 60:
        label = "High"
    elif confidence_pct >= 40:
        label = "Medium"
    else:
        label = "Low"
    
    return confidence_pct, label


def make_video_thumbnail(path: Path, size: Tuple[int, int] = (300, 300), seek_time: float = 1.0) -> bytes:
    """Extract a thumbnail from a video file.
    
    Args:
        path: Path to video file
        size: Target thumbnail size (default 300x300)
        seek_time: Seconds into video to extract frame (default 1.0)
    
    Returns:
        JPEG bytes of the thumbnail, or empty bytes if extraction fails
    """
    if not _HAS_CV2:
        return b""
    
    try:
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            logger.warning(f"Failed to open video: {path}")
            return b""
        
        # Get FPS and seek to desired time
        fps = cap.get(cv2.CAP_PROP_FPS)
        if fps <= 0:
            fps = 30  # Fallback FPS
        
        frame_number = int(seek_time * fps)
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_number)
        
        ret, frame = cap.read()
        cap.release()
        
        if not ret or frame is None:
            logger.warning(f"Failed to read frame from video: {path}")
            return b""
        
        # Convert BGR to RGB
        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        
        # Convert to PIL Image
        img = Image.fromarray(frame_rgb)
        
        # Resize with aspect ratio preserved
        img.thumbnail(size, Image.LANCZOS)
        
        # Save to JPEG bytes
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        return buf.getvalue()
    
    except Exception as e:
        logger.exception(f"Error extracting video thumbnail from {path}: {e}")
        return b""


def get_video_thumbnail_and_metadata(path: Path, size: Tuple[int, int] = (300, 300), seek_time: float = 1.0) -> Dict[str, Any]:
    """Extract thumbnail and metadata from a video file in a single open.
    
    Combines make_video_thumbnail() and get_video_metadata() into one VideoCapture,
    reducing NAS I/O from 2 opens per video to 1 open.
    
    Returns dict with keys:
        - thumbnail: bytes (JPEG, empty if extraction fails)
        - duration_seconds: float
        - fps: float
        - resolution: Tuple[int, int] or None
        - codec: str or None
    """
    if not _HAS_CV2:
        return {
            "thumbnail": b"",
            "duration_seconds": 0.0,
            "fps": 0.0,
            "resolution": None,
            "codec": None,
        }
    
    try:
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            logger.warning(f"Failed to open video: {path}")
            return {
                "thumbnail": b"",
                "duration_seconds": 0.0,
                "fps": 0.0,
                "resolution": None,
                "codec": None,
            }
        
        # Extract all metadata
        fps = cap.get(cv2.CAP_PROP_FPS)
        if fps <= 0:
            fps = 30  # Fallback FPS
        
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        
        # Try to get codec (may not always be available)
        codec_int = int(cap.get(cv2.CAP_PROP_FOURCC))
        codec_bytes = codec_int.to_bytes(4, byteorder='little')
        try:
            codec = codec_bytes.decode('ascii', errors='ignore').strip('\x00')
        except:
            codec = None
        
        # Seek to frame and extract thumbnail
        frame_number = int(seek_time * fps)
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_number)
        
        thumb_bytes = b""
        ret, frame = cap.read()
        
        if ret and frame is not None:
            try:
                # Convert BGR to RGB
                frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                
                # Convert to PIL Image
                img = Image.fromarray(frame_rgb)
                
                # Resize with aspect ratio preserved
                img.thumbnail(size, Image.LANCZOS)
                
                # Save to JPEG bytes
                buf = io.BytesIO()
                img.save(buf, format="JPEG")
                thumb_bytes = buf.getvalue()
            except Exception as e:
                logger.debug(f"Failed to encode thumbnail for {path}: {e}")
        
        cap.release()
        
        # Calculate duration
        duration_seconds = frame_count / fps if fps > 0 else 0.0
        
        return {
            "thumbnail": thumb_bytes,
            "duration_seconds": duration_seconds,
            "fps": fps,
            "resolution": (width, height) if width > 0 and height > 0 else None,
            "codec": codec,
        }
    
    except Exception as e:
        logger.exception(f"Error extracting video thumbnail and metadata from {path}: {e}")
        return {
            "thumbnail": b"",
            "duration_seconds": 0.0,
            "fps": 0.0,
            "resolution": None,
            "codec": None,
        }


def get_video_metadata(path: Path) -> Dict[str, Any]:
    """Extract metadata from a video file.
    
    Returns dict with keys:
        - duration_seconds: float
        - fps: float
        - resolution: Tuple[int, int] or None
        - codec: str or None
    """
    if not _HAS_CV2:
        return {
            "duration_seconds": 0.0,
            "fps": 0.0,
            "resolution": None,
            "codec": None,
        }
    
    try:
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            logger.warning(f"Failed to open video for metadata: {path}")
            return {
                "duration_seconds": 0.0,
                "fps": 0.0,
                "resolution": None,
                "codec": None,
            }
        
        fps = cap.get(cv2.CAP_PROP_FPS)
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        
        # Try to get codec (may not always be available)
        codec_int = int(cap.get(cv2.CAP_PROP_FOURCC))
        codec_bytes = codec_int.to_bytes(4, byteorder='little')
        try:
            codec = codec_bytes.decode('ascii', errors='ignore').strip('\x00')
        except:
            codec = None
        
        cap.release()
        
        # Calculate duration
        duration_seconds = frame_count / fps if fps > 0 else 0.0
        
        return {
            "duration_seconds": duration_seconds,
            "fps": fps,
            "resolution": (width, height) if width > 0 and height > 0 else None,
            "codec": codec,
        }
    
    except Exception as e:
        logger.exception(f"Error extracting video metadata from {path}: {e}")
        return {
            "duration_seconds": 0.0,
            "fps": 0.0,
            "resolution": None,
            "codec": None,
        }

