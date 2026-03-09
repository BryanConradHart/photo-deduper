# Photo Deduper

Simple desktop GUI utility for finding duplicate photos/videos and managing metadata safely.

It provides a way to inspect photos/videos that are visually similar and have similiar filenames, reject false duplicates, copy missing or conflicting data from the duplicate files, and delete the duplicates.

**Caution:** this project is AI slop I threw together because I needed a photo deduper and I didn't want to spend a lot of effort on it. It worked for me, but test it out on a copy of a subset of your data first.

## Major Features

### Duplicate Detection Pipeline
- Recursive scan of supported files: `.jpg`, `.jpeg`, `.mp4`, `.mov`, `.avi`, `.mkv`
- Candidate grouping by filename rules:
  - exact filename match, or
  - substring match on stems when both stems are at least 10 characters
- File-size proximity filter using connected components (`<= 100 KB` by default)
- Visual filtering with combined horizontal + vertical dHash distance (threshold `6`)
- Duplicate sets are sorted so lowest-confidence sets (largest visual distance) appear first

### Original Selection + Re-selection
- Original is chosen by priority:
  1. matches any configured glob pattern (relative to scan directory)
  2. shortest filename
  3. longest full path (tie-break)
- You can change glob patterns after scanning and click **Apply** to reselect originals without rescanning files.

### EXIF / Metadata Operations
- Detects **missing** and **conflicting** EXIF fields per duplicate set
- Per-set actions:
  - **Copy missing**
  - **Copy conflicts**
  - **Delete all duplicates** (skips false positives)
- Bulk actions:
  - **Bulk copy missing**
  - **Bulk copy conflicts**
  - **Bulk delete duplicates**
- Click EXIF rows/cells in the table to lock/unlock fields so bulk/per-set copy actions skip them.

### Video Support
- Video duplicate grouping is supported for `.mp4`, `.mov`, `.avi`, `.mkv`
- Video sets are marked visually in the UI
- Duration is shown in the metadata table
- If OpenCV is available, video thumbnails and frame-based visual hash comparisons are used

### UI + Performance
- Vertical feed of duplicate sets (original left, duplicates right)
- Per-duplicate false-positive checkboxes (`FP`)
- Filter checkboxes:
  - has false-positive duplicates
  - show deleted
  - has conflicts
  - has missing EXIF
- Click thumbnails to open zoom/preview dialog with previous/next navigation
- Background thumbnail loading with cache and batched widget rendering to keep large scans responsive
- Progress bar and phase/status labels during scan, loading, and bulk operations

### Safety Guarantees
- Deletion logic only deletes duplicates (never the original)
- EXIF writes use metadata-only insertion (`piexif.insert`) to avoid JPEG re-encode
- Structural/dangerous EXIF tags are blocked from manual writes
- Bulk delete asks for confirmation
- Actions are logged to `photo_deduper.log`

## Requirements

- Python: `>=3.14,<4` (from project metadata)
- OS: Windows 10+ (Linux also works)

Core runtime libraries used by the app:
- `PySide6`
- `Pillow`
- `piexif`
- `psutil`

Video features:
- `opencv-python`
- `numpy<2`

Dev/test tools in this repo include `pytest` and `mypy`.

## Install

```bash
git clone <repository-url>
cd photo-deduper
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install piexif psutil
```

If your environment already provides `piexif` / `psutil`, the second install line can be skipped.

## Run

From the repository root:

```bash
python run.py
```

Alternative module entry point:

```bash
python -m src.photo_deduper.main
```

## Quick Usage

1. Click **Browse** and choose the root directory, and click **Scan**
2. (Optional) Set `Original priority glob(s)` and scan.
3. Review sets in the feed (confidence/video/false-positive indicators).
4. Lock any fields you do not want overwritten.
5. Use per-set or bulk copy operations for missing/conflicting EXIF.
6. Mark false positives with `FP` checkboxes.
7. Delete duplicates per set or in bulk (with confirmation).

## Known Limitations

- EXIF write support is currently for JPEG workflows (`.jpg`, `.jpeg`).
- Conflicting-field disagreement across multiple duplicates is not surfaced as a separate conflict-resolution workflow yet.
- The UI supports per-set copy actions (`Copy missing`, `Copy conflicts`) and field locking, but not a dedicated one-click-per-cell copy action.
- Runtime state (locks, false-positive marks, deleted-set visibility state) is in-memory only and is not persisted across app restarts.
- Video handling is focused on duplicate detection/review (thumbnail + duration), not video metadata editing.
- No built-in undo/redo stack is currently exposed in the GUI.

## Develop

Useful commands:

```bash
# Run non-GUI tests
python -m pytest tests/ --ignore=tests/test_gui.py -v

# Run GUI tests (requires Qt-capable environment)
python -m pytest tests/test_gui.py -v

# Type checks
python -m mypy src
python -m pyright
```

Key code areas:
- `src/photo_deduper/gui.py` - Qt UI and user actions
- `src/photo_deduper/scanner.py` - scan pipeline, grouping, visual filtering, finalization
- `src/photo_deduper/actions.py` - copy/delete operations
- `src/photo_deduper/exif_utils.py` - EXIF read/write safety logic
- `src/photo_deduper/pipeline.py` - pass orchestration and progress mapping

Logs:
- Runtime logs go to `photo_deduper.log` in the repository root.
- Set `PHOTO_DEDUPER_DEBUG=1` for debug-level file logging.
