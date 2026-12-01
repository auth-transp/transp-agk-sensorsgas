import atexit
import sys
import traceback
from PyQt6.QtWidgets import QApplication
from gui_app import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")  # Good cross-platform style
    window = MainWindow()
    app.aboutToQuit.connect(window.cleanup_on_exit)
    atexit.register(window.cleanup_on_exit)

    def _excepthook(exc_type, exc_value, exc_tb):
        traceback.print_exception(exc_type, exc_value, exc_tb)
        window.cleanup_on_exit()

    sys.excepthook = _excepthook
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
