import sys
import threading
import time

import keyboard
import mss
import mss.tools
from PyQt6 import QtCore, QtGui, QtWidgets


HOTKEY = "ctrl+shift+space"
OUTPUT_FILE = "debug_temp.png"


class HotkeyBridge(QtCore.QObject):
    show_requested = QtCore.pyqtSignal()


class Dimmer(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._opacity = 0.35

    def set_opacity(self, value: float) -> None:
        self._opacity = max(0.0, min(1.0, float(value)))
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        color = QtGui.QColor(0, 0, 0)
        color.setAlphaF(self._opacity)
        painter.fillRect(self.rect(), color)


class Spotlight(QtWidgets.QWidget):
    def __init__(self, dimmer: Dimmer) -> None:
        super().__init__()
        self.dimmer = dimmer

        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._build_ui()
        self._capture_lock = threading.Lock()

    def _build_ui(self) -> None:
        self.setFixedHeight(64)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)

        container = QtWidgets.QFrame()
        container.setObjectName("container")
        container.setFixedHeight(48)

        row = QtWidgets.QHBoxLayout(container)
        row.setContentsMargins(16, 8, 16, 8)
        row.setSpacing(10)

        icon = QtWidgets.QLabel("⌕")
        icon.setObjectName("icon")
        icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignHCenter)
        icon.setFixedWidth(18)

        self.input = QtWidgets.QLineEdit()
        self.input.setObjectName("input")
        self.input.setPlaceholderText("问我：解释这个错误 / 这是什么界面 / 下一步怎么做…")
        self.input.returnPressed.connect(self._on_enter)

        row.addWidget(icon)
        row.addWidget(self.input, 1)
        root.addWidget(container)

        shadow = QtWidgets.QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(30)
        shadow.setOffset(0, 10)
        shadow.setColor(QtGui.QColor(0, 0, 0, 160))
        container.setGraphicsEffect(shadow)

        self.setStyleSheet(
            """
            QWidget {
                font-family: "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif;
            }
            QFrame#container {
                background: rgba(20, 20, 22, 230);
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 14px;
            }
            QLabel#icon {
                color: rgba(255, 255, 255, 200);
                font-size: 16px;
            }
            QLineEdit#input {
                background: transparent;
                border: none;
                color: rgba(255, 255, 255, 230);
                font-size: 14px;
                selection-background-color: rgba(90, 160, 255, 120);
            }
            QLineEdit#input:focus {
                outline: none;
            }
            """
        )

    def _center(self) -> None:
        screen = QtGui.QGuiApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        w = min(900, int(geo.width() * 0.70))
        self.setFixedWidth(w)
        x = geo.x() + (geo.width() - w) // 2
        y = geo.y() + int(geo.height() * 0.18)
        self.move(x, y)

    def show_and_focus(self) -> None:
        screen = QtGui.QGuiApplication.primaryScreen()
        if screen:
            self.dimmer.setGeometry(screen.geometry())
            self.dimmer.show()

        self._center()
        self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus()

    def hide_overlay(self) -> None:
        self.hide()
        self.dimmer.hide()
        self.input.clear()

    def _on_enter(self) -> None:
        # Step 2 only: placeholder behavior, but we keep screenshot capture from Step 1
        # so you can immediately verify "UI + capture" wiring.
        prompt = self.input.text().strip()
        if not prompt:
            return
        self._capture_main_monitor()
        self.hide_overlay()

    def _capture_main_monitor(self) -> None:
        if not self._capture_lock.acquire(blocking=False):
            return
        try:
            with mss.mss() as sct:
                monitor = sct.monitors[1]
                screenshot = sct.grab(monitor)
                mss.tools.to_png(screenshot.rgb, screenshot.size, output=OUTPUT_FILE)
            print("Captured!", flush=True)
        except Exception as exc:
            print(f"Capture failed: {exc}", flush=True)
        finally:
            self._capture_lock.release()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.hide_overlay()
            event.accept()
            return
        super().keyPressEvent(event)


def _start_hotkey_thread(bridge: HotkeyBridge) -> None:
    def _on_hotkey() -> None:
        bridge.show_requested.emit()

    keyboard.add_hotkey(HOTKEY, _on_hotkey)
    while True:
        time.sleep(1)


def main() -> None:
    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    bridge = HotkeyBridge()
    dimmer = Dimmer()
    ui = Spotlight(dimmer=dimmer)

    bridge.show_requested.connect(ui.show_and_focus)

    t = threading.Thread(target=_start_hotkey_thread, args=(bridge,), daemon=True)
    t.start()

    print(f"Listening for hotkey: {HOTKEY}", flush=True)
    print("Hotkey shows the overlay. Esc hides it. Ctrl+C in console exits.", flush=True)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
