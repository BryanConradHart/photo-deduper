# Photo-deduper
This is a project to create a simple application that helps find when a directory contains duplicate photos and videos, and then delete the duplicates while making sure none of the EXIF metadata is lost.

This is a simple utility, meant to run locally on a user's computer.

## User Expierence
1. There must be a GUI.
2. The user is able to select the parent directory containing all the files to be scanned.
3. Duplicate photos/videos
    1. A file is considered a duplicate if
        1. There exists another file with the same filename, or with a filename that is a substring of this file
            1. the filenames are at least 10 characters long
        2. the files file-sizes are within 100kb of eachother
    2. A file is considered the original by this priority order:
        1. If original-priority glob patterns are provided, files matching any pattern are prioritized.
        2. Otherwise, or after glob tie, choose the shortest filename of the candidates.
        3. Ties are broken by selecting the longest filepath.
        4. The original file will have the shortest filename with the longest filepath.
    3. display the original photo, with all duplicates to the right of it, so that the user can confirm that they are infact duplicates.
        1. Video sets should be clearly marked, and duration metadata should be visible for videos.
    4. The duplicates may be in anywhere in the directory structure under the selected directory. Do not make assumptions about where dulpicate photos will be relative to eachother.
    5. for each duplicate candidate, provide way to mark it as a false-positives, so that no action is taken against it.
    6. for each original, provide a button to delete all the duplictes of that original.
        1. skip duplicates that are marked as false-positives
    7. provide a button to bulk delete all duplicates
3. Missing EXIF metadata (photos)
    1. A set of duplicates is considered to be missing EXIF metadata if any of its duplicates have EXIF fields set that are not set in the original photo.
    2. below each original photo, show which EXIF fields are missing, and below each duplicate photo show the value of the that field.
    3. for each field on each duplicate, clicking the field value will copy that value to the same field on the original photo.
    4. for each original photo, provide a button to copy all missing EXIF fields from the duplicates to the original photo.
        1. disable this button if any two duplicates have differing non-null values for a given field.
        2. locked fields must be skipped by copy operations.
    5. provide a button to copy all missing EXIF data from the duplicate photos to the original photos.
        1. if any two duplicates of the same original have differing non-null values, warn the user of this before performing the action, and skip those photos.
        2. locked fields must be skipped by bulk copy operations.
4. Conflicting EXIF metadata (photos)
    1. A set of duplicates is considered to have conflicting EXIF metadata if any duplicate photo has an EXIF field set to a value that is different than the value of the EXIF field on its original.
        1. null values on duplicate photos are ignored.
    2. below each original photo, show which EXIF fields are conflicting, and below each duplicate photo show the value of that field.
    3. for each field on each duplicate, clicking the field value will copy that value to the same field on the original photo.
    4. for each original photo, provide a button to copy all conflicting EXIF fields from the duplicates to the original photo.
        1. disable this button if any two duplicates have differing non-null values for a given field.
        2. locked fields must be skipped by copy operations.
    5. provide a button to copy all conflicting EXIF data from the duplicate photos to the original photos.
        1. if any two duplicates of the same original have differing non-null values, warn the user of this before performing the action, and skip those photos.
        2. locked fields must be skipped by bulk copy operations.
5. The UI and layout must made in such a way that the user can quickly visually scan over the photos and identify which ones they want to take action on.
    1. Show a vertical feed of duplicate sets.
    2. Duplicate sets have the original photo on the left, and all of its duplicates laid out to the right of it
    3. All missing and conflicting EXIF fields are shown in a table under each photo
        1. each row should be for a single field
        2. each column should be for a single photo in the duplicate set
        3. the column headers should be the photo itself
        4. each cell should be split into field name and field value
        5. it should be easy to identify which fields on the original have been overwritten
    4. allow the viewing of many duplicate sets at once
    5. navigate the duplicate sets by scrolling up an down
    6. show duplicate-set confidence (based on visual-hash distance) and prioritize lower-confidence sets first for manual review.
    7. there may be thousands of photos, and this should not harm performance
        1. scrolling should still be quick and fluid
        2. use batched widget creation, background thumbnail loading, and thumbnail caching to keep scrolling responsive.
6. all bulk actions should ask for confirmation before executing.
7. All actions that the user takes on the images should result in feedback that clearly shows the action is taken and the new state.
    1. Visual markers to distinguish EXIF fields on the original that have been overwritten
    2. Visual markers to distinguish duplicate sets that have been flagged as false-positives
    3. Visual markers to distinguish duplicates that have been deleted
8. Provide filters for the user to narrow down the photos they're working on
    1. include/exclude sets that are marked as false-positive
    2. include/exclude sets where the duplicates were deleted
    3. include/exclude sets that have missing EXIF data
    4. include/exclude sets that have conflicting EXIF fields
9. progress indicators for loading, and bulk operations.
    1. show an animataed intermediate progress bar while the work is being calculated
    2. show actual progess in the progress bar while the work is being performed
    3. scanning should report phase-level progress (discovering, matching/grouping, comparing images, EXIF loading, finalizing).
10. Expected user behavior
    1. Select the directory
    2. Wait for duplciates to load
    3. Optionally apply updated glob patterns after scan to reselect originals without rescanning.
    4. View all duplicates with missing EXIF metadata and inspect it for mistakes
    5. Bulk copy missing metadata
    6. View all duplicates with conflicting EXIF metadata and inspect it for mistakes
    7. Overwrite conflicting EXIF metadata one set at a time
    8. View all duplicates looking for mistakes
    9. Flag false positives
    10. Bulk delete all duplicates

## Coding guidelines
1. Choice of programming language is not important, as long as it is a popular language.
2. Use best practices appropriate for the selected language.
3. Emphasize simplicity in the project.
4. Rely on frameworks only when necessary to provide significant reduction in complexity.
5. All code shuold be clear and easy to read.
6. Unit-tests should be clear, and self-documenting.

## Technical guidance
1. No need for a database, this is all done in memory and then written directly to the file system
2. No need to persist anything between sessions
3. Log all actions to a file, or to console.
    1. Actions that result in errors should also a useful error message and a stacktrace
    2. Rotating file logs and detailed performance/action logs are preferred for long-running scans.
4. Errors should be presented to the user with a useful error message, and recovery steps if the error is recoverable.
5. Support for `jpg` is required
    1. Support for video (`.mp4`, `.mov`, `.avi`, `.mkv`) is nice to have.
6. Make use of multithreading
    1. Scanning and thumbnail loading should run in background threads, and cancellation/cleanup should be handled on shutdown.
7. Make use of GPU if it does not add significant complexity
8. This will be executed on a Windows 10 computer, but making it linux compatible would be good.
9. If an error is encountered, continue, and then report the list of errors to the user in a way that they can understand and act on. 
    1. Error details for debugging should be logged.
10. Avoid complex frameworks.
11. EXIF writes should be metadata-only (`piexif.insert`) and must avoid JPEG re-encoding.
12. Block structural/dangerous EXIF tags from manual writes to avoid metadata corruption.

## Nice-to-have
For each of the following features, implement it as long as it doesn't add significant complexity.
1. Provide the ability to undo and re-do.
    1. Does not need to persist between executions, unless it is trivial to implement.
2. Support for more formats than `jpg`
