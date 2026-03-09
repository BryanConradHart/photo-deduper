from PIL import Image
import piexif
from pathlib import Path
from typing import Dict, Tuple, Any, cast, Optional
import logging

logger = logging.getLogger(__name__)

# EXIF tags that are structural/pointer fields and should NEVER be manually written
# Writing these can corrupt the EXIF structure. piexif.dump() recalculates these automatically.
# Examples: ExifOffset, GPSInfoOffset, InteroperabilityOffset, StripOffsets, TileOffsets, SubIFDs
STRUCTURAL_EXIF_TAGS = {
    34665,      # ExifTag (ExifOffset) - pointer to Exif IFD
    34853,      # GPSTag (GPSInfoOffset) - pointer to GPS IFD
    40965,      # InteroperabilityTag - pointer to Interop IFD
    330,        # SubIFDs - pointer to sub-IFDs
    273,        # StripOffsets - pointers to image data strips
    324,        # TileOffsets - pointers to image data tiles
}
# Avoid manually editing timezone offset fields (they're derived/special)
AVOID_MANUAL_EDIT_TAGS = {
    36880,      # OffsetTime
    36881,      # OffsetTimeOriginal
    36882,      # OffsetTimeDigitized
}
# Combined set of tags that should be skipped
MANUAL_EDIT_BLOCKLIST = STRUCTURAL_EXIF_TAGS | AVOID_MANUAL_EDIT_TAGS


def _normalize_undefined_value(value: Any) -> Optional[bytes]:
    """Normalize EXIF UNDEFINED values to bytes for piexif.dump()."""
    if isinstance(value, bytes):
        return value
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, int):
        if 0 <= value <= 255:
            return bytes([value])
        return None
    if isinstance(value, (tuple, list)):
        try:
            return bytes(int(item) for item in value)
        except (TypeError, ValueError):
            return None
    if isinstance(value, str):
        return value.encode("latin1", errors="ignore")
    return None


def _sanitize_exif_for_dump(exif_dict: Dict[str, Any]) -> None:
    """Mutate EXIF dict in-place so values are safe for piexif.dump()."""
    for ifd_name, ifd_value in exif_dict.items():
        if not isinstance(ifd_value, dict):
            continue

        tags_table = piexif.TAGS.get(ifd_name, {})
        ifd_dict = cast(Dict[int, Any], ifd_value)

        for tag_id, raw_value in list(ifd_dict.items()):
            tag_meta = tags_table.get(tag_id)
            if not tag_meta:
                continue

            if tag_meta.get("type") != piexif.TYPES.Undefined:
                continue

            normalized = _normalize_undefined_value(raw_value)
            if normalized is None:
                logger.warning(
                    "Dropping invalid UNDEFINED EXIF tag %s.%s (%s) with type %s",
                    ifd_name,
                    tag_meta.get("name", str(tag_id)),
                    tag_id,
                    type(raw_value).__name__,
                )
                ifd_dict.pop(tag_id, None)
                continue

            if normalized != raw_value:
                logger.info(
                    "Normalized UNDEFINED EXIF tag %s.%s (%s) from %s to bytes",
                    ifd_name,
                    tag_meta.get("name", str(tag_id)),
                    tag_id,
                    type(raw_value).__name__,
                )
                ifd_dict[tag_id] = normalized


def read_exif(path: Path, exif_bytes: Optional[bytes] = None) -> Dict[str, Any]:
    """Return a flat dict of EXIF fields (as "IFD.TagName"), excluding structural tags.
    
    Args:
        path: Path to the image file (used for logging only if exif_bytes is provided)
        exif_bytes: Optional pre-extracted EXIF bytes. If None, will open file and extract.
    """
    try:
        if exif_bytes is None:
            # Open file and extract EXIF bytes
            img = Image.open(path)
            exif_bytes = img.info.get("exif")
        
        if not exif_bytes:
            return {}
        
        exif_raw = piexif.load(exif_bytes)
        exif: Dict[str, Any] = exif_raw  # type: ignore[assignment]
        out: Dict[str, Any] = {}
        for ifd_name, ifd in exif.items():
            if not isinstance(ifd, dict):
                continue
            ifd = cast(Dict[Any, Any], ifd)
            for tag, value in ifd.items():
                # SAFETY: Skip structural tags that should not be manually edited
                if tag in MANUAL_EDIT_BLOCKLIST:
                    continue
                try:
                    tag_name = piexif.TAGS[ifd_name][tag]["name"]
                except Exception:
                    tag_name = str(tag)
                out[f"{ifd_name}.{tag_name}"] = value
        return out
    except Exception as e:
        logger.exception("Failed to read EXIF from %s: %s", path, e)
        return {}


def write_exif_fields(target: Path, fields: Dict[str, Any]) -> bool:
    """Write specified EXIF fields (fields keys are like "IFD.TagName") into target image.
    
    SAFETY: This function uses piexif.insert() to modify ONLY the EXIF metadata
    bytes in the JPEG file. The image pixel data is NEVER decoded or re-encoded.
    Structural tags are automatically filtered out to prevent EXIF corruption.
    Returns True on success.
    """
    try:
        # Filter out structural tags to prevent corruption
        safe_fields: Dict[str, Any] = {}
        for composite, value in fields.items():
            ifd_name, tag_name = composite.split(".", 1)
            tags_table = piexif.TAGS.get(ifd_name, {})
            tag_id = None
            for tid, meta in tags_table.items():
                if meta.get("name") == tag_name:
                    tag_id = tid
                    break
            
            if tag_id is None:
                logger.warning("Unknown EXIF tag: %s", composite)
                continue
            
            # SAFETY: Block structural tags that would corrupt EXIF if manually written
            if tag_id in MANUAL_EDIT_BLOCKLIST:
                logger.warning(f"BLOCKED: Attempted to write structural tag {composite} (tag {tag_id}). This would corrupt EXIF.")
                continue
            
            safe_fields[composite] = value
        
        if not safe_fields:
            logger.info("No safe fields to write (all were structural tags)")
            return True
        
        # Log initial file size
        original_size = target.stat().st_size
        logger.info(f"EXIF write start: {target.name} - Original size: {original_size} bytes ({original_size / 1024 / 1024:.2f} MB)")
        logger.debug(f"Writing {len(safe_fields)} EXIF fields: {list(safe_fields.keys())}")
        
        # Read existing EXIF directly from file bytes (no image decode)
        exif_bytes = piexif.load(str(target))
        existing: Dict[str, Any] = exif_bytes
        _sanitize_exif_for_dump(existing)
        
        for composite, value in safe_fields.items():
            ifd_name, tag_name = composite.split(".", 1)
            # find tag id by name
            tags_table = piexif.TAGS.get(ifd_name, {})
            tag_id = None
            for tid, meta in tags_table.items():
                if meta.get("name") == tag_name:
                    tag_id = tid
                    break
            
            # ensure the IFD dict exists and is a mapping of ints to values
            ifd_dict = existing.get(ifd_name)
            if ifd_dict is None:
                existing[ifd_name] = {}
                ifd_dict = existing[ifd_name]
            ifd_dict = cast(Dict[int, Any], ifd_dict)
            tag_meta = tags_table.get(tag_id, {})
            tag_type = tag_meta.get("type")
            if tag_type == piexif.TYPES.Undefined:
                normalized = _normalize_undefined_value(value)
                if normalized is None:
                    logger.warning(
                        "Skipping write for %s: expected bytes-compatible value for UNDEFINED tag, got %s",
                        composite,
                        type(value).__name__,
                    )
                    continue
                value = normalized

            logger.debug(f"Setting {composite} (tag {tag_id}) = {repr(value)}")
            ifd_dict[tag_id] = value
        
        new_exif = piexif.dump(existing)
        logger.debug(f"EXIF dump size: {len(new_exif)} bytes")
        
        # SAFETY: piexif.insert() modifies ONLY the EXIF segment in the JPEG file.
        # It does NOT decode or re-encode image pixel data.
        piexif.insert(new_exif, str(target))
        
        # Log final file size
        new_size = target.stat().st_size
        size_diff = new_size - original_size
        logger.info(f"EXIF write complete: {target.name} - New size: {new_size} bytes | Change: {size_diff:+d} bytes")
        
        if abs(size_diff) > 100 * 1024:  # Log warning if change is > 100KB
            logger.warning(f"Unexpected file size change: {size_diff:+d} bytes - EXIF-only changes should be small")
        
        return True
    except Exception as e:
        logger.exception("Failed to write EXIF to %s: %s", target, e)
        return False


def compare_exif(truth: Dict[str, Any], dup: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Return (missing_fields, conflicting_fields).
    missing_fields: fields present in dup but missing in truth -> {field: value_in_dup}
    conflicting_fields: fields present in both with different values -> {field: (truth_val, dup_val)}
    """
    missing: Dict[str, Any] = {}
    conflicts: Dict[str, Any] = {}
    for k, dv in dup.items():
        if k not in truth:
            missing[k] = dv
        else:
            tv = truth[k]
            if tv != dv:
                conflicts[k] = (tv, dv)
    return missing, conflicts
