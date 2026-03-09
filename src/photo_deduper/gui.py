import sys
import threading
import time
from pathlib import Path
import logging
from typing import Any, Dict, List, Optional, cast
from PySide6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QFileDialog,
                               QListWidget, QListWidgetItem, QProgressBar, QLineEdit, QMessageBox, QApplication, QCheckBox,
                               QTableWidget, QTableWidgetItem, QScrollArea, QHeaderView, QDialog)
from PySide6.QtGui import QPixmap, QColor, QMouseEvent
from PySide6.QtCore import Qt, QThread, Signal, QObject, QSize, QTimer
from .scanner import find_duplicates, VIDEO_EXTENSIONS
from .utils import make_thumbnail, make_video_thumbnail, distance_to_confidence
from .actions import copy_missing_fields, copy_conflicting_fields, delete_duplicate, delete_all_duplicates, bulk_copy_missing, bulk_delete_duplicates, bulk_copy_conflicting
from .models import SetStatus, DuplicateSet

logger = logging.getLogger(__name__)


class ClickableLabel(QLabel):
    """QLabel that emits a clicked signal when clicked."""
    clicked = Signal(Path)  # Emits the path of the associated file
    
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.photo_path: Optional[Path] = None
        self._click_enabled = False  # Disabled by default, enabled after widget loading completes
        # Don't show clickable cursor until clicks are enabled       
    
    def set_clickable(self, enabled:bool) -> None:
        """Enable or disable click handling and update cursor accordingly."""
        self._click_enabled = enabled
        if enabled:
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.unsetCursor()
    
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.photo_path and self._click_enabled:
            self.clicked.emit(self.photo_path)
        super().mousePressEvent(event)


class ZoomDialog(QDialog):
    """Modal dialog showing a zoomed/full-res view of a photo or video frame with navigation."""
    
    def __init__(self, photo_path: Path, is_video: bool = False, duplicate_set: Optional[DuplicateSet] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.photo_path = photo_path
        self.is_video = is_video
        self.duplicate_set = duplicate_set
        self.current_index = 0
        
        # Build list of all photos if duplicate_set provided
        if duplicate_set:
            self.all_photos = [duplicate_set.original] + duplicate_set.duplicates
            # Find current index
            for i, photo in enumerate(self.all_photos):
                if photo.path == photo_path:
                    self.current_index = i
                    break
        else:
            self.all_photos = [Path(photo_path)]
            self.current_index = 0
        
        self.setWindowTitle(f"Preview: {photo_path.name}")
        self.setModal(True)
        
        # Get screen size to limit preview size
        screen = QApplication.primaryScreen().geometry()
        max_width = int(screen.width() * 0.9)
        max_height = int(screen.height() * 0.9)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        
        # Navigation bar (if multiple images)
        if len(self.all_photos) > 1:
            nav_layout = QHBoxLayout()
            self.prev_btn = QPushButton("← Previous")
            self.prev_btn.clicked.connect(self.show_previous)
            self.next_btn = QPushButton("Next →")
            self.next_btn.clicked.connect(self.show_next)
            self.counter_label = QLabel(f"{self.current_index + 1} / {len(self.all_photos)}")
            self.counter_label.setAlignment(Qt.AlignCenter)
            self.counter_label.setMinimumWidth(100)
            
            nav_layout.addWidget(self.prev_btn)
            nav_layout.addStretch()
            nav_layout.addWidget(self.counter_label)
            nav_layout.addStretch()
            nav_layout.addWidget(self.next_btn)
            layout.addLayout(nav_layout)
        
        # Scroll area for large images
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(False)
        scroll_area.setAlignment(Qt.AlignCenter)
        
        # Image label
        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignCenter)
        scroll_area.setWidget(self.image_label)
        layout.addWidget(scroll_area, 1)
        
        # Load and display the image
        self.max_height = max_height
        self.max_width = max_width
        self.load_current_image()
        
        # Close button
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn)
    
    def load_current_image(self):
        """Load and display the current image."""
        try:
            current_photo_path = self.all_photos[self.current_index].path
            
            if self.all_photos[self.current_index].is_video:
                # For videos, show extracted frame
                thumb_bytes = make_video_thumbnail(current_photo_path, size=(800, 800))
                if thumb_bytes:
                    pixmap = QPixmap()
                    pixmap.loadFromData(thumb_bytes)
                else:
                    pixmap = QPixmap()
            else:
                # For photos, load full-resolution
                pixmap = QPixmap(str(current_photo_path))
            
            if not pixmap.isNull():
                # Scale to fit screen if too large
                if pixmap.width() > self.max_width or pixmap.height() > self.max_height:
                    pixmap = pixmap.scaled(self.max_width, self.max_height, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                
                self.image_label.setText("")
                self.image_label.setPixmap(pixmap)
                self.image_label.adjustSize()
                self.resize(min(pixmap.width() + 20, self.max_width), min(pixmap.height() + 100, self.max_height))
                self.setWindowTitle(f"Preview: {current_photo_path.name}")
                
                # Update navigation
                if len(self.all_photos) > 1:
                    self.counter_label.setText(f"{self.current_index + 1} / {len(self.all_photos)}")
                    self.prev_btn.setEnabled(self.current_index > 0)
                    self.next_btn.setEnabled(self.current_index < len(self.all_photos) - 1)
            else:
                if self.all_photos[self.current_index].is_video:
                    self.image_label.setText(
                        "Video preview unavailable.\nInstall opencv-python to enable video thumbnails."
                    )
                else:
                    self.image_label.setText("Failed to load image")
                self.resize(420, 300)
        
        except Exception as e:
            logger.exception(f"Failed to load zoom preview for {self.all_photos[self.current_index].path}: {e}")
            self.image_label.setText(f"Error loading image:\n{e}")
            self.resize(400, 300)
    
    def show_previous(self):
        """Show previous photo in the set."""
        if self.current_index > 0:
            self.current_index -= 1
            self.load_current_image()
    
    def show_next(self):
        """Show next photo in the set."""
        if self.current_index < len(self.all_photos) - 1:
            self.current_index += 1
            self.load_current_image()
    
    def keyPressEvent(self, event):
        """Close on Escape key."""
        if event.key() == Qt.Key_Escape:
            self.accept()
        super().keyPressEvent(event)


class ThumbnailLoader(QObject):
    """Loads thumbnails in a background thread in display order (top to bottom)."""
    thumbnail_ready = Signal(int, str, bytes)  # (set_index, photo_path_str, jpeg_bytes)
    progress_update = Signal(int, int)  # (current_count, total_count)
    all_done = Signal()

    def __init__(self, work_items: List[tuple], precomputed: Optional[Dict[str, bytes]] = None):
        """work_items: list of (set_index, photo_path_str) in display order."""
        super().__init__()
        self._work_items = work_items
        self._precomputed = precomputed or {}
        self._stop_event = threading.Event()

    def cancel(self):
        """Request cancellation. The run loop will exit at the next iteration."""
        self._stop_event.set()

    def run(self):
        """Load thumbnails sequentially so top items finish first."""
        total = len(self._work_items)
        last_log_time = time.time()
        last_log_count = 0
        
        for idx, (set_index, photo_path_str) in enumerate(self._work_items, 1):
            if self._stop_event.is_set():
                logger.info(f"[GUI] Thumbnail loading canceled at {idx}/{total}")
                return  # Exit without emitting all_done
            try:
                if photo_path_str in self._precomputed:
                    tb = self._precomputed[photo_path_str]
                else:
                    path = Path(photo_path_str)
                    if path.suffix.lower() in VIDEO_EXTENSIONS:
                        tb = make_video_thumbnail(path)
                    else:
                        tb = make_thumbnail(path)
                self.thumbnail_ready.emit(set_index, photo_path_str, tb)
            except Exception:
                logger.debug(f"Failed to load thumbnail for {photo_path_str}")
            
            # Log and emit progress every 100 thumbnails or every 2 seconds
            now = time.time()
            if idx - last_log_count >= 100 or now - last_log_time >= 2.0 or idx == total:
                logger.info(f"[GUI] Thumbnail loading progress: {idx}/{total} ({idx*100//total}%)")
                self.progress_update.emit(idx, total)
                last_log_time = now
                last_log_count = idx
        
        self.all_done.emit()


class SetWidget(QWidget):
    """A single duplicate set widget showing original and all duplicates with EXIF comparison table."""
    def __init__(self, duplicate_set: DuplicateSet, main_window: Optional['DeduperMainWindow'] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.duplicate_set = duplicate_set
        self.main = main_window  # DeduperMainWindow instance (separate from Qt parent)
        self.thumbs_loaded = False
        self.setAutoFillBackground(True)

        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(5)

        # False positive banner (shown only when flagged)
        self.fp_banner = QLabel("FALSE POSITIVE")
        self.fp_banner.setObjectName("fpBanner")
        self.fp_banner.setAlignment(Qt.AlignCenter)
        self.fp_banner.setFixedHeight(28)
        self.fp_banner.setStyleSheet(
            "background-color: #ffebee; color: #b71c1c; border: 2px solid #b71c1c; "
            "font-weight: bold; letter-spacing: 1px;"
        )
        self.fp_banner.setVisible(False)
        main_layout.addWidget(self.fp_banner)
        
        # Video badge (shown for video sets)
        self.video_banner = QLabel("🎬 VIDEO")
        self.video_banner.setObjectName("videoBanner")
        self.video_banner.setAlignment(Qt.AlignCenter)
        self.video_banner.setFixedHeight(28)
        self.video_banner.setStyleSheet(
            "background-color: #e1bee7; color: #4a148c; border: 2px solid #7b1fa2; "
            "font-weight: bold; letter-spacing: 1px;"
        )
        # Add to layout BEFORE calling setVisible() to prevent top-level window flash
        main_layout.addWidget(self.video_banner)
        self.video_banner.setVisible(duplicate_set.original.is_video)
        
        # Confidence badge (shown for photo sets with visual distance)
        self.confidence_banner = QLabel()
        self.confidence_banner.setObjectName("confidenceBanner")
        self.confidence_banner.setAlignment(Qt.AlignCenter)
        self.confidence_banner.setFixedHeight(28)
        
        # Add to layout BEFORE calling setVisible() to prevent top-level window flash
        main_layout.addWidget(self.confidence_banner)
        self.confidence_banner.setVisible(False)
        
        if duplicate_set.max_visual_distance is not None:
            confidence_pct, confidence_label = distance_to_confidence(duplicate_set.max_visual_distance)
            self.confidence_banner.setText(f"Confidence: {confidence_pct}% ({confidence_label})")
            
            # Color-code by confidence
            if confidence_pct >= 80:
                bg_color = "#c8e6c9"  # Green
                text_color = "#1b5e20"
            elif confidence_pct >= 40:
                bg_color = "#fff9c4"  # Yellow/amber
                text_color = "#f57f17"
            else:
                bg_color = "#ffccbc"  # Red/orange
                text_color = "#bf360c"
            
            self.confidence_banner.setStyleSheet(
                f"background-color: {bg_color}; color: {text_color}; border: 2px solid {text_color}; "
                "font-weight: bold;"
            )
            self.confidence_banner.setVisible(True)
        else:
            # No visual distance data available (shouldn't happen with current pipeline)
            self.confidence_banner.setText("Confidence: N/A (no visual data)")
            self.confidence_banner.setStyleSheet(
                "background-color: #e0e0e0; color: #424242; border: 2px solid #757575; "
                "font-weight: bold;"
            )
            self.confidence_banner.setVisible(True)

        # Photos row with thumbnails only
        self.photos_container = QWidget()
        self.photos_container.setObjectName("photosRow")
        photos_layout = QHBoxLayout(self.photos_container)
        photos_layout.setContentsMargins(0, 0, 0, 0)
        photos_layout.setSpacing(0)  # No spacing - align with table columns
        
        # Add spacer for label column alignment (120px)
        label_spacer = QWidget()
        label_spacer.setFixedWidth(120)
        photos_layout.addWidget(label_spacer)
        
        # Original photo thumbnail in container (for alignment with duplicates)
        original_container = QWidget()
        original_container_layout = QVBoxLayout(original_container)
        original_container_layout.setContentsMargins(0, 0, 0, 0)
        original_container_layout.setSpacing(4)
        
        self.original_thumb = ClickableLabel()
        self.original_thumb.photo_path = duplicate_set.original.path
        self.original_thumb.setFixedSize(300, 225)  # Larger for better visibility
        
        # Different border style for videos
        if duplicate_set.original.is_video:
            self._original_thumb_style = "border: 3px solid #7b1fa2; background-color: #f3e5f5;"
            self._original_thumb_fp_style = "border: 3px solid #ff6f00; background-color: #ffe0b2;"
        else:
            self._original_thumb_style = "border: 3px solid blue; background-color: #e3f2fd;"
            self._original_thumb_fp_style = "border: 3px solid #ff6f00; background-color: #ffe0b2;"
        
        self.original_thumb.setStyleSheet(self._original_thumb_style)
        self.original_thumb.setAlignment(Qt.AlignCenter)
        self.original_thumb.clicked.connect(self._on_thumbnail_clicked)
        original_container_layout.addWidget(self.original_thumb, alignment=Qt.AlignHCenter)
        
        # Add label for alignment (matches checkbox height in duplicates)
        original_label = QLabel("Original")
        original_label.setAlignment(Qt.AlignCenter)
        original_label.setStyleSheet("font-weight: bold; color: #1976d2;")
        original_container_layout.addWidget(original_label, alignment=Qt.AlignHCenter)
        
        photos_layout.addWidget(original_container)

        # Duplicate photo thumbnails (clickable)
        self.duplicate_thumbs = []
        self.duplicate_fp_checkboxes = []
        if duplicate_set.original.is_video:
            self._duplicate_thumb_style = "border: 2px solid #9c27b0; background-color: #f3e5f5;"
        else:
            self._duplicate_thumb_style = "border: 2px solid gray; background-color: #f5f5f5;"
        self._duplicate_thumb_fp_style = "border: 3px solid #ff9800; background-color: #ffe0b2;"

        for duplicate in duplicate_set.duplicates:
            thumb_container = QWidget()
            thumb_container_layout = QVBoxLayout(thumb_container)
            thumb_container_layout.setContentsMargins(0, 0, 0, 0)
            thumb_container_layout.setSpacing(4)

            thumb = ClickableLabel()
            thumb.photo_path = duplicate.path
            thumb.setFixedSize(300, 225)  # Larger for better visibility
            thumb.setStyleSheet(self._duplicate_thumb_style)
            thumb.setAlignment(Qt.AlignCenter)
            thumb.clicked.connect(self._on_thumbnail_clicked)
            self.duplicate_thumbs.append(thumb)
            thumb_container_layout.addWidget(thumb, alignment=Qt.AlignHCenter)

            fp_checkbox = QCheckBox("FP")
            fp_checkbox.setToolTip("Mark as false positive (will be skipped by delete actions)")
            fp_checkbox.stateChanged.connect(
                lambda state, p=duplicate.path: self._set_duplicate_false_positive(p, state != 0)
            )
            self.duplicate_fp_checkboxes.append(fp_checkbox)
            thumb_container_layout.addWidget(fp_checkbox, alignment=Qt.AlignHCenter)

            photos_layout.addWidget(thumb_container)
        
        photos_layout.addStretch()
        main_layout.addWidget(self.photos_container)

        # Metadata table with aligned columns
        self.exif_table = QTableWidget()
        # Add 1 column for labels + 1 for original + N for duplicates
        self.exif_table.setColumnCount(2 + len(duplicate_set.duplicates))
        headers = ["Field", "Original"] + [f"Duplicate {i+1}" for i in range(len(duplicate_set.duplicates))]
        self.exif_table.setHorizontalHeaderLabels(headers)
        
        # Configure table appearance
        self.exif_table.verticalHeader().setVisible(False)
        self.exif_table.setShowGrid(True)
        self.exif_table.setAlternatingRowColors(True)
        
        # Set column widths - narrower for label column, 300px for photo columns (matching new photo size)
        self.exif_table.setColumnWidth(0, 120)  # Label column
        for col in range(1, 2 + len(duplicate_set.duplicates)):
            self.exif_table.setColumnWidth(col, 300)
        
        # Auto-adjust height based on content
        self.exif_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.exif_table.setMaximumHeight(400)  # Reasonable max
        
        # Connect cell click for field locking
        self.exif_table.cellClicked.connect(self.on_cell_clicked)
        
        # Dictionary to map table rows to field names (for EXIF fields only)
        self.row_to_field: Dict[int, str] = {}
        
        main_layout.addWidget(self.exif_table)

        # Action buttons
        btns_layout = QHBoxLayout()
        
        self.copy_missing_btn = QPushButton("Copy missing")
        self.copy_missing_btn.clicked.connect(self.copy_missing)
        
        self.copy_conflicts_btn = QPushButton("Copy conflicts")
        self.copy_conflicts_btn.clicked.connect(self.copy_conflicts)
        
        self.delete_all_btn = QPushButton("Delete all duplicates")
        self.delete_all_btn.clicked.connect(self.delete_all)

        for btn in (self.copy_missing_btn, self.copy_conflicts_btn, self.delete_all_btn):
            btns_layout.addWidget(btn)
        
        main_layout.addLayout(btns_layout)

        self.refresh()

    def _format_filesize(self, size_bytes: int) -> str:
        """Format file size in human-readable format."""
        for unit in ['B', 'KB', 'MB', 'GB']:
            if size_bytes < 1024.0:
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024.0
        return f"{size_bytes:.1f} TB"
    
    def _get_datetime_taken(self, exif_data: dict) -> str:
        """Extract date and time taken from EXIF data."""
        # Try common date fields with IFD prefix
        for field in ['Exif.DateTimeOriginal', 'Exif.DateTimeDigitized', '0th.DateTime']:
            if field in exif_data and exif_data[field]:
                value = exif_data[field]
                # Handle bytes
                if isinstance(value, bytes):
                    try:
                        datetime_str = value.decode('utf-8')
                    except:
                        continue
                else:
                    datetime_str = str(value)
                # Format: "YYYY:MM:DD HH:MM:SS"
                if ':' in datetime_str and len(datetime_str) >= 19:
                    # Replace colons in date part with dashes
                    date_part = datetime_str[:10].replace(':', '-')
                    time_part = datetime_str[11:19]
                    return f"{date_part} {time_part}"
                elif ':' in datetime_str and len(datetime_str) >= 10:
                    # Only date available
                    return datetime_str[:10].replace(':', '-')
        return "—"
    
    def _get_gps_info(self, exif_data: dict) -> str:
        """Extract GPS coordinates from EXIF data."""
        # GPS data is stored with GPS IFD prefix
        lat = exif_data.get('GPS.GPSLatitude')
        lat_ref = exif_data.get('GPS.GPSLatitudeRef')
        lon = exif_data.get('GPS.GPSLongitude')
        lon_ref = exif_data.get('GPS.GPSLongitudeRef')
        
        if lat and lon:
            # Convert from tuple format to decimal degrees
            def to_degrees(value):
                """Convert GPS coordinate from tuple/list to decimal degrees."""
                if isinstance(value, (tuple, list)) and len(value) >= 3:
                    d = float(value[0][0]) / float(value[0][1]) if isinstance(value[0], tuple) else float(value[0])
                    m = float(value[1][0]) / float(value[1][1]) if isinstance(value[1], tuple) else float(value[1])
                    s = float(value[2][0]) / float(value[2][1]) if isinstance(value[2], tuple) else float(value[2])
                    return d + (m / 60.0) + (s / 3600.0)
                return value
            
            try:
                lat_deg = to_degrees(lat)
                lon_deg = to_degrees(lon)
                
                # Format reference (N/S/E/W)
                lat_ref_str = lat_ref.decode('utf-8') if isinstance(lat_ref, bytes) else str(lat_ref) if lat_ref else ''
                lon_ref_str = lon_ref.decode('utf-8') if isinstance(lon_ref, bytes) else str(lon_ref) if lon_ref else ''
                
                return f"{lat_deg:.6f}°{lat_ref_str}, {lon_deg:.6f}°{lon_ref_str}"
            except Exception as e:
                logger.debug(f"Failed to parse GPS: {e}")
                return "—"
        
        return "—"
    
    def _format_exif_value(self, field: str, value: Any, all_exif: dict) -> str:
        """Format an EXIF value for human-readable display."""
        if value is None or value == "—":
            return "—"
        
        # GPS Latitude - convert tuple to decimal degrees
        if field == "GPS.GPSLatitude":
            lat_ref = all_exif.get('GPS.GPSLatitudeRef', b'N')
            lat_ref_str = lat_ref.decode('utf-8') if isinstance(lat_ref, bytes) else str(lat_ref)
            if isinstance(value, (tuple, list)) and len(value) >= 3:
                try:
                    d = float(value[0][0]) / float(value[0][1]) if isinstance(value[0], tuple) else float(value[0])
                    m = float(value[1][0]) / float(value[1][1]) if isinstance(value[1], tuple) else float(value[1])
                    s = float(value[2][0]) / float(value[2][1]) if isinstance(value[2], tuple) else float(value[2])
                    degrees = d + (m / 60.0) + (s / 3600.0)
                    return f"{degrees:.6f}°{lat_ref_str}"
                except:
                    pass
        
        # GPS Longitude - convert tuple to decimal degrees
        if field == "GPS.GPSLongitude":
            lon_ref = all_exif.get('GPS.GPSLongitudeRef', b'E')
            lon_ref_str = lon_ref.decode('utf-8') if isinstance(lon_ref, bytes) else str(lon_ref)
            if isinstance(value, (tuple, list)) and len(value) >= 3:
                try:
                    d = float(value[0][0]) / float(value[0][1]) if isinstance(value[0], tuple) else float(value[0])
                    m = float(value[1][0]) / float(value[1][1]) if isinstance(value[1], tuple) else float(value[1])
                    s = float(value[2][0]) / float(value[2][1]) if isinstance(value[2], tuple) else float(value[2])
                    degrees = d + (m / 60.0) + (s / 3600.0)
                    return f"{degrees:.6f}°{lon_ref_str}"
                except:
                    pass
        
        # GPS Altitude - convert to meters
        if field == "GPS.GPSAltitude":
            if isinstance(value, tuple) and len(value) >= 2:
                try:
                    altitude = float(value[0]) / float(value[1])
                    return f"{altitude:.2f}m"
                except:
                    pass
        
        # GPS Timestamp - convert tuple to HH:MM:SS
        if field == "GPS.GPSTimeStamp":
            if isinstance(value, (tuple, list)) and len(value) >= 3:
                try:
                    h = int(float(value[0][0]) / float(value[0][1])) if isinstance(value[0], tuple) else int(value[0])
                    m = int(float(value[1][0]) / float(value[1][1])) if isinstance(value[1], tuple) else int(value[1])
                    s = int(float(value[2][0]) / float(value[2][1])) if isinstance(value[2], tuple) else int(value[2])
                    return f"{h:02d}:{m:02d}:{s:02d} UTC"
                except:
                    pass
        
        # GPS DateStamp - format as ISO date
        if field == "GPS.GPSDateStamp":
            if isinstance(value, bytes):
                try:
                    date_str = value.decode('utf-8')
                    # "YYYY:MM:DD" -> "YYYY-MM-DD"
                    if len(date_str) >= 10:
                        return date_str.replace(':', '-')
                except:
                    pass
        
        # Focal length - show in millimeters
        if field == "Exif.FocalLength":
            if isinstance(value, tuple) and len(value) >= 2:
                try:
                    focal = float(value[0]) / float(value[1])
                    return f"{focal:.1f}mm"
                except:
                    pass
        
        # F-Number (aperture) - show as f/X.X
        if field == "Exif.FNumber":
            if isinstance(value, tuple) and len(value) >= 2:
                try:
                    f_num = float(value[0]) / float(value[1])
                    return f"f/{f_num:.1f}"
                except:
                    pass
        
        # Exposure time - show as fraction or seconds
        if field == "Exif.ExposureTime":
            if isinstance(value, tuple) and len(value) >= 2:
                try:
                    numerator = int(value[0][0]) if isinstance(value[0], tuple) else int(value[0])
                    denominator = int(value[0][1]) if isinstance(value[0], tuple) else int(value[1])
                    to_show = denominator / numerator if numerator != 0 else numerator / denominator
                    if denominator >= numerator and to_show > 1:
                        # Show as fraction like "1/500"
                        return f"1/{int(to_show)}"
                    else:
                        # Show as decimal seconds
                        return f"{numerator / denominator:.4f}s"
                except:
                    pass
        
        # White Balance - decode integer flag
        if field == "Exif.WhiteBalance":
            wb_map = {0: "Auto", 1: "Manual", 2: "Daylight", 3: "Cloudy", 4: "Tungsten", 
                     5: "Fluorescent", 6: "Flash", 7: "Fine weather", 8: "Cloudy", 9: "Shade"}
            try:
                val = int(value) if isinstance(value, (int, float)) else int(str(value))
                return wb_map.get(val, f"Unknown({val})")
            except:
                pass
        
        # Exposure Program - decode integer enum
        if field == "Exif.ExposureProgram":
            exp_map = {0: "Undefined", 1: "Manual", 2: "Normal", 3: "Aperture Priority", 
                      4: "Shutter Priority", 5: "Creative", 6: "Action", 7: "Portrait", 8: "Landscape"}
            try:
                val = int(value)
                return exp_map.get(val, f"Unknown({val})")
            except:
                pass
        
        # Metering Mode - decode integer enum
        if field == "Exif.MeteringMode":
            meter_map = {0: "Unknown", 1: "Average", 2: "Center-weighted", 3: "Spot", 
                        4: "Multi-spot", 5: "Multi-segment", 6: "Partial", 255: "Other"}
            try:
                val = int(value)
                return meter_map.get(val, f"Unknown({val})")
            except:
                pass
        
        # Flash - decode integer flags
        if field == "Exif.Flash":
            try:
                val = int(value)
                # Bit 0: Flash fired (0=No, 1=Yes)
                fired = "Yes" if (val & 0x01) else "No"
                # Bits 3-4: Flash mode
                mode = val >> 3
                mode_map = {0: "", 1: " (forced on)", 2: " (forced off)", 3: " (auto)"}
                mode_str = mode_map.get(mode & 0x3, "")
                return f"Flash {fired}{mode_str}"
            except:
                pass
        
        # DateTime fields - format nicely
        if field in ['Exif.DateTimeOriginal', 'Exif.DateTimeDigitized', '0th.DateTime']:
            if isinstance(value, bytes):
                try:
                    datetime_str = value.decode('utf-8')
                    # "YYYY:MM:DD HH:MM:SS" -> "YYYY-MM-DD HH:MM:SS"
                    if len(datetime_str) >= 19:
                        return datetime_str[:10].replace(':', '-') + datetime_str[10:]
                except:
                    pass
        
        # Decode bytes to strings where appropriate
        if isinstance(value, bytes):
            try:
                return value.decode('utf-8')
            except:
                # If decode fails, show as hex or raw
                if len(value) < 50:
                    return str(value)
                else:
                    return f"<{len(value)} bytes>"
        
        # Format tuples/lists more readably
        if isinstance(value, (tuple, list)):
            # If it's a simple list of numbers, show as comma-separated
            try:
                if all(isinstance(x, (int, float)) for x in value):
                    return ", ".join(str(x) for x in value)
            except:
                pass
        
        return str(value)

    def apply_thumbnail(self, photo_path_str: str, jpeg_bytes: bytes) -> None:
        """Apply a thumbnail that was loaded in a background thread."""
        def apply_to_label(label: QLabel, target_size: QSize, is_video: bool) -> None:
            if jpeg_bytes:
                pix = QPixmap()
                pix.loadFromData(jpeg_bytes)
                if not pix.isNull():
                    label.setText("")
                    label.setPixmap(
                        pix.scaled(target_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                    )
                    return

            label.setPixmap(QPixmap())
            if is_video:
                label.setText("Video preview unavailable")
            else:
                label.setText("Preview unavailable")
        
        if str(self.duplicate_set.original.path) == photo_path_str:
            apply_to_label(self.original_thumb, self.original_thumb.size(), self.duplicate_set.original.is_video)
            return
        
        for i, duplicate in enumerate(self.duplicate_set.duplicates):
            if str(duplicate.path) == photo_path_str and i < len(self.duplicate_thumbs):
                apply_to_label(self.duplicate_thumbs[i], self.duplicate_thumbs[i].size(), duplicate.is_video)
                return

    def _populate_exif_table(self) -> None:
        """Populate metadata and EXIF comparison table."""
        self.exif_table.setRowCount(0)
        
        # Row 0: Filename
        row = self.exif_table.rowCount()
        self.exif_table.insertRow(row)
        self._add_metadata_row(row, "Filename", [
            self.duplicate_set.original.filename
        ] + [d.filename for d in self.duplicate_set.duplicates])
        
        # Row 1: File path
        row = self.exif_table.rowCount()
        self.exif_table.insertRow(row)
        self._add_metadata_row(row, "Path", [
            str(self.duplicate_set.original.path.parent)
        ] + [str(d.path.parent) for d in self.duplicate_set.duplicates])
        
        # Row 2: Resolution - only show if different
        orig_res = self.duplicate_set.original.resolution
        resolutions_differ = False
        if orig_res:
            orig_res_text = f"{orig_res[0]} x {orig_res[1]}"
            for d in self.duplicate_set.duplicates:
                if not d.resolution or d.resolution != orig_res:
                    resolutions_differ = True
                    break
        
        if resolutions_differ:
            row = self.exif_table.rowCount()
            self.exif_table.insertRow(row)
            dup_res_texts = []
            for d in self.duplicate_set.duplicates:
                if d.resolution:
                    dup_res_texts.append(f"{d.resolution[0]} x {d.resolution[1]}")
                else:
                    dup_res_texts.append("—")
            self._add_metadata_row(row, "Resolution", [orig_res_text] + dup_res_texts)
        
        # Row 3: File size - only show if different
        orig_size = self.duplicate_set.original.filesize
        sizes_differ = False
        for d in self.duplicate_set.duplicates:
            if d.filesize != orig_size:
                sizes_differ = True
                break
        
        if sizes_differ:
            row = self.exif_table.rowCount()
            self.exif_table.insertRow(row)
            self._add_metadata_row(row, "Size", [
                self._format_filesize(self.duplicate_set.original.filesize)
            ] + [self._format_filesize(d.filesize) for d in self.duplicate_set.duplicates])
        
        # Row: Visual Distance (for photo sets with perceptual hash)
        if not self.duplicate_set.original.is_video and self.duplicate_set.visual_distances:
            row = self.exif_table.rowCount()
            self.exif_table.insertRow(row)
            
            # Original column shows "—" (reference), duplicates show their distance
            distance_values = ["—"]  # Original
            for duplicate in self.duplicate_set.duplicates:
                dist = self.duplicate_set.visual_distances.get(duplicate.path, None)
                if dist is not None:
                    # Show distance and confidence
                    conf_pct, _ = distance_to_confidence(dist)
                    distance_values.append(f"{int(dist)} ({conf_pct}%)")
                else:
                    distance_values.append("—")
            
            self._add_metadata_row(row, "Visual Distance", distance_values)
        
        # Row: Duration (for video sets, always show)
        if self.duplicate_set.original.is_video:
            row = self.exif_table.rowCount()
            self.exif_table.insertRow(row)
            
            # Format duration as MM:SS or HH:MM:SS
            def format_duration(seconds: float) -> str:
                if seconds <= 0:
                    return "—"
                hours = int(seconds // 3600)
                minutes = int((seconds % 3600) // 60)
                secs = int(seconds % 60)
                if hours > 0:
                    return f"{hours}:{minutes:02d}:{secs:02d}"
                else:
                    return f"{minutes}:{secs:02d}"
            
            duration_values = []
            for photo in [self.duplicate_set.original] + self.duplicate_set.duplicates:
                duration_seconds = photo.exif.get("Video.Duration", 0.0)
                duration_values.append(format_duration(duration_seconds))
            
            self._add_metadata_row(row, "Duration", duration_values)
        
        # Row 4: DateTime taken - only show if underlying EXIF fields are missing or conflicting
        datetime_fields = ['Exif.DateTimeOriginal', 'Exif.DateTimeDigitized', '0th.DateTime']
        has_datetime_issue = any(f in self.duplicate_set.missing_exif or f in self.duplicate_set.conflicting_exif for f in datetime_fields)
        
        if has_datetime_issue:
            row = self.exif_table.rowCount()
            self.exif_table.insertRow(row)
            self._add_metadata_row(row, "DateTime Taken", [
                self._get_datetime_taken(self.duplicate_set.original.exif)
            ] + [self._get_datetime_taken(d.exif) for d in self.duplicate_set.duplicates],
            field_name="Meta.DateTimeTaken")
        
        # Collect all EXIF fields (missing and conflicting)
        all_exif_fields = set()
        all_exif_fields.update(self.duplicate_set.missing_exif.keys())
        all_exif_fields.update(self.duplicate_set.conflicting_exif.keys())
        
        # Add EXIF fields if present
        if all_exif_fields:
            for field in sorted(all_exif_fields):
                row = self.exif_table.rowCount()
                self.exif_table.insertRow(row)
                
                # Original value
                orig_value = self.duplicate_set.original.exif.get(field, "—")
                if field in self.duplicate_set.conflicting_exif:
                    orig_value, _ = self.duplicate_set.conflicting_exif[field]
                
                # Format original value
                orig_formatted = self._format_exif_value(field, orig_value, self.duplicate_set.original.exif)
                
                # Duplicate values
                dup_values = []
                for duplicate in self.duplicate_set.duplicates:
                    dup_value = duplicate.exif.get(field, "—")
                    dup_formatted = self._format_exif_value(field, dup_value, duplicate.exif)
                    dup_values.append(dup_formatted)
                
                self._add_exif_row(row, field, [orig_formatted] + dup_values,
                                   is_missing=field in self.duplicate_set.missing_exif,
                                   is_conflicting=field in self.duplicate_set.conflicting_exif)
        
        # Adjust table height to content
        total_height = self.exif_table.horizontalHeader().height()
        for i in range(self.exif_table.rowCount()):
            total_height += self.exif_table.rowHeight(i)
        self.exif_table.setMinimumHeight(min(total_height + 10, 400))
        self.exif_table.setMaximumHeight(min(total_height + 10, 400))
    
    def _add_metadata_row(self, row: int, label: str, values: List[str], field_name: Optional[str] = None) -> None:
        """Add a metadata row to the table. If field_name is provided, the row is lockable (EXIF-derived)."""
        # If this is an EXIF-derived field, store it for locking
        if field_name:
            self.row_to_field[row] = field_name
        
        # Show lock indicator if field is locked
        is_locked = field_name and field_name in self.duplicate_set.locked_fields
        lock_indicator = "🔒 " if is_locked else ("   " if field_name else "")  # 3 spaces if lockable but not locked
        label_text = lock_indicator + label
        
        # First column: label
        label_cell = QTableWidgetItem(label_text)
        label_cell.setFlags(label_cell.flags() & ~Qt.ItemIsEditable)
        if field_name:
            label_cell.setToolTip(f"EXIF-derived field\nClick to lock/unlock")
        font = label_cell.font()
        font.setBold(True)
        label_cell.setFont(font)
        
        # Set background color
        if is_locked:
            label_cell.setBackground(QColor(200, 220, 255))  # Light blue for locked
        else:
            label_cell.setBackground(QColor(240, 240, 240))  # Light gray background
        
        self.exif_table.setItem(row, 0, label_cell)
        
        # Data columns: original + duplicates
        for col, value in enumerate(values, start=1):
            cell = QTableWidgetItem(value)
            cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
            # Add tooltip with full value in case it's truncated
            if field_name:
                cell.setToolTip(f"{label}: {value}\nClick to lock/unlock")
            else:
                cell.setToolTip(value)
            
            # Add blue tint if locked
            if is_locked:
                cell.setBackground(QColor(200, 220, 255))  # Light blue for locked
            
            self.exif_table.setItem(row, col, cell)
    
    def _add_exif_row(self, row: int, field: str, values: List[str], is_missing: bool, is_conflicting: bool) -> None:
        """Add an EXIF field row to the table with highlighting and locking capability."""
        # Store the field name for this row
        self.row_to_field[row] = field
        
        # First column: field name (without IFD prefix for readability)
        field_display = field.split('.')[-1] if '.' in field else field
        
        # Show lock indicator if field is locked
        is_locked = field in self.duplicate_set.locked_fields
        lock_indicator = "🔒 " if is_locked else "   "  # 3 spaces if not locked
        label_text = lock_indicator + field_display
        
        label_cell = QTableWidgetItem(label_text)
        label_cell.setFlags(label_cell.flags() & ~Qt.ItemIsEditable)
        label_cell.setToolTip(f"EXIF field: {field}\nClick to lock/unlock")  # Full field name in tooltip
        font = label_cell.font()
        font.setBold(True)
        label_cell.setFont(font)
        label_cell.setBackground(QColor(240, 240, 240))  # Light gray background
        
        # If locked, add a visual indicator
        if is_locked:
            label_cell.setBackground(QColor(200, 220, 255))  # Light blue for locked
        
        self.exif_table.setItem(row, 0, label_cell)
        
        # Data columns
        for col, value in enumerate(values, start=1):
            cell = QTableWidgetItem(value)
            cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
            cell.setToolTip(f"{field_display}: {value}\nClick to lock/unlock")  # Show full value in tooltip
            
            # Highlight missing fields (yellow) - only in duplicate columns
            if is_missing and col > 1:
                cell.setBackground(QColor(255, 255, 200))  # Light yellow
            # Highlight conflicting fields (orange) - all columns
            elif is_conflicting:
                cell.setBackground(QColor(255, 220, 180))  # Light orange
            
            # Add blue tint if locked
            if is_locked:
                current_color = cell.background().color()
                # Blend with blue
                r = int(current_color.red() * 0.8 + 200 * 0.2)
                g = int(current_color.green() * 0.8 + 220 * 0.2)
                b = int(current_color.blue() * 0.8 + 255 * 0.2)
                cell.setBackground(QColor(r, g, b))
            
            self.exif_table.setItem(row, col, cell)

    def on_cell_clicked(self, row: int, col: int) -> None:
        """Handle cell clicks to toggle field locking for EXIF rows."""
        # Only handle EXIF field rows (those with field names in row_to_field)
        if row not in self.row_to_field:
            return
        
        field = self.row_to_field[row]
        
        # Toggle lock state
        if field in self.duplicate_set.locked_fields:
            self.duplicate_set.locked_fields.remove(field)
            # If this is a meta field, unlock underlying fields too
            if field == "Meta.DateTimeTaken":
                self.duplicate_set.locked_fields.discard("Exif.DateTimeOriginal")
                self.duplicate_set.locked_fields.discard("Exif.DateTimeDigitized")
                self.duplicate_set.locked_fields.discard("0th.DateTime")
        else:
            self.duplicate_set.locked_fields.add(field)
            # If this is a meta field, lock underlying fields too
            if field == "Meta.DateTimeTaken":
                self.duplicate_set.locked_fields.add("Exif.DateTimeOriginal")
                self.duplicate_set.locked_fields.add("Exif.DateTimeDigitized")
                self.duplicate_set.locked_fields.add("0th.DateTime")
        
        # Refresh the display
        self.refresh()

    def refresh(self) -> None:
        """Refresh the widget display. Thumbnails loaded async by ThumbnailLoader."""
        duplicate_paths = {d.path for d in self.duplicate_set.duplicates}
        self.duplicate_set.false_positive_paths.intersection_update(duplicate_paths)
        self._populate_exif_table()
        self._refresh_duplicate_headers()

        for duplicate, checkbox in zip(self.duplicate_set.duplicates, self.duplicate_fp_checkboxes):
            checkbox.blockSignals(True)
            checkbox.setChecked(duplicate.path in self.duplicate_set.false_positive_paths)
            checkbox.blockSignals(False)
        
        # Update button states
        self.copy_missing_btn.setEnabled(bool(self.duplicate_set.missing_exif) and self.duplicate_set.status == SetStatus.NEW)
        self.copy_conflicts_btn.setEnabled(bool(self.duplicate_set.conflicting_exif) and self.duplicate_set.status == SetStatus.NEW)
        deletable_count = self.duplicate_set.deletable_duplicates_count
        total_duplicates = len(self.duplicate_set.duplicates)
        self.delete_all_btn.setEnabled(deletable_count > 0 and self.duplicate_set.status == SetStatus.NEW)

        if total_duplicates == 0:
            self.delete_all_btn.setText("Delete duplicates")
        elif deletable_count == 0:
            self.delete_all_btn.setText(f"All {total_duplicates} marked false positive")
        elif deletable_count == total_duplicates:
            self.delete_all_btn.setText(f"Delete {deletable_count} duplicate(s)")
        else:
            skipped = total_duplicates - deletable_count
            self.delete_all_btn.setText(f"Delete {deletable_count} duplicate(s) ({skipped} FP skipped)")
        
        # Apply visual styling for false positives
        self._update_false_positive_styling()

    def _refresh_duplicate_headers(self) -> None:
        headers = ["Field", "Original"]
        for index, duplicate in enumerate(self.duplicate_set.duplicates, start=1):
            label = f"Duplicate {index}"
            if duplicate.path in self.duplicate_set.false_positive_paths:
                label += " (FP)"
            headers.append(label)
        self.exif_table.setHorizontalHeaderLabels(headers)

    def _set_duplicate_false_positive(self, duplicate_path: Path, is_false_positive: bool) -> None:
        if is_false_positive:
            self.duplicate_set.false_positive_paths.add(duplicate_path)
        else:
            self.duplicate_set.false_positive_paths.discard(duplicate_path)

        logger.info(
            "%s duplicate '%s' as false positive for '%s'",
            "Marked" if is_false_positive else "Unmarked",
            duplicate_path.name,
            self.duplicate_set.original.filename,
        )
        self.refresh()

    def copy_missing(self) -> None:
        if not self.duplicate_set.missing_exif:
            logger.debug(f"User attempted to copy missing EXIF for '{self.duplicate_set.original.filename}', but no missing fields")
            QMessageBox.information(self, "Nothing to copy", "No missing EXIF fields for this set.")
            return
        
        logger.info(f"User selected to copy {len(self.duplicate_set.missing_exif)} missing EXIF fields for '{self.duplicate_set.original.filename}'")
        # Check if any fields are locked
        locked_count = len([f for f in self.duplicate_set.missing_exif if f in self.duplicate_set.locked_fields])
        if locked_count > 0:
            msg = QMessageBox.question(self, "Locked fields", 
                f"This set has {locked_count} locked field(s) that will be skipped. Continue?",
                QMessageBox.Yes | QMessageBox.No)
            if msg == QMessageBox.No:
                logger.info(f"User cancelled copy due to locked fields")
                return
        
        # Filter out locked fields
        fields_to_copy = {k: v for k, v in self.duplicate_set.missing_exif.items() if k not in self.duplicate_set.locked_fields}
        
        if fields_to_copy and copy_missing_fields(self.duplicate_set, fields=fields_to_copy.keys()):
            logger.info(f"Successfully copied {len(fields_to_copy)} missing EXIF fields to '{self.duplicate_set.original.filename}'")
            QMessageBox.information(self, "Success", "Missing EXIF fields copied to original")
            self.refresh()
        elif not fields_to_copy:
            QMessageBox.information(self, "Nothing to copy", "All missing EXIF fields are locked.")
        else:
            logger.error(f"Failed to copy missing EXIF fields to '{self.duplicate_set.original.filename}'")

    def copy_conflicts(self) -> None:
        if not self.duplicate_set.conflicting_exif:
            logger.debug(f"User attempted to copy conflicting EXIF for '{self.duplicate_set.original.filename}', but no conflicting fields")
            QMessageBox.information(self, "Nothing to copy", "No conflicting EXIF fields for this set.")
            return
        
        logger.info(f"User selected to copy {len(self.duplicate_set.conflicting_exif)} conflicting EXIF fields for '{self.duplicate_set.original.filename}'")
        # Check if any fields are locked
        locked_count = len([f for f in self.duplicate_set.conflicting_exif if f in self.duplicate_set.locked_fields])
        if locked_count > 0:
            msg = QMessageBox.question(self, "Locked fields", 
                f"This set has {locked_count} locked field(s) that will be skipped. Continue?",
                QMessageBox.Yes | QMessageBox.No)
            if msg == QMessageBox.No:
                return
        
        # Filter out locked fields
        fields_to_copy = {k: v for k, v in self.duplicate_set.conflicting_exif.items() if k not in self.duplicate_set.locked_fields}
        
        if fields_to_copy and copy_conflicting_fields(self.duplicate_set, fields=fields_to_copy.keys()):
            QMessageBox.information(self, "Success", "Conflicting EXIF fields overwritten on original")
            self.refresh()
        elif not fields_to_copy:
            QMessageBox.information(self, "Nothing to copy", "All conflicting EXIF fields are locked.")

    def delete_all(self) -> None:
        total_duplicates = len(self.duplicate_set.duplicates)
        deletable_count = self.duplicate_set.deletable_duplicates_count
        skipped_count = total_duplicates - deletable_count

        if total_duplicates == 0:
            QMessageBox.information(self, "Nothing to delete", "No duplicates remain in this set.")
            return

        if deletable_count == 0:
            QMessageBox.information(
                self,
                "Nothing to delete",
                "All duplicates in this set are marked as false positives.",
            )
            return

        message = f"Delete {deletable_count} duplicate(s)?"
        if skipped_count:
            message += f"\n\n{skipped_count} duplicate(s) marked false positive will be skipped."

        ok = QMessageBox.question(self, "Confirm delete", message, QMessageBox.Yes | QMessageBox.No)
        if ok == QMessageBox.Yes:
            logger.info(
                "User confirmed deleting %d duplicates (%d skipped false positives) of '%s'",
                deletable_count,
                skipped_count,
                self.duplicate_set.original.filename,
            )
            deleted = delete_all_duplicates(self.duplicate_set)
            if deleted > 0:
                logger.info(f"Successfully deleted {deleted} duplicates of '{self.duplicate_set.original.filename}'")
                feedback = f"Deleted {deleted} duplicate(s)."
                if skipped_count:
                    feedback += f" {skipped_count} marked false positive were skipped."
                QMessageBox.information(self, "Deleted", feedback)
                if hasattr(self.main, 'update_list'):
                    self.main.update_list()
            else:
                logger.error(f"Failed to delete duplicates of '{self.duplicate_set.original.filename}'")
    
    def _on_thumbnail_clicked(self, photo_path: Path) -> None:
        """Handle thumbnail click to show zoom dialog with navigation through duplicates."""
        logger.info(f"[SetWidget] Opening zoom dialog for {photo_path}")
        try:
            is_video = self.duplicate_set.original.is_video
            dialog = ZoomDialog(photo_path, is_video=is_video, duplicate_set=self.duplicate_set, parent=self)
            dialog.exec()
        except Exception as e:
            logger.exception(f"Failed to open zoom dialog for {photo_path}: {e}")
            QMessageBox.warning(self, "Error", f"Failed to open preview:\n{e}")

    def _update_false_positive_styling(self) -> None:
        """Apply visual styling to indicate false positive status."""
        fp_count = sum(1 for d in self.duplicate_set.duplicates if d.path in self.duplicate_set.false_positive_paths)
        total_duplicates = len(self.duplicate_set.duplicates)

        if fp_count > 0 and fp_count == total_duplicates:
            self.fp_banner.setText("ALL DUPLICATES MARKED FALSE POSITIVE")
            self.fp_banner.setVisible(True)
            self.setStyleSheet("""
                SetWidget {
                    background-color: #ffe0b2;
                    border: 2px solid #ff9800;
                    border-left: 8px solid #ff6f00;
                }
                QLabel {
                    color: #5d4037;
                }
                QLabel#fpBanner {
                    background-color: #ffebee;
                    color: #b71c1c;
                    border: 2px solid #b71c1c;
                    font-weight: bold;
                    letter-spacing: 1px;
                }
                QTableWidget {
                    background-color: #fff3e0;
                }
                QHeaderView::section {
                    background-color: #ffe0b2;
                }
            """)
            self.photos_container.setStyleSheet("background-color: #ffe0b2;")
            self.original_thumb.setStyleSheet(self._original_thumb_fp_style)
        elif fp_count > 0:
            self.fp_banner.setText(f"PARTIAL FALSE POSITIVES ({fp_count}/{total_duplicates})")
            self.fp_banner.setVisible(True)
            self.setStyleSheet("""
                SetWidget {
                    background-color: #fff8e1;
                    border: 2px solid #ffb300;
                    border-left: 8px solid #ff8f00;
                }
                QLabel#fpBanner {
                    background-color: #fff3e0;
                    color: #e65100;
                    border: 2px solid #ffb300;
                    font-weight: bold;
                    letter-spacing: 1px;
                }
                QTableWidget {
                    background-color: #fffdf5;
                }
                QHeaderView::section {
                    background-color: #fff3e0;
                }
            """)
            self.photos_container.setStyleSheet("background-color: #fff8e1;")
            self.original_thumb.setStyleSheet(self._original_thumb_style)
        else:
            # Reset to normal appearance
            self.fp_banner.setVisible(False)
            self.setStyleSheet("")
            self.photos_container.setStyleSheet("")
            self.original_thumb.setStyleSheet(self._original_thumb_style)

        for duplicate, thumb, checkbox in zip(self.duplicate_set.duplicates, self.duplicate_thumbs, self.duplicate_fp_checkboxes):
            if duplicate.path in self.duplicate_set.false_positive_paths:
                thumb.setStyleSheet(self._duplicate_thumb_fp_style)
                checkbox.setStyleSheet("color: #e65100; font-weight: bold;")
            else:
                thumb.setStyleSheet(self._duplicate_thumb_style)
                checkbox.setStyleSheet("")

    def mousePressEvent(self, event):
        """Select the corresponding QListWidgetItem when this widget is clicked."""
        try:
            lw = getattr(self.main, 'list_widget', None)
            if lw is not None:
                for i in range(lw.count()):
                    it = lw.item(i)
                    if it and it.data(Qt.UserRole) is self.duplicate_set:
                        lw.setCurrentItem(it)
                        break
        except Exception:
            logger.exception("Failed to set list selection from SetWidget click")
        return super().mousePressEvent(event)


class ScannerWorker(QObject):
    finished = Signal(list, dict, dict)  # Extended to include hashes
    progress_update = Signal(int)  # Emits 0-100 progress value
    status_update = Signal(str)  # Emits phase/status label

    def __init__(self, scan_path: Path, glob_patterns: List[str]):
        super().__init__()
        self.scan_path = scan_path
        self.glob_patterns = glob_patterns
        self._cancel_event = None

    def set_cancel_event(self, cancel_event) -> None:
        """Set the threading.Event used to signal cancellation."""
        self._cancel_event = cancel_event

    def run(self):
        try:
            sets, thumbnails, hashes = find_duplicates(
                self.scan_path,
                original_globs=self.glob_patterns,
                on_progress=lambda progress, phase: self._emit_progress(progress, phase),
                cancel_event=self._cancel_event
            )
            self.finished.emit(sets, thumbnails, hashes)
        except Exception as e:
            logger.exception("Scanner failed: %s", e)
            self.finished.emit([], {}, {})
    
    def _emit_progress(self, progress: int, phase: str) -> None:
        """Emit progress and status updates.
        
        Maps scan progress (0-100) to GUI progress (0-90%), reserving 90-100% for result loading.
        """
        # Map scan phase progress (0-100) to GUI overall progress (0-90%)
        gui_progress = int(progress * 0.9)
        
        logger.debug(f"[ScannerWorker] Scan {progress}% → GUI {gui_progress}% ({phase})")
        self.progress_update.emit(gui_progress)
        
        # Format phase label for display
        if phase == "Complete":
            status = "✓ Scan complete - loading results..."
        else:
            status = f"{phase}..."
        self.status_update.emit(status)


class DeduperMainWindow(QMainWindow):
    sets: List[DuplicateSet]
    thread: Optional[Any]
    worker: Optional[Any]

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Photo Deduper")
        self.resize(1200, 800)

        self.sets = []
        self.thread = None
        self.worker = None
        self.total_files = 0
        self._next_progress_log = 0
        self._last_status_logged = None
        self._thumb_thread = None
        self._thumb_loader = None
        self._thumbnail_cache = {}  # Cache loaded thumbnails: {photo_path_str: jpeg_bytes}
        self._update_list_start_time = 0.0  # Track update_list() total duration
        self._cancel_event = None  # Used to cancel scan
        self._hashes = {}  # Store perceptual hashes for dynamic re-glob: {Path: (dhash_h, dhash_v)}
        self._scanned_directory = None  # Store the scanned directory Path for re-glob

        main = QWidget()
        self.setCentralWidget(main)
        v = QVBoxLayout(main)

        # Top controls - single directory
        top = QHBoxLayout()
        self.dir_edit = QLineEdit()
        self.dir_btn = QPushButton("Browse")
        self.dir_btn.clicked.connect(self.browse_directory)
        self.scan_btn = QPushButton("Scan")
        self.scan_btn.clicked.connect(self.start_scan)
        top.addWidget(QLabel("Directory:"))
        top.addWidget(self.dir_edit)
        top.addWidget(self.dir_btn)
        top.addWidget(self.scan_btn)
        v.addLayout(top)

        # Glob pattern input for original selection
        glob_row = QHBoxLayout()
        glob_label = QLabel("Original priority glob(s):")
        glob_label.setToolTip(
            "Comma-separated glob patterns (e.g., **/originals/*.jpg, **/Camera/*)\n"
            "Files matching these patterns will be prioritized as originals.\n"
            "Patterns match against the full path relative to the scan directory."
        )
        self.glob_edit = QLineEdit()
        self.glob_edit.setPlaceholderText("e.g., **/originals/*, **/Camera/*")
        self.glob_apply_btn = QPushButton("Apply")
        self.glob_apply_btn.clicked.connect(self.apply_glob_patterns)
        self.glob_apply_btn.setEnabled(False)  # Only enabled after scan completes
        glob_row.addWidget(glob_label)
        glob_row.addWidget(self.glob_edit)
        glob_row.addWidget(self.glob_apply_btn)
        v.addLayout(glob_row)

        # Summary label
        self.summary_label = QLabel("")
        v.addWidget(self.summary_label)

        # Main content: vertical feed of set widgets
        self.list_widget = QListWidget()
        v.addWidget(self.list_widget)

        # Filters
        filt = QHBoxLayout()
        self.chk_falsepos = QCheckBox("Has false-positive duplicates")
        self.chk_falsepos.setChecked(False)  # OFF by default
        self.chk_deleted = QCheckBox("Show deleted")
        self.chk_conflicts = QCheckBox("Has conflicts")
        self.chk_missing = QCheckBox("Has missing EXIF")
        for c in (self.chk_falsepos, self.chk_deleted, self.chk_conflicts, self.chk_missing):
            c.stateChanged.connect(self.update_list)
            filt.addWidget(c)
        v.addLayout(filt)

        # Bulk actions
        bulk = QHBoxLayout()
        self.bulk_copy_missing_btn = QPushButton("Bulk copy missing")
        self.bulk_copy_missing_btn.clicked.connect(self.bulk_copy_missing)
        self.bulk_copy_conflicts_btn = QPushButton("Bulk copy conflicts")
        self.bulk_copy_conflicts_btn.clicked.connect(self.bulk_copy_conflicts)
        self.bulk_delete_btn = QPushButton("Bulk delete duplicates")
        self.bulk_delete_btn.clicked.connect(self.bulk_delete_duplicates)
        bulk.addWidget(self.bulk_copy_missing_btn)
        bulk.addWidget(self.bulk_copy_conflicts_btn)
        bulk.addWidget(self.bulk_delete_btn)
        v.addLayout(bulk)

        # Progress bar with status label
        progress_layout = QHBoxLayout()
        self.progress = QProgressBar()
        self.status_label = QLabel("")
        self.status_label.setMaximumWidth(200)
        progress_layout.addWidget(self.progress)
        progress_layout.addWidget(self.status_label)
        v.addLayout(progress_layout)

    def _set_progress(self, value: int, context: str = "") -> None:
        """Centralized progress bar update with milestone logging."""
        old_value = self.progress.value()
        self.progress.setValue(value)
        
        # Log if going backwards (bug detection)
        if value < old_value and old_value - value > 1:
            logger.warning(f"[GUI] Progress went BACKWARDS: {old_value}% → {value}% ({context})")
        
        # Log at 5% milestones
        while value >= self._next_progress_log:
            logger.info(f"[GUI] Progress {self._next_progress_log}% ({context})")
            if self._next_progress_log >= 100:
                self._next_progress_log = 101
                break
            self._next_progress_log += 5

    def _set_progress_range(self, min_val: int, max_val: int, context: str = "") -> None:
        """Centralized progress range change with logging."""
        logger.info(f"[GUI] Progress range set to [{min_val}, {max_val}] ({context})")
        self.progress.setRange(min_val, max_val)

    def _set_status(self, text: str, context: str = "") -> None:
        """Centralized status label update with logging."""
        if text != self._last_status_logged:
            logger.info(f"[GUI] Status: '{text}' ({context})")
            self._last_status_logged = text
        self.status_label.setText(text)

    def browse_directory(self):
        d = QFileDialog.getExistingDirectory(self, "Select directory to scan")
        if d:
            logger.info(f"User selected directory: {d}")
            self.dir_edit.setText(d)

    def start_scan(self):
        scan_dir = self.dir_edit.text().strip()
        if not scan_dir:
            QMessageBox.warning(self, "Missing directory", "Please select a directory")
            logger.warning("Scan attempted without selecting directory")
            return
        
        p = Path(scan_dir).resolve()
        logger.info(f"Starting scan of directory: {p}")
        
        # Parse glob patterns
        glob_text = self.glob_edit.text().strip()
        glob_patterns = []
        if glob_text:
            # Split by comma and clean up whitespace
            glob_patterns = [pattern.strip() for pattern in glob_text.split(',') if pattern.strip()]
            logger.info(f"Using {len(glob_patterns)} glob pattern(s) for original selection: {glob_patterns}")
        
        # Store scanned directory and disable Apply button until scan completes
        self._scanned_directory = p
        self.glob_apply_btn.setEnabled(False)
        
        # Cancel any running thumbnail loader from previous scan
        if self._thumb_thread and self._thumb_thread.isRunning():
            logger.info("[GUI] Canceling previous thumbnail loading (starting new scan)")
            self._thumb_thread.quit()
            self._thumb_thread.wait()
            logger.debug("[GUI] Previous thumbnail thread stopped")
        
        self.scan_btn.setEnabled(False)
        self.list_widget.clear()
        self._thumbnail_cache = {}
        self._set_progress_range(0, 100, "start_scan")
        self._set_progress(0, "start_scan")
        self._set_status("Starting scan...", "start_scan")
        self._next_progress_log = 0
        QApplication.processEvents()  # Force repaint

        # Create cancellation event for pipeline
        self._cancel_event = threading.Event()
        self._cancel_event.clear()

        self.thread = QThread()
        self.worker = ScannerWorker(p, glob_patterns)
        self.worker.set_cancel_event(self._cancel_event)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress_update.connect(self.on_progress_update)
        self.worker.status_update.connect(self.on_status_update)
        self.worker.finished.connect(self.on_scan_finished)
        self.thread.start()

    def on_progress_update(self, value: int) -> None:
        """Called when progress changes (0-100)."""
        self._set_progress(value, "scan_worker")

    def on_status_update(self, text: str) -> None:
        """Called when status/phase changes."""
        self._set_status(text, "scan_worker")

    def on_scan_finished(self, sets: List[DuplicateSet], thumbnails: Dict[str, bytes], hashes: Dict) -> None:
        if self.thread is not None:
            self.thread.quit()
            self.thread.wait()
            self.thread = None
        self.worker = None
        self.sets = sets
        self._thumbnail_cache = thumbnails
        self._hashes = hashes
        self.glob_apply_btn.setEnabled(True)  # Enable the Apply button after scan
        logger.info(f"Scan complete. Found {len(sets)} duplicate sets")
        # Progress bar is now at ~90% from scan completion. update_list() will handle 90-100% for result loading
        logger.debug(f"[GUI] on_scan_finished: scan reached ~90%, handing off to update_list() for 90-100% result loading")
        # Let update_list() manage the progress bar for result loading (90-100%)
        self.update_list()
        self.scan_btn.setEnabled(True)

    def update_list(self):
        """Populate the list with SetWidget items (deferred loading for performance).
        
        Progress allocation: scan 0-90%, widget creation 90-95%, thumbnails 95-100%.
        """
        update_start = time.time()
        logger.debug("[GUI] update_list() called - starting result loading (90-100%)")
        
        # Store start time for total duration tracking
        self._update_list_start_time = update_start
        
        # Cancel any running thumbnail loader before clearing widgets
        self._cancel_thumbnail_loading()
        
        # Clear list
        clear_start = time.time()
        self.list_widget.clear()
        logger.debug(f"[PERF] List cleared in {time.time() - clear_start:.2f}s")
        
        # Filter sets
        filtered_sets = []
        for s in self.sets:
            # Apply filters (OR across enabled filters)
            any_filter_enabled = (
                self.chk_falsepos.isChecked()
                or self.chk_deleted.isChecked()
                or self.chk_conflicts.isChecked()
                or self.chk_missing.isChecked()
            )
            if any_filter_enabled:
                matches_filter = False
                if self.chk_falsepos.isChecked() and s.has_false_positives:
                    matches_filter = True
                if self.chk_deleted.isChecked() and s.status == SetStatus.DELETED:
                    matches_filter = True
                if self.chk_conflicts.isChecked() and s.conflicting_exif:
                    matches_filter = True
                if self.chk_missing.isChecked() and s.missing_exif:
                    matches_filter = True
                if not matches_filter:
                    continue
            filtered_sets.append(s)
        
        # Log filter application
        filters_applied = []
        if self.chk_falsepos.isChecked():
            filters_applied.append("false-positives")
        if self.chk_deleted.isChecked():
            filters_applied.append("deleted")
        if self.chk_conflicts.isChecked():
            filters_applied.append("has-conflicts")
        if self.chk_missing.isChecked():
            filters_applied.append("has-missing-exif")
        filter_str = ", ".join(filters_applied) if filters_applied else "none"
        logger.info(f"Applied filters: {filter_str}. Showing {len(filtered_sets)} of {len(self.sets)} sets | Filter time: {time.time() - update_start:.2f}s")
        
        # Update summary immediately
        total = len(self.sets)
        shown = len(filtered_sets)
        self.summary_label.setText(f"Showing {shown} of {total} duplicate sets")
        
        # Continue progress from scan completion (already at ~90%) - no range change needed
        logger.debug(f"[GUI] Result loading: building widgets for {shown} sets (continuing from 90%)")
        if shown > 0:
            # Don't change range - keep at [0, 100] for consistent absolute progress
            self._set_progress(90, "result_loading")
            self._set_status("Loading results...", "result_loading")
        else:
            # No results to load - jump to 100%
            self._set_progress(100, "no_results")
            self._set_status("", "no_results")
        
        # Add items in batches with deferred widget creation
        self._populate_widgets_batch(filtered_sets, 0)
    
    def _cancel_thumbnail_loading(self):
        """Cancel running thumbnail loader without blocking the GUI thread."""
        if self._thumb_loader:
            self._thumb_loader.cancel()  # Non-blocking: sets stop flag
        if self._thumb_thread and self._thumb_thread.isRunning():
            logger.info("[GUI] Canceling thumbnail loading")
            # Disconnect signals to prevent stale updates
            if self._thumb_loader:
                try:
                    self._thumb_loader.thumbnail_ready.disconnect()
                    self._thumb_loader.progress_update.disconnect()
                    self._thumb_loader.all_done.disconnect()
                except:
                    pass
            self._thumb_thread.quit()
            # Short wait - should be near-instant since cancel flag exits loop
            if not self._thumb_thread.wait(3000):
                logger.warning("[GUI] Thumbnail thread did not stop within 3s, forcing termination")
                self._thumb_thread.terminate()
                self._thumb_thread.wait()
            logger.debug("[GUI] Previous thumbnail thread stopped")
    
    def _populate_widgets_batch(self, sets: List[DuplicateSet], start_idx: int, batch_size: int = 20):
        """Add items in batches to avoid UI freezing.
        
        Updates progress bar in the 90-95% range (widget creation).
        Uses QTimer.singleShot(0, ...) between batches to yield to Qt event loop.
        Starts thumbnail loading after first batch to allow early inspection.
        """
        batch_start = time.time()
        end_idx = min(start_idx + batch_size, len(sets))
        total = len(sets)
        
        # On first batch, disable updates and thumbnail clicks for the entire loading process
        if start_idx == 0:
            self.list_widget.setUpdatesEnabled(False)
            self._disable_all_thumbnail_clicks()
        
        # Add this batch of items without any intermediate layout recalculations
        for i in range(start_idx, end_idx):
            s = sets[i]
            item = QListWidgetItem()
            item.setData(Qt.UserRole, s)
            widget = SetWidget(s, main_window=self, parent=self.list_widget)
            # Let widget report its own sizeHint - don't force fixed size
            hint = widget.sizeHint()
            if not hint.isValid():
                hint = QSize(1000, 600)  # Fallback if sizeHint fails
            item.setSizeHint(hint)
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, widget)
        
        batch_time = time.time() - batch_start
        widgets_per_sec = batch_size / batch_time if batch_time > 0 else 0
        
        # Update progress bar in 90-95% range (widget creation)
        if total > 0:
            progress_in_range = 90 + int((end_idx / total) * 5)
            if end_idx % 100 == 0 or end_idx == total:  # Log every 100 widgets or at end
                logger.info(f"[PERF] Widgets: {end_idx}/{total} ({progress_in_range}%) | {widgets_per_sec:.1f} widgets/sec | batch: {batch_time:.2f}s")
            self._set_progress(progress_in_range, "batch_loading")
        
        # No processEvents() here - QTimer.singleShot(0, ...) between batches
        # already yields to the event loop. Calling processEvents() during batch
        # creation can cause transient native window flicker on Windows.
        
        # After first batch completes, enable updates briefly and start eager thumbnail loading
        # This lets users inspect items at the top while the rest of the list is still loading
        if start_idx == 0 and end_idx > 0 and end_idx < total:
            logger.debug(f"[GUI] First batch complete ({end_idx}/{total}) - enabling updates and starting eager thumbnail loading")
            self.list_widget.setUpdatesEnabled(True)
            self._start_eager_thumbnail_loading()
            self.list_widget.setUpdatesEnabled(False)
        
        # Schedule next batch if there are more items
        if end_idx < total:
            QTimer.singleShot(0, lambda: self._populate_widgets_batch(sets, end_idx, batch_size))
        else:
            # All widgets added - re-enable updates and finalize
            self.list_widget.setUpdatesEnabled(True)
            self._finalize_widget_loading(total)
    
    def _start_eager_thumbnail_loading(self):
        """Start loading thumbnails for currently visible items while more widgets are still being added.
        
        This allows users to inspect items at the top of the list before all items have finished loading.
        The finalization pass will later load any remaining uncached thumbnails.
        """
        # Build work queue for visible items only
        visible_items = []
        
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item is None:
                continue
            ds = item.data(Qt.UserRole)
            widget = self.list_widget.itemWidget(item)
            if not isinstance(widget, SetWidget):
                continue
            
            # Check if item is visible in viewport
            rect = self.list_widget.visualItemRect(item)
            is_visible = rect.intersects(self.list_widget.viewport().rect())
            
            if not is_visible:
                continue  # Skip non-visible items for now
            
            # Original photo
            orig_path = str(ds.original.path)
            if orig_path not in self._thumbnail_cache:
                visible_items.append((i, orig_path))
            
            # Duplicate photos
            for dup in ds.duplicates:
                dup_path = str(dup.path)
                if dup_path not in self._thumbnail_cache:
                    visible_items.append((i, dup_path))
        
        if visible_items:
            logger.info(f"[GUI] Starting eager thumbnail loading for {len(visible_items)} visible items")
            self._set_status(f"Loading visible thumbnails... 0/{len(visible_items)}", "eager_thumb_loading")
            self._start_thumbnail_loading(visible_items)
    
    def _finalize_widget_loading(self, total: int):
        """After all widgets are created, apply cached thumbnails and load remaining uncached ones.
        
        If eager thumbnail loading already started, this just loads off-screen items that weren't visible yet.
        """
        thumb_start = time.time()
        logger.debug(f"[GUI] All {total} widgets created - applying cached thumbnails")
        self._set_progress(95, "widgets_loaded")
        
        # Re-enable thumbnail clicks now that all widgets are fully created
        self._enable_all_thumbnail_clicks()
        
        # Apply cached thumbnails and build work queue for missing ones
        cached_count = 0
        visible_items = []
        non_visible_items = []
        
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            ds = item.data(Qt.UserRole)
            widget = self.list_widget.itemWidget(item)
            if not isinstance(widget, SetWidget):
                continue
            
            # Check viewport visibility
            rect = self.list_widget.visualItemRect(item)
            is_visible = rect.intersects(self.list_widget.viewport().rect())
            
            # Original photo
            orig_path = str(ds.original.path)
            if orig_path in self._thumbnail_cache:
                widget.apply_thumbnail(orig_path, self._thumbnail_cache[orig_path])
                cached_count += 1
            elif is_visible:
                visible_items.append((i, orig_path))
            else:
                non_visible_items.append((i, orig_path))
            
            # Duplicate photos
            for dup in ds.duplicates:
                dup_path = str(dup.path)
                if dup_path in self._thumbnail_cache:
                    widget.apply_thumbnail(dup_path, self._thumbnail_cache[dup_path])
                    cached_count += 1
                elif is_visible:
                    visible_items.append((i, dup_path))
                else:
                    non_visible_items.append((i, dup_path))
            
            # Note: no processEvents() here - cache application is fast and
            # the event loop yields naturally via QTimer between operations
        
        work_items = visible_items + non_visible_items
        cache_time = time.time() - thumb_start
        
        if cached_count > 0:
            logger.info(f"[PERF] Applied {cached_count} cached thumbnails in {cache_time:.2f}s")
        
        # Only start new thumbnail loading if one isn't already running (eager loading may have started)
        if work_items and not (self._thumb_thread and self._thumb_thread.isRunning()):
            logger.info(f"[GUI] Loading {len(work_items)} thumbnails ({len(visible_items)} visible, {len(non_visible_items)} off-screen)")
            self._set_status(f"Loading thumbnails... 0/{len(work_items)}", "thumb_loading")
            self._start_thumbnail_loading(work_items)
        elif work_items:
            logger.info(f"[GUI] Thumbnail loading already running - {len(work_items)} items will be loaded when current batch completes")
        else:
            if not (self._thumb_thread and self._thumb_thread.isRunning()):
                self._set_progress(100, "all_cached")
                logger.info(f"[PERF] All thumbnails cached - total update_list: {time.time() - self._update_list_start_time:.2f}s")
                self._set_status("", "all_cached")
    
    def _disable_all_thumbnail_clicks(self):
        """Disable click handling on all thumbnail labels to prevent spurious clicks during widget creation."""
        count = 0
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            widget = self.list_widget.itemWidget(item)
            if isinstance(widget, SetWidget):
                widget.original_thumb.set_clickable(False)
                for thumb in widget.duplicate_thumbs:
                    thumb.set_clickable(False)
                count += 1
        logger.debug(f"[GUI] Disabled thumbnail clicks on {count} widgets")
    
    def _enable_all_thumbnail_clicks(self):
        """Re-enable click handling on all thumbnail labels after widget loading completes."""
        count = 0
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            widget = self.list_widget.itemWidget(item)
            if isinstance(widget, SetWidget):
                widget.original_thumb.set_clickable(True)
                for thumb in widget.duplicate_thumbs:
                    thumb.set_clickable(True)
                count += 1
        logger.info(f"[GUI] Enabled thumbnail clicks on {count} widgets")
    
    def _start_thumbnail_loading(self, work_items: List[tuple]):
        """Start background thumbnail loading thread."""
        self._thumb_thread = QThread()
        self._thumb_loader = ThumbnailLoader(work_items, precomputed=self._thumbnail_cache)
        self._thumb_loader.moveToThread(self._thumb_thread)
        self._thumb_thread.started.connect(self._thumb_loader.run)
        self._thumb_loader.thumbnail_ready.connect(self._on_thumbnail_ready)
        self._thumb_loader.progress_update.connect(self._on_thumbnail_progress)
        self._thumb_loader.all_done.connect(self._on_thumbnails_done)
        self._thumb_thread.start()

    def _on_thumbnail_progress(self, current: int, total: int):
        """Update status label and progress bar with thumbnail loading progress (95-100% range)."""
        self._set_status(f"Loading thumbnails... {current}/{total}", "thumb_progress")
        if total > 0:
            thumb_progress = 95 + int((current / total) * 5)
            self._set_progress(thumb_progress, "thumb_progress")

    def _on_thumbnail_ready(self, set_index: int, photo_path_str: str, jpeg_bytes: bytes):
        """Called when a thumbnail finishes loading."""
        # Store in cache for reuse
        self._thumbnail_cache[photo_path_str] = jpeg_bytes
        
        # Apply to widget if it still exists
        if set_index < self.list_widget.count():
            item = self.list_widget.item(set_index)
            if item is None:
                # Widget was cleared while thumbnail was loading (filter change, etc)
                return
            widget = self.list_widget.itemWidget(item)
            if isinstance(widget, SetWidget):
                widget.apply_thumbnail(photo_path_str, jpeg_bytes)

    def _on_thumbnails_done(self):
        """Called when all thumbnails have loaded."""
        if self._thumb_thread:
            self._thumb_thread.quit()
            self._thumb_thread.wait()
        self._set_progress(100, "thumbs_complete")
        if hasattr(self, '_update_list_start_time') and self._update_list_start_time > 0:
            total_time = time.time() - self._update_list_start_time
            logger.info(f"[PERF] Complete update_list operation finished in {total_time:.2f}s")
        logger.info("[GUI] All thumbnails loaded")
        self._set_status("", "thumbs_complete")

    def _refresh_widgets_for_sets(self, modified_sets: List[DuplicateSet]) -> None:
        """Refresh widgets for specified sets without rescanning.
        
        Used after bulk copy operations to update display with new EXIF data
        while preserving false positive markings and other UI state.
        """
        # Build a set of modified duplicate sets for fast lookup
        modified_set_ids = {id(s) for s in modified_sets}
        
        # Find and refresh the corresponding widgets
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item is None:
                continue
            
            ds = item.data(Qt.UserRole)
            if ds and id(ds) in modified_set_ids:
                widget = self.list_widget.itemWidget(item)
                if isinstance(widget, SetWidget):
                    widget.refresh()
                    logger.debug(f"Refreshed widget for {ds.original.filename}")

    def bulk_copy_missing(self):
        ok = QMessageBox.question(self, "Confirm bulk copy", "Copy all missing EXIF fields?", QMessageBox.Yes | QMessageBox.No)
        if ok == QMessageBox.Yes:
            logger.info(f"Starting bulk copy missing EXIF for {len(self.sets)} sets")
            # Set up progress bar
            self._set_progress_range(0, 100, "bulk_copy_missing")
            self._set_progress(0, "bulk_copy_missing")
            self._set_status("Copying missing EXIF...", "bulk_copy_missing")
            
            # Process each set and update progress
            success = []
            for i, s in enumerate(self.sets):
                if s.status == SetStatus.NEW and s.missing_exif:
                    # Filter out locked fields
                    fields_to_copy = {k: v for k, v in s.missing_exif.items() if k not in s.locked_fields}
                    if fields_to_copy:
                        if copy_missing_fields(s, fields=fields_to_copy.keys()):
                            success.append(s)
                            logger.debug(f"Copied missing EXIF for '{s.original.filename}' ({len(fields_to_copy)} fields, skipped {len(s.missing_exif) - len(fields_to_copy)} locked)")
                    else:
                        # All fields are locked for this set
                        logger.debug(f"Skipped '{s.original.filename}' - all missing fields are locked")
                progress_percent = int((i + 1) / len(self.sets) * 100) if self.sets else 0
                self._set_progress(progress_percent, "bulk_copy_missing")
                QApplication.processEvents()  # Keep UI responsive
            
            logger.info(f"Bulk copy missing EXIF complete. Success: {len(success)}, Failed: {len([s for s in self.sets if s.status == SetStatus.NEW and s.missing_exif]) - len(success)}")
            self._set_status("", "bulk_copy_missing_done")
            # Refresh only the modified widgets without full rescan (preserves false positive markings)
            self._refresh_widgets_for_sets(success)
            # Progress already at 100 from loop, ensure it's set
            self._set_progress(100, "bulk_copy_missing_done")
            QMessageBox.information(self, "Bulk complete", f"Copied missing EXIF on {len(success)} sets")

    def bulk_copy_conflicts(self):
        ok = QMessageBox.question(self, "Confirm bulk copy", "Copy all conflicting EXIF fields?", QMessageBox.Yes | QMessageBox.No)
        if ok == QMessageBox.Yes:
            logger.info(f"Starting bulk copy conflicting EXIF for {len(self.sets)} sets")
            # Set up progress bar
            self._set_progress_range(0, 100, "bulk_copy_conflicts")
            self._set_progress(0, "bulk_copy_conflicts")
            self._set_status("Copying conflicting EXIF...", "bulk_copy_conflicts")
            
            # Process each set and update progress
            success = []
            for i, s in enumerate(self.sets):
                if s.status == SetStatus.NEW and s.conflicting_exif:
                    # Filter out locked fields
                    fields_to_copy = {k: v for k, v in s.conflicting_exif.items() if k not in s.locked_fields}
                    if fields_to_copy:
                        if copy_conflicting_fields(s, fields=fields_to_copy.keys()):
                            success.append(s)
                            logger.debug(f"Copied conflicting EXIF for '{s.original.filename}' ({len(fields_to_copy)} fields, skipped {len(s.conflicting_exif) - len(fields_to_copy)} locked)")
                    else:
                        # All fields are locked for this set
                        logger.debug(f"Skipped '{s.original.filename}' - all conflicting fields are locked")
                progress_percent = int((i + 1) / len(self.sets) * 100) if self.sets else 0
                self._set_progress(progress_percent, "bulk_copy_conflicts")
                QApplication.processEvents()  # Keep UI responsive
            
            logger.info(f"Bulk copy conflicting EXIF complete. Success: {len(success)}, Failed: {len([s for s in self.sets if s.status == SetStatus.NEW and s.conflicting_exif]) - len(success)}")
            self._set_status("", "bulk_copy_conflicts_done")
            # Refresh only the modified widgets without full rescan (preserves false positive markings)
            self._refresh_widgets_for_sets(success)
            # Progress already at 100 from loop, ensure it's set
            self._set_progress(100, "bulk_copy_conflicts_done")
            QMessageBox.information(self, "Bulk complete", f"Copied conflicting EXIF on {len(success)} sets")

    def apply_glob_patterns(self):
        """Apply new glob patterns to reselect originals in all duplicate sets."""
        if not self.sets:
            QMessageBox.warning(self, "No scan results", "Please scan a directory first")
            return
        
        if not self._scanned_directory:
            QMessageBox.warning(self, "No scan directory", "Cannot apply glob patterns without a scanned directory")
            return
        
        # Parse glob patterns
        glob_text = self.glob_edit.text().strip()
        glob_patterns = []
        if glob_text:
            glob_patterns = [pattern.strip() for pattern in glob_text.split(',') if pattern.strip()]
        
        logger.info(f"Applying {len(glob_patterns)} glob pattern(s) for original reselection: {glob_patterns}")
        
        # Import reselect_originals from scanner
        from .scanner import reselect_originals
        
        # Set up progress bar
        self._set_progress_range(0, 100, "apply_glob")
        self._set_progress(0, "apply_glob")
        self._set_status("Reselecting originals...", "apply_glob")
        QApplication.processEvents()
        
        # Perform reselection (mutates duplicate sets in place)
        try:
            reselect_originals(
                sets=self.sets,
                glob_patterns=glob_patterns,
                base_dir=self._scanned_directory,
                hashes=self._hashes
            )
            
            # Rebuild UI to reflect new original selections
            self._set_progress(50, "apply_glob")
            self._set_status("Updating UI...", "apply_glob")
            QApplication.processEvents()
            
            self.update_list()
            
            self._set_progress(100, "apply_glob_done")
            self._set_status("", "apply_glob_done")
            
            logger.info(f"Glob patterns applied successfully")
            QMessageBox.information(
                self, 
                "Reselection complete", 
                f"Originals reselected using {len(glob_patterns)} pattern(s)"
            )
        except Exception as e:
            logger.exception(f"Error applying glob patterns: {e}")
            QMessageBox.critical(
                self,
                "Reselection failed",
                f"Error reselecting originals: {str(e)}"
            )
            self._set_status("", "apply_glob_error")

    def bulk_delete_duplicates(self):
        ok = QMessageBox.question(
            self,
            "Confirm bulk delete",
            "Delete all duplicates (files marked false positive will be skipped)?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ok == QMessageBox.Yes:
            logger.info(f"Starting bulk delete duplicates for {len(self.sets)} sets")
            # Set up progress bar
            self._set_progress_range(0, 100, "bulk_delete")
            self._set_progress(0, "bulk_delete")
            self._set_status("Deleting duplicates...", "bulk_delete")
            
            # Process each set and update progress
            total_deleted = 0
            for i, s in enumerate(self.sets):
                if s.status == SetStatus.NEW:
                    deleted = delete_all_duplicates(s)
                    total_deleted += deleted
                    if deleted > 0:
                        logger.debug(f"Deleted {deleted} duplicates of '{s.original.filename}'")
                progress_percent = int((i + 1) / len(self.sets) * 100) if self.sets else 0
                self._set_progress(progress_percent, "bulk_delete")
                QApplication.processEvents()  # Keep UI responsive
            
            logger.info(f"Bulk delete complete. Total deleted: {total_deleted}")
            self._set_status("", "bulk_delete_done")
            self.update_list()
            QMessageBox.information(self, "Bulk complete", f"Deleted {total_deleted} duplicates")

    def closeEvent(self, event):
        """Handle window close event - ensure threads are stopped and logs are flushed."""
        logger.info("[GUI] Application closing - cleaning up")
        
        # Signal scan cancellation and wait for graceful shutdown
        if self._cancel_event is not None:
            logger.info("[GUI] Signaling scan cancellation")
            self._cancel_event.set()
        
        # Stop scanner thread if running (with 2 second timeout for graceful shutdown)
        if self.thread and self.thread.isRunning():
            logger.debug("[GUI] Stopping scanner thread with 2s timeout")
            # Give the scan pipeline 2 seconds to respond to cancellation
            if not self.thread.wait(2000):  # Timeout in milliseconds
                logger.warning("[GUI] Scanner thread did not stop within 2s, forcing termination")
                self.thread.terminate()  # Force-kill the thread
                self.thread.wait()  # Wait for it to actually terminate
        
        # Stop thumbnail loader thread using shared cancel method
        self._cancel_thumbnail_loading()
        
        # Flush log buffer before exit
        for handler in logging.root.handlers:
            handler.flush()
        
        logger.info("[GUI] Cleanup complete, exiting")
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = DeduperMainWindow()
    win.show()
    sys.exit(app.exec())
