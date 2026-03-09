from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, Optional, Tuple, Any, List, Set


class SetStatus(Enum):
    NEW = "new"
    DELETED = "deleted"


@dataclass
class PhotoStub:
    """Lightweight photo metadata for duplicate detection (no file opens needed)."""
    path: Path
    filename: str
    stem_lower: str
    filesize: int
    is_video: bool = False


@dataclass
class Photo:
    path: Path
    filename: str
    filesize: int
    resolution: Optional[Tuple[int, int]] = None
    exif: Dict[str, Any] = field(default_factory=dict)
    is_video: bool = False

    @classmethod
    def from_path(cls, path: Path, exif: Optional[Dict[str, Any]] = None, resolution: Optional[Tuple[int, int]] = None) -> "Photo":
        return cls(path=path, filename=path.name, filesize=path.stat().st_size, resolution=resolution, exif=exif or {})


@dataclass
class DuplicateSet:
    """A set of duplicate photos: one original and one or more duplicates."""
    original: Photo
    duplicates: List[Photo] = field(default_factory=list)
    status: SetStatus = SetStatus.NEW
    false_positive_paths: Set[Path] = field(default_factory=set)
    missing_exif: Dict[str, Any] = field(default_factory=dict)
    conflicting_exif: Dict[str, Any] = field(default_factory=dict)
    locked_fields: Set[str] = field(default_factory=set)
    max_visual_distance: Optional[float] = None
    visual_distances: Dict[Path, float] = field(default_factory=dict)

    @property
    def has_false_positives(self) -> bool:
        return bool(self.false_positive_paths)

    @property
    def all_false_positives(self) -> bool:
        return bool(self.duplicates) and all(d.path in self.false_positive_paths for d in self.duplicates)

    @property
    def deletable_duplicates_count(self) -> int:
        return sum(1 for d in self.duplicates if d.path not in self.false_positive_paths)


# Backward compatibility alias
DuplicatePair = DuplicateSet
