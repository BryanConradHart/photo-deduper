import logging
from typing import List, Optional, Iterable, Dict, Any
from .exif_utils import write_exif_fields, read_exif, compare_exif
from .models import DuplicateSet, SetStatus, Photo

logger = logging.getLogger(__name__)


def delete_duplicate(duplicate_set: DuplicateSet, duplicate_index: int) -> bool:
    """Delete a single duplicate from a set.
    
    SAFETY: This function ONLY deletes files from the duplicates list.
    It will NEVER delete the original photo.
    """
    if duplicate_index < 0 or duplicate_index >= len(duplicate_set.duplicates):
        logger.error("Invalid duplicate index %d for set with %d duplicates", duplicate_index, len(duplicate_set.duplicates))
        return False
    
    duplicate = duplicate_set.duplicates[duplicate_index]
    
    # SAFETY: Never delete the original photo
    if duplicate.path == duplicate_set.original.path:
        logger.error("SAFETY VIOLATION: Attempted to delete original photo %s - BLOCKED", duplicate.path)
        return False
    
    try:
        duplicate.path.unlink()
        logger.info("Deleted duplicate %s", duplicate.path)
        duplicate_set.false_positive_paths.discard(duplicate.path)
        duplicate_set.visual_distances.pop(duplicate.path, None)
        
        # Mark the duplicate as deleted (we'll track this by removing it from list)
        duplicate_set.duplicates.pop(duplicate_index)
        
        # If no more duplicates, mark set as deleted
        if not duplicate_set.duplicates:
            duplicate_set.status = SetStatus.DELETED
        
        return True
    except Exception as e:
        logger.exception("Failed to delete %s: %s", duplicate.path, e)
        return False


def delete_all_duplicates(duplicate_set: DuplicateSet) -> int:
    """Delete all duplicates in a set except per-file false positives. Returns count deleted."""
    if duplicate_set.status != SetStatus.NEW:
        logger.info("Skipping set not in NEW status")
        return 0
    
    deleted_count = 0
    # Iterate backwards to avoid index issues
    for i in range(len(duplicate_set.duplicates) - 1, -1, -1):
        duplicate = duplicate_set.duplicates[i]
        if duplicate.path in duplicate_set.false_positive_paths:
            logger.debug("Skipping false-positive duplicate %s", duplicate.path)
            continue
        if delete_duplicate(duplicate_set, i):
            deleted_count += 1
    
    if deleted_count > 0 and not duplicate_set.duplicates:
        duplicate_set.status = SetStatus.DELETED
    
    return deleted_count


def reload_exif_and_recalculate(duplicate_set: DuplicateSet) -> None:
    """Reload EXIF data from disk for all photos in the set and recalculate missing/conflicting fields.
    
    This should be called after EXIF fields have been written to disk to update the in-memory
    state without requiring a full rescan. Preserves the set's status and locked fields.
    """
    try:
        # Reload EXIF for original
        original_exif = read_exif(duplicate_set.original.path)
        duplicate_set.original.exif = original_exif
        logger.debug(f"Reloaded EXIF for original {duplicate_set.original.path.name}: {len(original_exif)} fields")
        
        # Reload EXIF for all duplicates
        for dup in duplicate_set.duplicates:
            dup_exif = read_exif(dup.path)
            dup.exif = dup_exif
            logger.debug(f"Reloaded EXIF for duplicate {dup.path.name}: {len(dup_exif)} fields")
        
        # Recalculate missing and conflicting fields
        missing_fields: Dict[str, Any] = {}
        conflicting_fields: Dict[str, Any] = {}
        
        for duplicate in duplicate_set.duplicates:
            # Skip false positives
            if duplicate.path in duplicate_set.false_positive_paths:
                continue
                
            dup_exif = duplicate.exif
            
            # Missing: in duplicate but not in original (ignore null values)
            for field, value in dup_exif.items():
                if value is not None and field not in original_exif:
                    missing_fields[field] = value
            
            # Conflicting: in both but different values (ignoring None in duplicate)
            for field, orig_value in original_exif.items():
                if field in dup_exif:
                    dup_value = dup_exif[field]
                    if dup_value is not None and dup_value != orig_value:
                        conflicting_fields[field] = (orig_value, dup_value)
        
        duplicate_set.missing_exif = missing_fields
        duplicate_set.conflicting_exif = conflicting_fields
        logger.info(f"Recalculated EXIF for duplicate set: {len(missing_fields)} missing, {len(conflicting_fields)} conflicting")
    except Exception as e:
        logger.exception(f"Failed to reload EXIF for duplicate set: {e}")


def copy_missing_fields(duplicate_set: DuplicateSet, source_duplicate_index: Optional[int] = None, fields: Optional[Iterable[str]] = None) -> bool:
    """
    Copy missing EXIF fields from a duplicate to the original.
    If source_duplicate_index is None, copy all missing fields found across all duplicates.
    If fields is provided, only copy those fields.
    """
    # Convert fields to set for reliable membership testing
    fields_set = set(fields) if fields is not None else None
    if fields_set is not None:
        logger.debug(f"copy_missing_fields filtering to fields: {fields_set}")
    
    if source_duplicate_index is not None:
        # Copy from a specific duplicate
        if source_duplicate_index < 0 or source_duplicate_index >= len(duplicate_set.duplicates):
            logger.error("Invalid duplicate index %d", source_duplicate_index)
            return False
        
        duplicate = duplicate_set.duplicates[source_duplicate_index]
        to_copy = duplicate_set.missing_exif if fields_set is None else {k: duplicate_set.missing_exif[k] for k in fields_set if k in duplicate_set.missing_exif}
    else:
        # Copy all missing fields from all duplicates
        to_copy = duplicate_set.missing_exif if fields_set is None else {k: duplicate_set.missing_exif[k] for k in fields_set if k in duplicate_set.missing_exif}
    
    logger.debug(f"copy_missing_fields built to_copy with {len(to_copy)} fields to write")
    if not to_copy:
        logger.info("No missing fields to copy after filtering")
        return True
    
    ok = write_exif_fields(duplicate_set.original.path, to_copy)
    if ok:
        logger.info("Copied missing EXIF fields to %s: %s", duplicate_set.original.path, list(to_copy.keys()))
        # Reload EXIF from disk and recalculate missing/conflicting fields to update UI without rescan
        reload_exif_and_recalculate(duplicate_set)
    return ok


def copy_conflicting_fields(duplicate_set: DuplicateSet, source_duplicate_index: Optional[int] = None, fields: Optional[Iterable[str]] = None) -> bool:
    """
    Copy conflicting EXIF fields from a duplicate to the original.
    If source_duplicate_index is None, copy all conflicting fields.
    If fields is provided, only copy those fields.
    """
    if not duplicate_set.conflicting_exif:
        logger.debug("copy_conflicting_fields: no conflicting_exif dict")
        return True
    
    # Convert fields to set for reliable membership testing
    fields_set = set(fields) if fields is not None else None
    logger.info(f"copy_conflicting_fields: conflicting_exif has {len(duplicate_set.conflicting_exif)} total fields")
    if fields_set is not None:
        logger.info(f"copy_conflicting_fields: filtering to {len(fields_set)} specific fields: {sorted(fields_set)}")
    
    to_copy: Dict[str, Any] = {}
    for k in duplicate_set.conflicting_exif.keys():
        if fields_set is None or k in fields_set:
            # Get the duplicate value (second element of tuple)
            _, dup_value = duplicate_set.conflicting_exif[k]
            to_copy[k] = dup_value
            logger.debug(f"  Including conflicting field: {k} = {dup_value}")
        else:
            logger.debug(f"  Skipping conflicting field: {k} (not in provided fields)")
    
    logger.info(f"copy_conflicting_fields: will write {len(to_copy)} fields to {duplicate_set.original.path.name}")
    if not to_copy:
        logger.info("No conflicting fields to copy after filtering")
        return True
    
    ok = write_exif_fields(duplicate_set.original.path, to_copy)
    if ok:
        logger.info("Overwrote conflicting EXIF on %s: %s", duplicate_set.original.path, list(to_copy.keys()))
        # Reload EXIF from disk and recalculate missing/conflicting fields to update UI without rescan
        reload_exif_and_recalculate(duplicate_set)
    return ok


def bulk_copy_missing(sets: List[DuplicateSet]) -> List[DuplicateSet]:
    """Copy missing EXIF fields for all sets that have them (skip locked fields)."""
    success: List[DuplicateSet] = []
    for s in sets:
        if s.status == SetStatus.NEW and s.missing_exif:
            # Filter out locked fields
            fields_to_copy = {k: v for k, v in s.missing_exif.items() if k not in s.locked_fields}
            if fields_to_copy:
                if write_exif_fields(s.original.path, fields_to_copy):
                    logger.info("Copied missing EXIF fields to %s (skipped %d locked): %s", 
                               s.original.path, len(s.missing_exif) - len(fields_to_copy), list(fields_to_copy.keys()))
                    # Reload EXIF from disk and recalculate to update in-memory state
                    reload_exif_and_recalculate(s)
                    success.append(s)
            else:
                # All fields are locked, count as success anyway
                success.append(s)
    return success


def bulk_delete_duplicates(sets: List[DuplicateSet]) -> int:
    """Delete all duplicates from all sets. Returns total count deleted."""
    total_deleted = 0
    for s in sets:
        if s.status == SetStatus.NEW:
            total_deleted += delete_all_duplicates(s)
    return total_deleted


def bulk_copy_conflicting(sets: List[DuplicateSet]) -> List[DuplicateSet]:
    """Copy conflicting EXIF fields for all sets that have them (skip locked fields)."""
    success: List[DuplicateSet] = []
    for s in sets:
        if s.status == SetStatus.NEW and s.conflicting_exif:
            # Filter out locked fields
            to_copy: Dict[str, Any] = {}
            for k in s.conflicting_exif.keys():
                if k not in s.locked_fields:
                    # Get the duplicate value (second element of tuple)
                    _, dup_value = s.conflicting_exif[k]
                    to_copy[k] = dup_value
            
            if to_copy:
                if write_exif_fields(s.original.path, to_copy):
                    logger.info("Overwrote conflicting EXIF on %s (skipped %d locked): %s", 
                               s.original.path, len(s.conflicting_exif) - len(to_copy), list(to_copy.keys()))
                    # Reload EXIF from disk and recalculate to update in-memory state
                    reload_exif_and_recalculate(s)
                    success.append(s)
            else:
                # All fields are locked, count as success anyway
                success.append(s)
    return success
