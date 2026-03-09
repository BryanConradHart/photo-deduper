"""Multi-pass scanning pipeline for duplicate detection.

Allows pluggable passes (DiscoveryPass, GroupingPass, ExifLoadingPass, FinalizationPass)
that can be extended (e.g., future ContentVerificationPass) without modifying pipeline code.
"""

import time
import logging
import threading
from typing import List, Callable, Dict, Protocol, Any, Optional, Tuple
from dataclasses import dataclass, field
from pathlib import Path
from .models import PhotoStub, Photo, DuplicateSet

logger = logging.getLogger(__name__)


@dataclass
class PipelineContext:
    """Mutable state passed between passes. Each pass reads/writes the fields it needs."""
    root: Path
    max_size_diff: int = 100 * 1024
    
    # Original selection configuration
    original_globs: List[str] = field(default_factory=list)
    
    # Cancellation mechanism
    cancel_event: threading.Event = field(default_factory=threading.Event)
    
    # Set by DiscoveryPass
    stubs: List[PhotoStub] = field(default_factory=list)
    
    # Set by GroupingPass
    groups: List[List[PhotoStub]] = field(default_factory=list)

    # Set by VisualFilterPass
    hashes: Dict[Path, Any] = field(default_factory=dict)
    thumbnails: Dict[Path, bytes] = field(default_factory=dict)
    video_durations: Dict[Path, float] = field(default_factory=dict)
    exif_bytes_cache: Dict[Path, Optional[bytes]] = field(default_factory=dict)
    resolutions: Dict[Path, Tuple[int, int]] = field(default_factory=dict)
    
    # Set by ExifLoadingPass
    photos: Dict[Path, Photo] = field(default_factory=dict)
    
    # Set by FinalizationPass
    sets: List[DuplicateSet] = field(default_factory=list)
    
    # Callback provided by the pipeline for the current pass to report progress
    report_progress: Callable[[int, int], None] = field(default=lambda current, total: None)


class ScanPass(Protocol):
    """Protocol for a scanning pass in the pipeline.
    
    Each pass implements a specific step in the duplicate detection pipeline.
    Passes read the state they need from context and write back results.
    """
    
    name: str
    """Human-readable name for progress reporting (e.g., "Discovering files")"""
    
    weight: int
    """Relative weight for progress bar allocation. Higher = more progress bar space."""
    
    def run(self, context: PipelineContext) -> None:
        """Execute this pass, mutating context as needed.
        
        Call context.report_progress(current, total) to report progress.
        """
        ...


class ScanPipeline:
    """Executes a sequence of ScanPass objects with coordinated progress reporting."""
    
    def __init__(self, passes: List[ScanPass]):
        """Initialize with an ordered list of passes.
        
        Example:
            pipeline = ScanPipeline([
                DiscoveryPass(),
                GroupingPass(),
                ExifLoadingPass(),
                FinalizationPass()
            ])
        """
        self.passes = passes
    
    def run(self, context: PipelineContext, on_progress: Callable[[int, str], None]) -> None:
        """Execute all passes sequentially with progress coordination.
        
        Args:
            context: Mutable state shared between passes.
            on_progress: Callback(value: 0-100, phase_name: str) for GUI progress bar updates.
        """
        # Compute progress ranges for each pass based on weights
        total_weight = sum(p.weight for p in self.passes)
        if total_weight == 0:
            logger.warning("Pipeline has no passes with weight > 0")
            return
        
        pass_ranges = []  # List of (start_pct, end_pct) for each pass
        current_pct = 0
        for pass_obj in self.passes:
            pass_pct_range = (pass_obj.weight / total_weight) * 100
            end_pct = current_pct + pass_pct_range
            pass_ranges.append((current_pct, end_pct))
            current_pct = end_pct

        for pass_obj, (start_pct, end_pct) in zip(self.passes, pass_ranges):
            logger.info(
                f"[PERF] Pass range: {pass_obj.name} weight={pass_obj.weight} "
                f"range={int(start_pct)}-{int(end_pct)}%"
            )
        
        # Track the maximum progress value to never go backwards
        max_progress_emitted = [0]
        last_progress_time = [time.time()]  # Throttle progress updates to ~10/sec max
        
        # Execute each pass
        next_global_log = [5]
        for i, pass_obj in enumerate(self.passes):
            start_pct, end_pct = pass_ranges[i]
            
            # Create a progress callback that maps this pass's (0-100) range to absolute (start-end) range
            def make_progress_callback(start: float, end: float) -> Callable[[int, int], None]:
                """Create a callback that maps pass-local progress to absolute progress.
                
                Throttles updates to ~10/second to avoid hammering the GUI thread with
                signal emissions during heavy scanning phases (e.g., filename matching).
                """
                def progress_callback(current: int, total: int) -> None:
                    if total == 0:
                        # Indeterminate progress: bounce within the range at 50%
                        absolute = int((start + end) / 2)
                    else:
                        # Determinate progress within this pass's range
                        pass_progress = (current / total) * 100
                        absolute = int(start + (pass_progress / 100) * (end - start))
                    
                    # Ensure we don't go backwards or exceed this pass's range
                    absolute = max(int(start), min(int(end) - 1, absolute))
                    
                    # Ensure global monotonicity: progress never goes backwards
                    absolute = max(absolute, max_progress_emitted[0])
                    max_progress_emitted[0] = absolute
                    
                    # Throttle GUI signal emissions to ~10 per second (100ms intervals)
                    # This prevents the GUI thread from being hammered with progress signal handlers
                    now = time.time()
                    if now - last_progress_time[0] < 0.1:
                        return  # Skip this update, emit happens too frequently
                    
                    last_progress_time[0] = now

                    while absolute >= next_global_log[0]:
                        logger.info(
                            f"[PERF] Progress {next_global_log[0]}% ({pass_obj.name}) "
                            f"{current}/{total}"
                        )
                        if next_global_log[0] >= 100:
                            next_global_log[0] = 101
                            break
                        next_global_log[0] += 5
                    
                    on_progress(absolute, pass_obj.name)
                
                return progress_callback
            
            context.report_progress = make_progress_callback(start_pct, end_pct)
            
            # Run the pass
            pass_start = time.perf_counter()
            logger.info(f"[PERF] Pass \"{pass_obj.name}\" starting...")
            
            try:
                pass_obj.run(context)
            except Exception as e:
                logger.exception(f"[PERF] Pass \"{pass_obj.name}\" failed with exception: {e}")
                raise
            
            pass_elapsed = time.perf_counter() - pass_start
            logger.info(f"[PERF] Pass \"{pass_obj.name}\" complete in {pass_elapsed:.2f}s")
            
            # Check for cancellation after each pass
            if context.cancel_event.is_set():
                logger.info(f"[PERF] Pipeline cancelled after pass \"{pass_obj.name}\"")
                return
        
        # Final progress: mark as 100%
        on_progress(100, "Complete")
        
        # Log summary
        logger.info(f"[PERF] Pipeline complete - all passes finished")
