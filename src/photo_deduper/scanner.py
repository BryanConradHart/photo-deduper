import os
import time
import io
from pathlib import Path, PurePath
from typing import List, Optional, Dict, Tuple, Callable, Any, Set
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
from PIL import Image
import piexif
from .models import Photo, DuplicateSet, PhotoStub
from .exif_utils import read_exif, compare_exif
from .pipeline import ScanPass, PipelineContext, ScanPipeline
from .utils import fast_dhash, fast_dhash_vertical, combined_hash_distance
import logging

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    HAS_PSUTIL = False

logger = logging.getLogger(__name__)

PHOTO_EXTENSIONS = {".jpg", ".jpeg"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv"}
ALL_SUPPORTED = PHOTO_EXTENSIONS | VIDEO_EXTENSIONS

# Keep a persistent Process handle so cpu_percent(interval=None) accumulates
# between calls (first call on a new Process() always returns 0.0).
_PROCESS: Optional['psutil.Process'] = None

def _init_resource_monitor() -> None:
    global _PROCESS
    if HAS_PSUTIL:
        _PROCESS = psutil.Process()
        _PROCESS.cpu_percent(interval=None)  # Prime the first measurement

def _format_resource_usage() -> str:
    global _PROCESS
    if not HAS_PSUTIL or _PROCESS is None:
        return ""
    try:
        cpu_percent = _PROCESS.cpu_percent(interval=None)
        mem_info = _PROCESS.memory_info()
        mem_mb = mem_info.rss / 1024 / 1024
        num_threads = _PROCESS.num_threads()
        return f" | CPU: {cpu_percent:.0f}% | RAM: {mem_mb:.0f}MB | Threads: {num_threads}"
    except Exception:
        return ""

_init_resource_monitor()


def choose_original(photos: List[Photo], glob_patterns: List[str], base_dir: Path) -> Photo:
    """Choose the original photo from candidates.
    
    Priority:
    1. Matches any glob pattern (against path relative to base_dir)
    2. Shortest filename
    3. Longest filepath
    
    Args:
        photos: List of candidate photos
        glob_patterns: List of glob patterns to match (e.g., '**/originals/*.jpg')
        base_dir: Base directory for relative path computation
        
    Returns:
        The selected original photo
    """
    if not photos:
        raise ValueError("Cannot choose original from empty list")
    
    def sort_key(p: Photo) -> Tuple[int, int, int]:
        # Check if photo matches any glob pattern
        matches_glob = 0  # 0 = match (comes first), 1 = no match
        if glob_patterns:
            try:
                rel_path = p.path.relative_to(base_dir)
                # Convert to PurePath for cross-platform matching
                pure_rel = PurePath(rel_path)
                for pattern in glob_patterns:
                    if pure_rel.match(pattern):
                        matches_glob = 0
                        break
                else:
                    matches_glob = 1
            except (ValueError, Exception):
                # If path is not relative to base_dir or any error, no match
                matches_glob = 1
        else:
            matches_glob = 1  # No patterns = no priority
        
        return (matches_glob, len(p.filename), -len(str(p.path)))
    
    return min(photos, key=sort_key)


def compute_missing_and_conflicting_exif(
    original: Photo, 
    duplicates: List[Photo],
    false_positive_paths: Optional[Set[Path]] = None
) -> Tuple[Dict[str, any], Dict[str, any]]:
    """Compute missing and conflicting EXIF fields between original and duplicates.
    
    Args:
        original: The original photo
        duplicates: List of duplicate photos
        false_positive_paths: Optional set of paths to exclude from EXIF computation
        
    Returns:
        Tuple of (missing_fields, conflicting_fields) where:
        - missing_fields: {field: value} for fields in duplicates but not in original (ignoring nulls)
        - conflicting_fields: {field: (orig_value, dup_value)} for fields with different values
    """
    original_exif = original.exif
    missing_fields: Dict[str, any] = {}
    conflicting_fields: Dict[str, any] = {}
    false_positives = false_positive_paths or set()
    
    for duplicate in duplicates:
        # Skip false positives
        if duplicate.path in false_positives:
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
    
    return missing_fields, conflicting_fields


def compute_visual_distances(
    original: Photo,
    duplicates: List[Photo],
    hashes: Dict[Path, Any]
) -> Tuple[Dict[Path, float], float]:
    """Compute visual distances between original and duplicates using perceptual hashes.
    
    Args:
        original: The original photo
        duplicates: List of duplicate photos
        hashes: Dict mapping photo paths to (dhash_h, dhash_v) tuples
        
    Returns:
        Tuple of (visual_distances, max_distance) where:
        - visual_distances: {duplicate_path: distance}
        - max_distance: Maximum distance found
    """
    visual_distances: Dict[Path, float] = {}
    max_dist = 0.0
    
    if original.path in hashes:
        orig_hash = hashes[original.path]
        for duplicate in duplicates:
            if duplicate.path in hashes:
                dup_hash = hashes[duplicate.path]
                dist = combined_hash_distance(orig_hash[0], orig_hash[1], dup_hash[0], dup_hash[1])
                max_dist = max(max_dist, dist)
                visual_distances[duplicate.path] = float(dist)
    
    return visual_distances, max_dist


def reselect_originals(
    sets: List[DuplicateSet],
    glob_patterns: List[str],
    base_dir: Path,
    hashes: Dict[Path, Any]
) -> None:
    """Reselect originals in all duplicate sets based on new glob patterns.
    
    This function mutates the DuplicateSet objects in place, swapping the original
    and duplicates lists as needed, and recomputing EXIF diffs and visual distances.
    
    Args:
        sets: List of DuplicateSet objects to update
        glob_patterns: New glob patterns for original selection
        base_dir: Base directory for relative path computation
        hashes: Dict mapping photo paths to (dhash_h, dhash_v) tuples for visual distance
            
    Note:
        Preserves status, locked_fields, and per-file false-positive markers on each set.
    """
    logger.info(f"Reselecting originals with {len(glob_patterns)} glob pattern(s)")
    
    for dup_set in sets:
        # Pool all photos (original + duplicates)
        all_photos = [dup_set.original] + dup_set.duplicates
        
        # Choose new original
        new_original = choose_original(all_photos, glob_patterns, base_dir)
        
        # Build new duplicates list (excluding the new original)
        new_duplicates = [p for p in all_photos if p.path != new_original.path]
        new_duplicate_paths = {p.path for p in new_duplicates}
        
        # Update the set
        dup_set.original = new_original
        dup_set.duplicates = new_duplicates
        dup_set.false_positive_paths.intersection_update(new_duplicate_paths)
        
        # Recompute EXIF diffs
        missing_fields, conflicting_fields = compute_missing_and_conflicting_exif(
            new_original, new_duplicates, dup_set.false_positive_paths
        )
        dup_set.missing_exif = missing_fields
        dup_set.conflicting_exif = conflicting_fields
        
        # Recompute visual distances
        if hashes:
            visual_distances, max_dist = compute_visual_distances(new_original, new_duplicates, hashes)
            dup_set.visual_distances = visual_distances
            dup_set.max_visual_distance = max_dist
        
        # Note: status and locked_fields are preserved (not modified)
    
    logger.info(f"Reselection complete for {len(sets)} duplicate sets")


class DiscoveryPass(ScanPass):
    """First pass: discover all image files and collect filesize metadata.
    
    Uses os.scandir() which returns cached stat() results on Windows.
    """
    
    name = "Discovering files"
    weight = 1
    
    def run(self, context: PipelineContext) -> None:
        # Use os.scandir() recursively to minimize filesystem calls
        # Each directory is scanned once, and stat info is cached in DirEntry objects
        stubs = []
        dir_count = 0
        file_count = 0
        discovery_start = time.perf_counter()
        last_log = discovery_start
        log_interval = 2.0
        log_every = 2000

        logger.info(f"[PERF] Discovering files in {context.root} using os.scandir() recursively...")
        
        def scan_directory(dir_path: Path):
            """Recursively scan a directory using scandir for optimal performance."""
            nonlocal dir_count, file_count, last_log
            
            # Check for cancellation
            if context.cancel_event.is_set():
                logger.info("[PERF] Discovery cancelled by user")
                return
            
            try:
                with os.scandir(dir_path) as entries:
                    dir_count += 1
                    subdirs = []
                    
                    for entry in entries:
                        try:
                            # Check if it's a directory (using cached is_dir check)
                            if entry.is_dir(follow_symlinks=False):
                                subdirs.append(Path(entry.path))
                                continue
                            
                            # Check if it's a file (using cached is_file check)
                            if not entry.is_file(follow_symlinks=False):
                                continue
                            
                            # Check extension
                            p = Path(entry.path)
                            suffix = p.suffix.lower()
                            if suffix not in ALL_SUPPORTED:
                                continue
                            
                            # Get file size from cached stat - no additional IO!
                            stat_info = entry.stat(follow_symlinks=False)
                            is_video = suffix in VIDEO_EXTENSIONS
                            stub = PhotoStub(
                                path=p,
                                filename=p.name,
                                stem_lower=p.stem.lower(),
                                filesize=stat_info.st_size,
                                is_video=is_video
                            )
                            stubs.append(stub)
                            file_count += 1
                            
                            # Report progress
                            if context.report_progress:
                                context.report_progress(file_count, max(file_count, 1))
                            
                            now = time.perf_counter()
                            if file_count % log_every == 0 or (now - last_log) >= log_interval:
                                elapsed = now - discovery_start
                                rate = file_count / elapsed if elapsed > 0 else 0
                                logger.info(
                                    f"[PERF] Discovery progress: {file_count} files across {dir_count} dirs "
                                    f"({rate:.1f} files/sec) in {elapsed:.1f}s{_format_resource_usage()}"
                                )
                                last_log = now
                        
                        except (OSError, PermissionError) as e:
                            logger.debug(f"Failed to process {entry.path}: {e}")
                            continue
                    
                    # Recurse into subdirectories
                    for subdir in subdirs:
                        scan_directory(subdir)
            
            except (OSError, PermissionError) as e:
                logger.warning(f"Failed to scan directory {dir_path}: {e}")
        
        # Start recursive scan
        scan_directory(context.root)
        
        context.stubs = stubs
        total_elapsed = time.perf_counter() - discovery_start
        logger.info(
            f"[PERF] Discovery complete: {len(stubs)} files across {dir_count} dirs "
            f"in {total_elapsed:.2f}s ({len(stubs)/total_elapsed:.1f} files/sec){_format_resource_usage()}"
        )


class UnionFind:
    """Simple Union-Find (disjoint set union) with path compression and union by rank."""
    
    def __init__(self, size: int):
        self.parent = list(range(size))
        self.rank = [0] * size
    
    def find(self, x: int) -> int:
        """Find the root of the set containing x, with path compression."""
        if self.parent[x] != x:
            self.parent[x] = self.find(self.parent[x])
        return self.parent[x]
    
    def union(self, x: int, y: int) -> bool:
        """Union the sets containing x and y. Returns True if they were different sets."""
        root_x = self.find(x)
        root_y = self.find(y)
        
        if root_x == root_y:
            return False  # Already in same set
        
        # Union by rank
        if self.rank[root_x] < self.rank[root_y]:
            self.parent[root_x] = root_y
        elif self.rank[root_x] > self.rank[root_y]:
            self.parent[root_y] = root_x
        else:
            self.parent[root_y] = root_x
            self.rank[root_x] += 1
        
        return True


class GroupingPass(ScanPass):
    """Second pass: group photos into candidate duplicate sets.
    
    Uses indexed matching by filename stem to avoid O(n^2) scanning.
    Applies filesize filtering within each group.
    """
    
    name = "Matching filenames"
    weight = 2
    
    def run(self, context: PipelineContext) -> None:
        if not context.stubs:
            logger.info(f"[PERF] GroupingPass: no stubs to group")
            context.groups = []
            return
        
        total_stubs = len(context.stubs)
        logger.info(f"[PERF] GroupingPass: grouping {total_stubs} stubs")
        
        # Partition stubs into photos and videos
        photo_stubs = [s for s in context.stubs if not s.is_video]
        video_stubs = [s for s in context.stubs if s.is_video]
        
        logger.info(
            f"[PERF] GroupingPass: {len(photo_stubs)} photos, {len(video_stubs)} videos"
        )
        
        # Run grouping independently on photos and videos
        photo_groups = self._group_stubs(photo_stubs, context.max_size_diff)
        video_groups = self._group_stubs(video_stubs, context.max_size_diff)
        
        # Merge groups (photos and videos never mixed)
        context.groups = photo_groups + video_groups
        logger.info(f"[PERF] GroupingPass: found {len(context.groups)} candidate groups")
    
    def _group_stubs(self, stubs: List[PhotoStub], max_size_diff: int) -> List[List[PhotoStub]]:
        """Group a list of stubs (all photo or all video) by filename and filesize."""
        if not stubs:
            return []
        
        # Build a mapping of stem_lower -> list of stub indices
        stem_to_indices: Dict[str, List[int]] = {}
        for i, stub in enumerate(stubs):
            if stub.stem_lower not in stem_to_indices:
                stem_to_indices[stub.stem_lower] = []
            stem_to_indices[stub.stem_lower].append(i)
        
        logger.info(
            f"[PERF] GroupingPass._group_stubs: unique stems={len(stem_to_indices)} "
            f"from {len(stubs)} stubs{_format_resource_usage()}"
        )
        
        # Initialize Union-Find
        uf = UnionFind(len(stubs))
        
        # Exact match grouping: same stem_lower -> same group
        for indices in stem_to_indices.values():
            for i in range(1, len(indices)):
                uf.union(indices[0], indices[i])
        
        # Substring matching: for each pair of unique stems where one is substring of the other
        unique_stems = sorted(stem_to_indices.keys(), key=len)
        short_stems = [s for s in unique_stems if len(s) >= 10]

        match_start = time.perf_counter()
        last_match_log = match_start
        match_log_interval = 2.0
        match_log_every = 500
        
        for i, short_stem in enumerate(short_stems):
            # For this short stem, check all longer stems
            for long_stem in unique_stems[i:]:
                if len(long_stem) > len(short_stem) and short_stem in long_stem:
                    # Union all indices from short_stem with all indices from long_stem
                    short_indices = stem_to_indices[short_stem]
                    long_indices = stem_to_indices[long_stem]
                    for si in short_indices:
                        for li in long_indices:
                            uf.union(si, li)
            
            now = time.perf_counter()
            if (i + 1) % match_log_every == 0 or (now - last_match_log) >= match_log_interval:
                elapsed = now - match_start
                pct = ((i + 1) / len(short_stems)) * 100 if short_stems else 100
                logger.info(
                    f"[PERF] GroupingPass progress: {i + 1}/{len(short_stems)} stems "
                    f"({pct:.1f}%) in {elapsed:.1f}s{_format_resource_usage()}"
                )
                last_match_log = now
        
        # Collect groups by Union-Find root
        root_to_stubs: Dict[int, List[PhotoStub]] = {}
        for i, stub in enumerate(stubs):
            root = uf.find(i)
            if root not in root_to_stubs:
                root_to_stubs[root] = []
            root_to_stubs[root].append(stub)
        
        # Apply filesize filtering within each group
        # Two stubs can be in the same duplicate set only if their filesizes are within max_size_diff
        filtered_groups: List[List[PhotoStub]] = []
        
        for group in root_to_stubs.values():
            if len(group) < 2:
                # Singleton groups are not duplicates
                continue
            
            # Build a filesize graph: connect stubs whose filesizes are within max_size_diff
            # Then find connected components
            subgroups = self._find_filesize_components(group, max_size_diff)
            filtered_groups.extend(subgroups)
        
        return filtered_groups
    
    def _find_filesize_components(self, stubs: List[PhotoStub], max_size_diff: int) -> List[List[PhotoStub]]:
        """Find connected components of stubs based on filesize similarity.
        
        Two stubs are connected if |size1 - size2| <= max_size_diff.
        """
        if len(stubs) < 2:
            return []
        
        # Build adjacency list for filesize graph
        n = len(stubs)
        adj = [[] for _ in range(n)]
        
        for i in range(n):
            for j in range(i + 1, n):
                if abs(stubs[i].filesize - stubs[j].filesize) <= max_size_diff:
                    adj[i].append(j)
                    adj[j].append(i)
        
        # Find connected components via BFS
        visited = [False] * n
        components = []
        
        for start in range(n):
            if visited[start]:
                continue
            
            component = []
            queue = [start]
            visited[start] = True
            
            while queue:
                u = queue.pop(0)
                component.append(stubs[u])
                
                for v in adj[u]:
                    if not visited[v]:
                        visited[v] = True
                        queue.append(v)
            
            if len(component) >= 2:
                components.append(component)
        
        return components


class VisualFilterPass(ScanPass):
    """Third pass: filter visually dissimilar images and precompute thumbnails.

    Uses perceptual hashing to split groups into visually similar components.
    Implements adaptive worker tuning and bounded queue submission for NAS optimization.
    """

    name = "Comparing images"
    weight = 8

    def __init__(self, hash_distance_threshold: int = 6):
        self.hash_distance_threshold = hash_distance_threshold

    @staticmethod
    def _is_network_path(path: Path) -> bool:
        """Detect if path is on a network share (UNC, SMB, NFS, etc.).
        
        Args:
            path: Path to check
            
        Returns:
            True if path appears to be on a network share
        """
        path_str = str(path)
        # Windows UNC paths: \\server\share
        if path_str.startswith('\\\\'):
            return True
        # Alternate Windows UNC format: //server/share
        if path_str.startswith('//'):
            return True
        # Linux/Mac NFS or SMB mounts (heuristic: /mnt or /media)
        if path_str.startswith('/mnt/') or path_str.startswith('/media/'):
            return True
        return False

    def run(self, context: PipelineContext) -> None:
        if not context.groups:
            logger.info("[PERF] VisualFilterPass: no groups to process")
            context.hashes = {}
            context.thumbnails = {}
            return

        unique_paths = set()
        for group in context.groups:
            for stub in group:
                unique_paths.add(stub.path)

        unique_paths_list = list(unique_paths)
        total_files = len(unique_paths_list)

        # Detect if scanning from network path for logging
        is_network = self._is_network_path(context.root)
        path_type = "network" if is_network else "local"
        
        # Use 32 threads for NAS I/O latency
        baseline_workers = 32

        logger.info(
            "[PERF] VisualFilterPass: hashing %d files across %d groups "
            "(path_type=%s, baseline_workers=%d)",
            total_files,
            len(context.groups),
            path_type,
            baseline_workers,
        )

        hashes: Dict[Path, Tuple[int, int]] = {}
        thumbnails: Dict[Path, bytes] = {}
        exif_bytes_cache: Dict[Path, Optional[bytes]] = {}
        resolutions: Dict[Path, Tuple[int, int]] = {}
        hashes_lock = threading.Lock()

        # Instrumentation
        exif_thumb_hits = 0
        exif_thumb_misses = 0
        instr_lock = threading.Lock()

        files_completed = 0
        progress_lock = threading.Lock()
        hash_start = time.perf_counter()
        last_log_time = hash_start
        last_log_completed = 0
        log_interval = 2.0
        log_every = 200

        # ===== PHASE 1: Hash from minimal read, with fallback strategy =====
        def load_hash_from_file(path: Path) -> None:
            nonlocal files_completed, last_log_time, last_log_completed, exif_thumb_hits, exif_thumb_misses
            try:
                is_video = path.suffix.lower() in VIDEO_EXTENSIONS
                
                if is_video:
                    # Handle video: extract thumbnail and metadata in one open
                    from .utils import get_video_thumbnail_and_metadata
                    
                    result = get_video_thumbnail_and_metadata(path)
                    if result["thumbnail"]:
                        thumb_bytes = result["thumbnail"]
                        
                        # Compute perceptual hash from video thumbnail
                        try:
                            with Image.open(io.BytesIO(thumb_bytes)) as thumb_img:
                                hash_h = fast_dhash(thumb_img)
                                hash_v = fast_dhash_vertical(thumb_img)
                                
                                with hashes_lock:
                                    hashes[path] = (hash_h, hash_v)
                                    thumbnails[path] = thumb_bytes
                        except Exception as e:
                            logger.warning("Failed to compute hash from video thumbnail %s: %s", path, e)
                            with hashes_lock:
                                thumbnails[path] = thumb_bytes
                    
                    with hashes_lock:
                        context.video_durations[path] = result.get("duration_seconds", 0.0)
                else:
                    # Handle photo: try to read with minimal I/O
                    # For JPEG over SMB, opening the file still requires multiple round-trips.
                    # We read everything at once to minimize network calls.
                    # The EXIF thumbnail approach (reading just headers) adds complexity without
                    # enough benefit to justify it - stick with single full-read strategy.
                    
                    try:
                        # Read the full file once
                        with open(path, 'rb') as f:
                            file_data = f.read()
                        
                        # Extract hash
                        with Image.open(io.BytesIO(file_data)) as img:
                            hash_h = fast_dhash(img)
                            hash_v = fast_dhash_vertical(img)
                            resolution = img.size
                            img.thumbnail((300, 300))
                            buf = io.BytesIO()
                            img.save(buf, format="JPEG")
                            thumb_bytes = buf.getvalue()
                        
                        # Store thumbnail, resolution, and hash
                        with hashes_lock:
                            hashes[path] = (hash_h, hash_v)
                            thumbnails[path] = thumb_bytes
                            resolutions[path] = resolution
                        
                        # Extract and cache EXIF bytes
                        try:
                            exif_dict = piexif.load(io.BytesIO(file_data))
                            with hashes_lock:
                                exif_bytes_cache[path] = file_data  # Store as raw bytes for later parsing
                        except Exception:
                            with hashes_lock:
                                exif_bytes_cache[path] = None
                        
                        with instr_lock:
                            exif_thumb_hits += 1

                    except Exception as e:
                        logger.exception("Failed to read %s: %s", path, e)
                        with instr_lock:
                            exif_thumb_misses += 1

                with progress_lock:
                    files_completed += 1
                    if context.report_progress:
                        context.report_progress(files_completed, total_files)

                    now = time.perf_counter()
                    if (files_completed - last_log_completed) >= log_every or (now - last_log_time) >= log_interval:
                        elapsed = now - hash_start
                        interval_elapsed = now - last_log_time
                        interval_count = files_completed - last_log_completed
                        interval_rate = interval_count / interval_elapsed if interval_elapsed > 0 else 0
                        overall_rate = files_completed / elapsed if elapsed > 0 else 0
                        
                        logger.info(
                            "[PERF] VisualFilterPass: %d/%d done "
                            "(%.1f files/sec, last %.1f files/sec) in %.1fs%s",
                            files_completed,
                            total_files,
                            overall_rate,
                            interval_rate,
                            elapsed,
                            _format_resource_usage(),
                        )
                        last_log_time = now
                        last_log_completed = files_completed

            except Exception as e:
                logger.exception("Failed to process %s: %s", path, e)

        logger.info("[PERF] VisualFilterPass: using %d worker threads", baseline_workers)
        
        with ThreadPoolExecutor(max_workers=baseline_workers) as executor:
            futures = [executor.submit(load_hash_from_file, path) for path in unique_paths_list]
            
            for future in futures:
                if context.cancel_event.is_set():
                    logger.info("[PERF] VisualFilterPass cancelled by user")
                    for f in futures:
                        f.cancel()
                    break
                try:
                    future.result()
                except Exception as e:
                    logger.exception(f"Future failed: {e}")

        phase1_elapsed = time.perf_counter() - hash_start
        logger.info(
            "[PERF] VisualFilterPass complete: %d files in %.1fs",
            total_files,
            phase1_elapsed,
        )

        context.hashes = hashes
        context.thumbnails = thumbnails
        context.exif_bytes_cache = exif_bytes_cache
        context.resolutions = resolutions

        # ===== VISUAL FILTERING =====
        filtered_groups: List[List[PhotoStub]] = []
        groups_skipped = 0

        for group in context.groups:
            if len(group) < 2:
                continue

            if any(stub.path not in hashes for stub in group):
                filtered_groups.append(group)
                groups_skipped += 1
                continue

            components = self._find_visual_components(group, hashes, self.hash_distance_threshold)
            filtered_groups.extend(components)

        logger.info(
            "[PERF] VisualFilterPass: filtered %d -> %d groups (skipped=%d)",
            len(context.groups),
            len(filtered_groups),
            groups_skipped,
        )
        context.groups = filtered_groups

        # ===== PRUNE NON-SURVIVING DATA =====
        # Compute which files survived filtering
        surviving_paths = set()
        for group in context.groups:
            for stub in group:
                surviving_paths.add(stub.path)

        # Remove entries for files that didn't survive filtering
        for path in list(thumbnails.keys()):
            if path not in surviving_paths:
                del thumbnails[path]
        
        for path in list(hashes.keys()):
            if path not in surviving_paths:
                del hashes[path]
        
        for path in list(exif_bytes_cache.keys()):
            if path not in surviving_paths:
                del exif_bytes_cache[path]

        context.hashes = hashes
        context.thumbnails = thumbnails
        context.exif_bytes_cache = exif_bytes_cache
        context.resolutions = resolutions

    def _find_visual_components(
        self,
        stubs: List[PhotoStub],
        hashes: Dict[Path, Tuple[int, int]],
        threshold: int,
    ) -> List[List[PhotoStub]]:
        if len(stubs) < 2:
            return []

        n = len(stubs)
        adj = [[] for _ in range(n)]

        for i in range(n):
            for j in range(i + 1, n):
                hash_a = hashes.get(stubs[i].path)
                hash_b = hashes.get(stubs[j].path)
                if hash_a is None or hash_b is None:
                    continue
                if combined_hash_distance(hash_a[0], hash_a[1], hash_b[0], hash_b[1]) <= threshold:
                    adj[i].append(j)
                    adj[j].append(i)

        visited = [False] * n
        components = []

        for start in range(n):
            if visited[start]:
                continue

            component = []
            queue = [start]
            visited[start] = True

            while queue:
                u = queue.pop(0)
                component.append(stubs[u])

                for v in adj[u]:
                    if not visited[v]:
                        visited[v] = True
                        queue.append(v)

            if len(component) >= 2:
                components.append(component)

        return components


class ExifLoadingPass(ScanPass):
    """Fourth pass: load EXIF and resolution for photos in confirmed duplicate sets.
    
    I/O-free pass: uses cached EXIF bytes and resolutions from VisualFilterPass.
    Each file was opened exactly once during VisualFilterPass.
    """
    
    name = "Loading EXIF"
    weight = 1
    
    def run(self, context: PipelineContext) -> None:
        if not context.groups:
            logger.info("[PERF] ExifLoadingPass: no groups to process")
            context.photos = {}
            return
        
        # Collect unique paths across all groups
        unique_paths = set()
        for group in context.groups:
            for stub in group:
                unique_paths.add(stub.path)
        
        unique_paths_list = list(unique_paths)
        total_files = len(unique_paths_list)
        
        logger.info(
            "[PERF] ExifLoadingPass: parsing EXIF for %d files from %d groups (I/O-free, using cached data)",
            total_files,
            len(context.groups),
        )
        
        # Parallelize EXIF parsing (CPU-only work)
        photos: Dict[Path, Photo] = {}
        photos_lock = threading.Lock()

        filesize_by_path = {stub.path: stub.filesize for stub in context.stubs}
        
        files_completed = 0
        progress_lock = threading.Lock()
        parse_start = time.perf_counter()
        last_log_time = parse_start
        last_log_completed = 0
        log_interval = 2.0
        log_every = 200
        
        def parse_photo_exif(path: Path) -> None:
            """Parse EXIF from cached bytes (no file I/O)."""
            nonlocal files_completed, last_log_time, last_log_completed
            try:
                suffix = path.suffix.lower()
                is_video = suffix in VIDEO_EXTENSIONS
                
                if is_video:
                    # Video metadata was already cached during VisualFilterPass
                    resolution = context.resolutions.get(path)
                    video_exif = context.exif_bytes_cache.get(path) or {}
                    if isinstance(video_exif, bytes):
                        # If for some reason it's bytes, treat as empty dict
                        video_exif = {}
                    
                    photo = Photo(
                        path=path,
                        filename=path.name,
                        filesize=filesize_by_path.get(path, path.stat().st_size),
                        resolution=resolution,
                        exif=video_exif,
                        is_video=True
                    )
                else:
                    # Photo EXIF: get cached bytes and resolution
                    exif_bytes = context.exif_bytes_cache.get(path)
                    resolution = context.resolutions.get(path)
                    
                    # Parse EXIF from cached bytes (CPU-only, no I/O)
                    exif_dict = read_exif(path, exif_bytes=exif_bytes)
                    
                    photo = Photo(
                        path=path,
                        filename=path.name,
                        filesize=filesize_by_path.get(path, path.stat().st_size),
                        resolution=resolution,
                        exif=exif_dict,
                        is_video=False
                    )
                
                with photos_lock:
                    photos[path] = photo
                
                # Report progress
                with progress_lock:
                    files_completed += 1
                    if context.report_progress:
                        context.report_progress(files_completed, total_files)

                    now = time.perf_counter()
                    if (files_completed - last_log_completed) >= log_every or (now - last_log_time) >= log_interval:
                        elapsed = now - parse_start
                        interval_elapsed = now - last_log_time
                        interval_count = files_completed - last_log_completed
                        interval_rate = interval_count / interval_elapsed if interval_elapsed > 0 else 0
                        overall_rate = files_completed / elapsed if elapsed > 0 else 0
                        logger.info(
                            "[PERF] ExifLoadingPass progress: %d/%d files "
                            "(%d files/sec) in %.1fs%s",
                            files_completed,
                            total_files,
                            int(overall_rate),
                            elapsed,
                            _format_resource_usage(),
                        )
                        last_log_time = now
                        last_log_completed = files_completed
            
            except Exception as e:
                logger.exception("[PERF] ExifLoadingPass: failed to parse %s: %s", path, e)
        
        # Use fewer threads for CPU-only parsing work
        num_workers = min(8, os.cpu_count() or 4)
        logger.info("[PERF] ExifLoadingPass: using %d worker threads (CPU-only)", num_workers)
        
        with ThreadPoolExecutor(max_workers=num_workers) as executor:
            futures = [executor.submit(parse_photo_exif, path) for path in unique_paths_list]
            
            for future in futures:
                if context.cancel_event.is_set():
                    logger.info("[PERF] ExifLoadingPass cancelled by user")
                    for f in futures:
                        f.cancel()
                    break
                try:
                    future.result()
                except Exception as e:
                    logger.exception("[PERF] ExifLoadingPass: Future failed: %s", e)
        
        context.photos = photos
        elapsed = time.perf_counter() - parse_start
        logger.info("[PERF] ExifLoadingPass: parsed %d files with EXIF in %.1fs", len(photos), elapsed)


class FinalizationPass(ScanPass):
    """Fourth pass: build DuplicateSet objects and compute missing/conflicting EXIF.
    
    This is the final pass that produces the output data structure.
    """
    
    name = "Finalizing"
    weight = 1
    
    def run(self, context: PipelineContext) -> None:
        if not context.groups:
            logger.info(f"[PERF] FinalizationPass: no groups to finalize")
            context.sets = []
            return
        
        sets: List[DuplicateSet] = []
        finalize_start = time.perf_counter()
        last_finalize_log = finalize_start
        finalize_log_interval = 2.0
        finalize_log_every = 200
        
        for i, group in enumerate(context.groups):
            # Convert PhotoStubs to Photo objects by looking them up in context.photos
            photos = []
            for stub in group:
                # Find the Photo object for this stub
                if stub.path in context.photos:
                    photos.append(context.photos[stub.path])
                else:
                    logger.warning(f"Photo not loaded for {stub.path}, skipping group")
                    break
            
            if len(photos) < 2:
                # Need at least 2 photos for a duplicate set
                continue
            
            # Choose the original using glob patterns if provided
            original = choose_original(photos, context.original_globs, context.root)
            duplicates = [p for p in photos if p.path != original.path]
            
            if not duplicates:
                continue
            
            # Build DuplicateSet
            dup_set = DuplicateSet(original=original, duplicates=duplicates)
            
            # Compute missing and conflicting EXIF
            missing_fields, conflicting_fields = compute_missing_and_conflicting_exif(original, duplicates)
            dup_set.missing_exif = missing_fields
            dup_set.conflicting_exif = conflicting_fields
            
            # Calculate visual distances if hashes are available
            if context.hashes:
                visual_distances, max_dist = compute_visual_distances(original, duplicates, context.hashes)
                dup_set.visual_distances = visual_distances
                dup_set.max_visual_distance = max_dist
            
            sets.append(dup_set)
            
            # Report progress
            if context.report_progress:
                context.report_progress(i + 1, len(context.groups))

            now = time.perf_counter()
            if (i + 1) % finalize_log_every == 0 or (now - last_finalize_log) >= finalize_log_interval:
                elapsed = now - finalize_start
                pct = ((i + 1) / len(context.groups)) * 100 if context.groups else 100
                logger.info(
                    f"[PERF] FinalizationPass progress: {i + 1}/{len(context.groups)} groups "
                    f"({pct:.1f}%) in {elapsed:.1f}s{_format_resource_usage()}"
                )
                last_finalize_log = now
        
        context.sets = sets
        logger.info(f"[PERF] FinalizationPass: built {len(sets)} DuplicateSet objects")


def list_photos(root: Path, on_file_count: Optional[Callable[[int], None]] = None, on_file_loaded: Optional[Callable[[int], None]] = None) -> List[Photo]:
    overall_start = time.perf_counter()
    
    # First pass: count total files
    count_start = time.perf_counter()
    total_files = 0
    all_file_paths = []
    for dirpath, _, filenames in os.walk(root):
        for f in filenames:
            p = Path(dirpath) / f
            if p.suffix.lower() in SUPPORTED:
                total_files += 1
                all_file_paths.append(p)
    count_elapsed = time.perf_counter() - count_start
    logger.info(f"[PERF] File discovery: Found {total_files} images in {count_elapsed:.2f}s")
    
    if on_file_count:
        on_file_count(total_files)
    
    # Second pass: load photos in parallel
    load_start = time.perf_counter()
    photos: List[Photo] = []
    
    # Thread-safe counter for progress updates
    loaded_count = 0
    loaded_lock = threading.Lock()
    batch_start = time.perf_counter()
    batch_size = 1000
    last_progress_log = time.perf_counter()
    progress_log_interval = 5.0  # Log progress every 5 seconds
    
    # Timers for performance breakdown
    total_image_time = 0.0
    total_exif_time = 0.0
    time_lock = threading.Lock()
    
    # List to collect results (maintain insertion order by file)
    results = [None] * total_files
    
    def load_single_file(file_index_pair: Tuple[int, Path]) -> Tuple[int, Optional[Photo], float, float]:
        """Load a single photo file and return (index, photo, image_time, exif_time)."""
        file_index, p = file_index_pair
        try:
            file_start = time.perf_counter()
            
            with Image.open(p) as im:
                res = im.size
            image_elapsed = time.perf_counter() - file_start
            
            exif_start = time.perf_counter()
            exif = read_exif(p)
            exif_elapsed = time.perf_counter() - exif_start
            
            photo = Photo.from_path(p, exif=exif, resolution=res)
            return (file_index, photo, image_elapsed, exif_elapsed)
        except Exception as e:
            logger.exception("Failed to open image %s", p)
            return (file_index, None, 0.0, 0.0)
    
    # Use ThreadPoolExecutor for parallel file loading
    num_workers = min(16, os.cpu_count() or 4)  # Use up to 16 workers
    with ThreadPoolExecutor(max_workers=num_workers) as executor:
        # Submit all files for loading
        futures = [
            executor.submit(load_single_file, (i, file_path))
            for i, file_path in enumerate(all_file_paths)
        ]
        
        # Process results as they complete
        for future in as_completed(futures):
            file_index, photo, image_elapsed, exif_elapsed = future.result()
            
            if photo is not None:
                results[file_index] = photo
            
            # Update progress
            with loaded_lock:
                loaded_count += 1
                with time_lock:
                    total_image_time += image_elapsed
                    total_exif_time += exif_elapsed
                
                # Check if we should log progress (batch_size OR time-based)
                should_log = loaded_count % batch_size == 0
                time_since_last_log = time.perf_counter() - last_progress_log
                if time_since_last_log >= progress_log_interval:
                    should_log = True
                
                if should_log:
                    overall_elapsed = time.perf_counter() - load_start
                    avg_image = total_image_time / loaded_count * 1000
                    avg_exif = total_exif_time / loaded_count * 1000
                    avg_total_work = (total_image_time + total_exif_time) / loaded_count * 1000
                    
                    # For parallel loading, percentages show distribution of work
                    total_work = total_image_time + total_exif_time
                    if total_work > 0:
                        pct_image = (total_image_time / total_work * 100)
                        pct_exif = (total_exif_time / total_work * 100)
                    else:
                        pct_image = pct_exif = 0
                    
                    # Wall-clock rate 
                    wall_clock_per_file = overall_elapsed / loaded_count * 1000  # ms
                    
                    batch_elapsed = time.perf_counter() - batch_start
                    rate = batch_size / batch_elapsed if batch_elapsed > 0 else 0
                    
                    # Resource usage metrics
                    resource_info = ""
                    if HAS_PSUTIL:
                        try:
                            process = psutil.Process()
                            cpu_percent = process.cpu_percent(interval=0.1)
                            mem_info = process.memory_info()
                            mem_mb = mem_info.rss / 1024 / 1024
                            num_threads = process.num_threads()
                            resource_info = f" | CPU: {cpu_percent:.0f}% | RAM: {mem_mb:.0f}MB | Threads: {num_threads}"
                        except Exception:
                            pass
                    
                    logger.info(
                        f"[PERF] Progress: {loaded_count}/{total_files} files | "
                        f"Wall-clock: {rate:.1f} files/sec ({wall_clock_per_file:.1f}ms/file) | "
                        f"Work: {avg_total_work:.1f}ms/file (Image: {avg_image:.1f}ms [{pct_image:.0f}%], EXIF: {avg_exif:.1f}ms [{pct_exif:.0f}%]) | "
                        f"Elapsed: {overall_elapsed:.1f}s{resource_info}"
                    )
                    batch_start = time.perf_counter()
                    last_progress_log = time.perf_counter()
                
                if on_file_loaded:
                    on_file_loaded(loaded_count)
    
    # Collect results in order
    photos = [p for p in results if p is not None]
    
    load_elapsed = time.perf_counter() - load_start
    overall_elapsed = time.perf_counter() - overall_start
    if total_files > 0:
        wall_clock_avg = load_elapsed / loaded_count * 1000
        avg_image = total_image_time / loaded_count * 1000
        avg_exif = total_exif_time / loaded_count * 1000
        avg_total_work = (total_image_time + total_exif_time) / loaded_count * 1000
        
        # Calculate work distribution percentages
        total_work = total_image_time + total_exif_time
        if total_work > 0:
            pct_image = (total_image_time / total_work * 100)
            pct_exif = (total_exif_time / total_work * 100)
        else:
            pct_image = pct_exif = 0
        
        logger.info(
            f"[PERF] File loading complete: {loaded_count} files in {load_elapsed:.2f}s | "
            f"Wall-clock: {wall_clock_avg:.1f}ms/file | "
            f"Work: {avg_total_work:.1f}ms/file (Image: {avg_image:.1f}ms [{pct_image:.0f}%], EXIF: {avg_exif:.1f}ms [{pct_exif:.0f}%]) | "
            f"Workers: {num_workers}"
        )
    logger.info(f"[PERF] Total list_photos time: {overall_elapsed:.2f}s")
    
    return photos


def _choose_original(candidates: List[Photo]) -> Optional[Photo]:
    """
    Choose the original photo from candidates.
    Original has shortest filename. Ties broken by longest filepath.
    """
    if not candidates:
        return None
    return min(candidates, key=lambda p: (len(p.filename), -len(str(p.path))))


def _candidates_for_photo(photo: Photo, all_photos: List[Photo], max_size_diff: int) -> List[Photo]:
    """Find all photos that could be duplicates of the given photo."""
    # Use filename without extension (stem) for matching
    name_lower = photo.path.stem.lower()
    filename_lower = photo.filename.lower()
    
    candidates: List[Photo] = []
    
    for other in all_photos:
        if other.path == photo.path:
            continue
        
        # Check filesize difference
        if abs(other.filesize - photo.filesize) > max_size_diff:
            continue
        
        other_filename_lower = other.filename.lower()
        other_name_lower = other.path.stem.lower()
        
        # Exact filename match (including extension)
        if filename_lower == other_filename_lower:
            candidates.append(other)
        # One stem is a substring of the other (both must be 10+ chars)
        elif len(name_lower) >= 10 and len(other_name_lower) >= 10:
            if name_lower in other_name_lower or other_name_lower in name_lower:
                candidates.append(other)
    
    return candidates


def find_duplicates(root: Path, max_size_diff: int = 100 * 1024, original_globs: Optional[List[str]] = None, on_file_count: Optional[Callable[[int], None]] = None, on_file_loaded: Optional[Callable[[int], None]] = None, on_duplicate_found: Optional[Callable[[int], None]] = None, on_progress: Optional[Callable[[int, str], None]] = None, cancel_event: Optional[threading.Event] = None) -> Tuple[List[DuplicateSet], Dict[str, bytes], Dict[Path, Any]]:
    """
    Scan root directory and find all duplicate sets using a multi-pass pipeline.
    
    Args:
        root: Root directory to scan
        max_size_diff: Maximum filesize difference for duplicates (default 100KB)
        original_globs: List of glob patterns for prioritizing original selection (e.g., ['**/originals/*.jpg'])
        on_file_count: [deprecated] Called when file count is known
        on_file_loaded: [deprecated] Called as each file is loaded  
        on_duplicate_found: [deprecated] Called as each duplicate set is found
        on_progress: Called with (progress_0_to_100, phase_name) for progress updates
        cancel_event: Optional threading.Event to signal cancellation. When set, scanning stops gracefully.
    
    Returns:
        (List of DuplicateSet objects, {photo_path_str: jpeg_thumbnail_bytes}, {path: hash_tuple})
    """
    scan_start = time.perf_counter()
    logger.info(f"[PERF] Starting duplicate detection scan in {root} with max_size_diff={max_size_diff}")
    
    # Create pipeline context
    context = PipelineContext(
        root=root, 
        max_size_diff=max_size_diff,
        original_globs=original_globs or []
    )
    
    # Attach cancellation event if provided
    if cancel_event is not None:
        context.cancel_event = cancel_event
    
    # Create the pipeline with all passes
    pipeline = ScanPipeline([
        DiscoveryPass(),
        GroupingPass(),
        VisualFilterPass(),
        ExifLoadingPass(),
        FinalizationPass()
    ])
    
    # Define a progress callback that handles both old and new style callbacks
    def combined_progress(progress: int, phase: str) -> None:
        if on_progress:
            on_progress(progress, phase)
        
        # Map new-style progress back to old-style callbacks for compatibility
        if progress == 0:
            if on_file_count:
                on_file_count(0)
        elif progress <= 50:
            # File loading phase
            if on_file_loaded:
                # Map 0-50 to file count estimate
                if len(context.stubs) > 0:
                    on_file_loaded(int((progress / 50) * len(context.stubs)))
        elif progress <= 90:
            # Duplicate detection and EXIF loading
            if on_duplicate_found:
                on_duplicate_found(len(context.sets))
    
    # Run the pipeline
    pipeline.run(context, combined_progress)
    
    # Sort duplicate sets by max visual distance (descending), then by original path
    # Higher distance = lower confidence, so those appear first for user review
    context.sets.sort(
        key=lambda s: (
            -s.max_visual_distance if s.max_visual_distance is not None else float('inf'),
            str(s.original.path)
        )
    )
    
    scan_elapsed = time.perf_counter() - scan_start
    logger.info(f"[PERF] Pipeline complete: Found {len(context.sets)} duplicate sets in {scan_elapsed:.2f}s")
    
    thumbnail_map = {str(path): data for path, data in context.thumbnails.items()}
    return context.sets, thumbnail_map, context.hashes

