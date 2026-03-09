import logging
import logging.handlers
import os
from pathlib import Path

# Log file in workspace root
LOG_FILE = Path(__file__).resolve().parents[2] / "photo_deduper.log"

def setup_logging():
    logger = logging.getLogger()
    logger.setLevel(logging.DEBUG)

    # File handler defaults to INFO level; set to DEBUG if PHOTO_DEDUPER_DEBUG=1
    file_level = logging.DEBUG if os.environ.get("PHOTO_DEDUPER_DEBUG") == "1" else logging.INFO
    fh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=3, encoding='utf-8')
    fh.setLevel(file_level)

    # Buffer file logs to reduce IO overhead while preserving early-exit usefulness.
    # MemoryHandler flushes every 32 records or on ERROR.
    buffered_fh = logging.handlers.MemoryHandler(
        capacity=32,
        flushLevel=logging.ERROR,
        target=fh,
        flushOnClose=True
    )
    buffered_fh.setLevel(file_level)

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    # Fix Unicode encoding issues on Windows
    ch.setStream(open(1, 'w', encoding='utf-8', closefd=False))

    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh.setFormatter(fmt)
    buffered_fh.setFormatter(fmt)
    ch.setFormatter(fmt)

    logger.addHandler(buffered_fh)
    logger.addHandler(ch)

    logging.getLogger("PIL").setLevel(logging.WARNING)
    
    # Periodic flush timer: flush buffered logs every 2 seconds
    import threading
    def _periodic_flush():
        try:
            buffered_fh.flush()
        except Exception:
            pass
        t = threading.Timer(2.0, _periodic_flush)
        t.daemon = True
        t.start()
    _periodic_flush()
    
    # Print where logs are going
    print(f"Logs being written to: {LOG_FILE}")

setup_logging()
