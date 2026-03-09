import sys
import logging
from PySide6.QtWidgets import QApplication
from . import logger  # Ensure logging is set up first
from .gui import DeduperMainWindow

logger_obj = logging.getLogger(__name__)

def main():
    logger_obj.info("=== Photo Deduper started ===")
    app = QApplication(sys.argv)
    win = DeduperMainWindow()
    win.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
