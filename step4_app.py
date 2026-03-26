import os
import ctypes
import shutil
import sys
import threading
import time

import keyboard
import mss
import mss.tools
from PyQt6 import QtCore, QtGui, QtWidgets

from provider_router import ProviderRouter
from memory_manager import MemoryManager
from capture.capture_service import CaptureService, Rect


HOTKEY = "ctrl+shift+space"
OUTPUT_FILE = "debug_temp.png"
OPENAI_BASE_URL_DEFAULT = "https://api.openai.com/v1"
DEEPSEEK_BASE_URL_DEFAULT = "https://api.deepseek.com/v1"


class ClickableLabel(QtWidgets.QLabel):
    """Clickable QLabel for UI affordances (e.g. the small magnifier)."""

    clicked = QtCore.pyqtSignal()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class HotkeyBridge(QtCore.QObject):
    show_requested = QtCore.pyqtSignal()
    quit_requested = QtCore.pyqtSignal()


class KimiBridge(QtCore.QObject):
    """Thread-safe: emit from worker thread, slots run on GUI thread."""

    finished = QtCore.pyqtSignal(int, str)  # request_id, text
    failed = QtCore.pyqtSignal(int, str)  # request_id, message


class Dimmer(QtWidgets.QWidget):
    """全屏变暗层。点击暗区 = 取消（与点对话框外一致，避免焦点丢失后 Esc 无效）。"""

    # pass global mouse position so caller can verify whether it is really outside the panel
    clicked_dark = QtCore.pyqtSignal(int, int)  # globalX, globalY
    selection_done = QtCore.pyqtSignal(int, int, int, int)  # left, top, width, height

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # 不使用 WA_ShowWithoutActivating：否则点击暗区后焦点状态容易错乱
        self._opacity = 0.35
        self._select_mode = False
        self._selecting = False
        self._sel_start = QtCore.QPoint(0, 0)
        self._sel_end = QtCore.QPoint(0, 0)

    def _logical_to_physical(self, x: int, y: int) -> QtCore.QPoint:
        """
        Convert Qt logical coordinates to physical pixels for MSS.

        On Windows with display scaling (DPI != 100%), Qt's coordinates are in
        device-independent pixels, while `mss` expects physical pixels.
        """
        pt = QtCore.QPoint(x, y)
        screen = QtGui.QGuiApplication.screenAt(pt)
        dpr = float(screen.devicePixelRatio()) if screen else 1.0
        return QtCore.QPoint(int(x * dpr), int(y * dpr))

    def set_select_mode(self, enabled: bool) -> None:
        self._select_mode = bool(enabled)
        self._selecting = False
        self._sel_start = QtCore.QPoint(0, 0)
        self._sel_end = QtCore.QPoint(0, 0)
        self.update()

    def set_opacity(self, value: float) -> None:
        self._opacity = max(0.0, min(1.0, float(value)))
        self.update()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._select_mode:
            self._selecting = True
            # globalPosition is float; cast to int screen coords.
            gp = event.globalPosition()
            self._sel_start = QtCore.QPoint(int(gp.x()), int(gp.y()))
            self._sel_end = QtCore.QPoint(int(gp.x()), int(gp.y()))
            event.accept()
            return

        gp = event.globalPosition()
        self.clicked_dark.emit(int(gp.x()), int(gp.y()))
        event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._select_mode and self._selecting:
            gp = event.globalPosition()
            self._sel_end = QtCore.QPoint(int(gp.x()), int(gp.y()))
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._select_mode and self._selecting:
            gp = event.globalPosition()
            self._sel_end = QtCore.QPoint(int(gp.x()), int(gp.y()))
            self._selecting = False

            # Keep _sel_start/_sel_end in Qt logical coords for drawing,
            # but convert to physical pixels for MSS cropping.
            x1, y1 = self._sel_start.x(), self._sel_start.y()
            x2, y2 = self._sel_end.x(), self._sel_end.y()
            p1 = self._logical_to_physical(x1, y1)
            p2 = self._logical_to_physical(x2, y2)
            left = min(p1.x(), p2.x())
            top = min(p1.y(), p2.y())
            w = abs(p2.x() - p1.x())
            h = abs(p2.y() - p1.y())

            self.selection_done.emit(left, top, w, h)
            event.accept()
            return

        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        color = QtGui.QColor(0, 0, 0)
        color.setAlphaF(self._opacity)
        painter.fillRect(self.rect(), color)

        if self._select_mode and self._selecting:
            # Convert global coords to dimmer local coords.
            p1 = self.mapFromGlobal(self._sel_start)
            p2 = self.mapFromGlobal(self._sel_end)
            x1, y1 = p1.x(), p1.y()
            x2, y2 = p2.x(), p2.y()
            left = min(x1, x2)
            top = min(y1, y2)
            w = abs(x2 - x1)
            h = abs(y2 - y1)
            if w > 2 and h > 2:
                pen = QtGui.QPen(QtGui.QColor(90, 160, 255, 200))
                pen.setWidth(2)
                painter.setPen(pen)
                painter.drawRect(QtCore.QRect(left, top, w, h))


class AxisResizeHandle(QtWidgets.QWidget):
    """
    Frameless window resize handle that can adjust only one axis.
    """

    def __init__(self, parent: QtWidgets.QWidget, axis: str, cursor: QtCore.Qt.CursorShape) -> None:
        super().__init__(parent)
        self._axis = axis  # "width" or "height"
        self.setCursor(QtGui.QCursor(cursor))
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        # Small + subtle grip area (avoid covering scrollbars/content).
        self.setFixedSize(18, 18)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._dragging = False
        self._start_global = QtCore.QPoint(0, 0)
        self._start_size = QtCore.QSize(0, 0)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            return
        self._dragging = True
        self._start_global = event.globalPosition().toPoint()
        self._start_size = self.parentWidget().size()  # type: ignore[union-attr]
        # Treat resize as user interaction so we stop forced centering.
        try:
            self.parentWidget()._user_moved = True  # type: ignore[attr-defined]
            self.parentWidget()._should_center_on_show = False  # type: ignore[attr-defined]
        except Exception:
            pass
        event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if not self._dragging:
            return
        p = self.parentWidget()
        if not p:
            return

        gp = event.globalPosition().toPoint()
        dx = gp.x() - self._start_global.x()
        dy = gp.y() - self._start_global.y()

        if self._axis == "width":
            new_w = self._start_size.width() + dx
            new_w = max(p.minimumWidth(), min(p.maximumWidth(), new_w))
            p.resize(new_w, p.height())
        else:
            new_h = self._start_size.height() + dy
            new_h = max(p.minimumHeight(), min(p.maximumHeight(), new_h))
            p.resize(p.width(), new_h)

        event.accept()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._dragging = False
        event.accept()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

        # Draw direction-specific bars (subtle, avoid covering content).
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(90, 160, 255, 180))
        if self._axis == "width":
            # horizontal bars -> adjust width
            y1 = self.height() // 2 - 3
            painter.drawRect(4, y1, self.width() - 8, 2)
            painter.drawRect(4, y1 + 5, self.width() - 8, 2)
        else:
            # vertical bars -> adjust height
            x1 = self.width() // 2 - 3
            painter.drawRect(x1, 4, 2, self.height() - 8)
            painter.drawRect(x1 + 5, 4, 2, self.height() - 8)


class SpotlightApp(QtWidgets.QWidget):
    def __init__(self, dimmer: Dimmer) -> None:
        super().__init__()
        self.dimmer = dimmer
        self._capture_lock = threading.Lock()
        self._busy = False
        self._request_id = 0
        self._router = ProviderRouter()
        self._memory = MemoryManager()
        self._pending_prompt = ""
        self._capture_service = CaptureService()
        self._selection_rect: Rect | None = None
        self._collapsed = False
        self._should_center_on_show = True  # 是否在 show_and_focus 时回到居中位置
        # If we collapsed to the floating ball and then expand by clicking it,
        # compensate the +16/+16 root_layout margins change to avoid visual offset.
        self._expand_from_ball = False
        # When collapsing via an internal click (e.g. the small icon), Qt may still
        # deliver mouseReleaseEvent afterwards and trigger "click-to-expand".
        # Suppress that one specific release expansion.
        self._suppress_next_release_expand = False
        # Remember the last expanded window size so collapsing/restoring doesn't
        # snap back to a default width/height.
        self._last_expanded_size: QtCore.QSize | None = None
        # When re-expanding from the floating ball with a restored explicit size,
        # avoid _apply_collapsed_state() calling adjustSize() which can override it.
        self._restoring_expanded_size = False
        # Keep a reference so the preview dialog won't be GC'ed immediately.
        self._preview_dlg: QtWidgets.QDialog | None = None
        # Store confirmed api overrides per provider (must click "确认" to enable sending).
        self._confirmed_api_overrides: dict[str, dict[str, str]] = {}
        # Suppress immediate re-toggle caused by popup/button click event overlap.
        self._suppress_next_api_toggle = False
        self._dragging = False
        self._drag_offset = QtCore.QPoint(0, 0)
        self._drag_moved = False
        self._ball_size = 44
        self._output_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), OUTPUT_FILE)
        self._blank_image_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blank.png")
        self._delete_after_timer = None
        self._pending_image_ready = False
        self._waiting_for_custom_selection = False
        self._user_moved = False
        self._result_font_pt = 12
        self._has_answer = False

        self.dimmer.selection_done.connect(self._on_selection_done)

        self.kimi_bridge = KimiBridge()
        self.kimi_bridge.finished.connect(self._on_kimi_finished)
        self.kimi_bridge.failed.connect(self._on_kimi_failed)

        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self.dimmer.clicked_dark.connect(self._on_outside_clicked)

        self._build_ui()

        self._last_preview_pixmap: QtGui.QPixmap | None = None

    def _update_preview(self, image_path: str) -> None:
        try:
            if not os.path.exists(image_path):
                return
            pix = QtGui.QPixmap(image_path)
            if pix.isNull():
                return
            pix.setDevicePixelRatio(1.0)
            self._last_preview_pixmap = pix
            scaled = pix.scaled(
                self.preview_label.size(),
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                # 使用更高质量缩放，缩略图清晰度更好
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            self.preview_label.setPixmap(scaled)
        except Exception:
            pass

    def _clear_preview(self) -> None:
        try:
            self.preview_label.setPixmap(QtGui.QPixmap())
            self.preview_label.setText("未截屏预览")
            self._last_preview_pixmap = None
        except Exception:
            pass

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if (
            hasattr(self, "preview_label")
            and obj is self.preview_label
            and event.type() == QtCore.QEvent.Type.MouseButtonPress
        ):
            self._show_large_preview_dialog()
            return True
        # If the click lands on the toggle button area while the popup is visible
        # (popup may capture the click), close the popup.
        if (
            obj is getattr(self, "_api_group_box", None)
            and event.type() == QtCore.QEvent.Type.MouseButtonPress
        ):
            try:
                gp = event.globalPosition().toPoint()
                pt_in_btn = self.api_toggle_btn.mapFromGlobal(gp)
                if self.api_toggle_btn.rect().contains(pt_in_btn):
                    self._api_group_box.hide()
                    self.api_toggle_btn.setText("API ▸")
                    # The same click may also reach the button "clicked" signal,
                    # causing immediate re-open. Suppress next toggle.
                    self._suppress_next_api_toggle = True
                    return True
            except Exception:
                pass
        return super().eventFilter(obj, event)

    def _show_large_preview_dialog(self) -> None:
        # Use last cached pixmap first (works even if file is deleted shortly after).
        pix = self._last_preview_pixmap
        if pix is None:
            if os.path.exists(self._output_path):
                pix = QtGui.QPixmap(self._output_path)
        if pix is None or pix.isNull():
            try:
                if hasattr(self, "status_label"):
                    self.status_label.setText("没有可预览的图片：请先点“截屏”，或勾选“附带当前截图”。")
            except Exception:
                pass
            return

        # Create as top-level dialog (not embedded in the panel), but keep a reference;
        # otherwise it may get garbage-collected immediately and never appear.
        dlg = QtWidgets.QDialog(None)
        dlg.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Dialog
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        dlg.setModal(False)
        self._preview_dlg = dlg
        dlg.destroyed.connect(lambda _=None: setattr(self, "_preview_dlg", None))

        # Center dialog in full virtual screen, not fullscreen.
        # Use Qt's geometry (logical coords) to avoid WinAPI+per-monitor DPI mismatch.
        try:
            app = QtWidgets.QApplication.instance()
            screens = app.screens() if app else []
            virtual_rect = QtCore.QRect()
            for s in screens:
                g = s.geometry()
                virtual_rect = g if virtual_rect.isNull() else virtual_rect.united(g)

            if virtual_rect.isNull():
                virtual_rect = QtGui.QGuiApplication.primaryScreen().availableGeometry()  # type: ignore[assignment]

            # Smaller preview window for compact UX.
            dlg_w = min(950, virtual_rect.width() - 40) if virtual_rect.width() > 80 else 900
            dlg_h = min(680, virtual_rect.height() - 40) if virtual_rect.height() > 80 else 620
            dlg_w = max(520, dlg_w)
            dlg_h = max(360, dlg_h)

            x = virtual_rect.x() + (virtual_rect.width() - dlg_w) // 2
            y = virtual_rect.y() + (virtual_rect.height() - dlg_h) // 2
            dlg.setGeometry(x, y, dlg_w, dlg_h)
            dlg.setFixedSize(dlg_w, dlg_h)  # prevent layout from changing dialog size/position
        except Exception:
            dlg.setFixedSize(900, 620)

        root = QtWidgets.QVBoxLayout(dlg)
        root.setContentsMargins(8, 8, 8, 8)

        # Top bar with always-visible close button.
        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 6)
        top.addStretch(1)
        btn_close = QtWidgets.QPushButton("×")
        btn_close.setFixedSize(30, 26)
        btn_close.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        btn_close.clicked.connect(dlg.close)
        top.addWidget(btn_close)
        root.addLayout(top)

        # Zoomable image view.
        class ZoomView(QtWidgets.QGraphicsView):
            def __init__(self) -> None:
                super().__init__()
                self.setBackgroundBrush(QtGui.QColor(0, 0, 0, 120))
                self.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
                self.setTransformationAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
                self.setResizeAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
                self.setDragMode(QtWidgets.QGraphicsView.DragMode.ScrollHandDrag)

            def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
                # Ctrl+wheel for zoom? We'll zoom always for simplicity.
                delta = event.angleDelta().y()
                factor = 1.18 if delta > 0 else 1 / 1.18
                # Clamp zoom to a reasonable range.
                cur = self.transform().m11()
                new_scale = cur * factor
                if new_scale < 0.15:
                    factor = 0.15 / cur
                elif new_scale > 8.0:
                    factor = 8.0 / cur
                self.scale(factor, factor)
                event.accept()

        view = ZoomView()
        scene = QtWidgets.QGraphicsScene(view)
        item = QtWidgets.QGraphicsPixmapItem(pix)
        scene.addItem(item)
        view.setScene(scene)
        view.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding)
        # Initial: fit without upscaling.
        view.resetTransform()
        view.fitInView(item, QtCore.Qt.AspectRatioMode.KeepAspectRatio)
        # fitInView may upscale; clamp scale to <= 1.0 by resetting then applying own scale.
        try:
            viewport = view.viewport().size()
            rect = item.boundingRect()
            if rect.width() > 0 and rect.height() > 0 and viewport.width() > 0 and viewport.height() > 0:
                scale_w = viewport.width() / rect.width()
                scale_h = viewport.height() / rect.height()
                scale = min(scale_w, scale_h, 1.0)
                view.resetTransform()
                view.scale(scale, scale)
                view.centerOn(item)
        except Exception:
            pass
        root.addWidget(view, 1)

        dlg.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _build_ui(self) -> None:
        self.root_layout = QtWidgets.QVBoxLayout(self)
        # More compact UI density.
        self.root_layout.setContentsMargins(12, 12, 12, 12)
        self.root_layout.setSpacing(10)

        # Search bar row
        container = QtWidgets.QFrame()
        container.setObjectName("container")
        container.setFixedHeight(44)

        row = QtWidgets.QHBoxLayout(container)
        row.setContentsMargins(12, 6, 12, 6)
        row.setSpacing(8)

        icon = ClickableLabel("⌕")
        icon.setObjectName("icon")
        icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignHCenter)
        icon.setFixedWidth(18)
        icon.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        icon.clicked.connect(lambda: self.collapse_to_ball(suppress_next_release_expand=True))

        self.input = QtWidgets.QLineEdit()
        self.input.setObjectName("input")
        self.input.setPlaceholderText("问我：解释这个错误 / 这是什么界面 / 下一步怎么做…")
        self.input.returnPressed.connect(self._on_enter)

        self.btn_close = QtWidgets.QPushButton("×")
        self.btn_close.setObjectName("closeBtn")
        self.btn_close.setFixedSize(32, 32)
        self.btn_close.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.btn_close.setToolTip("关闭")
        # "×" fully closes (hides) the overlay; when collapsed a separate close
        # button is shown next to the floating ball.
        self.btn_close.clicked.connect(self.hide_overlay)

        # Collapse to floating ball (next to "×").
        self.btn_collapse = QtWidgets.QPushButton("收起")
        self.btn_collapse.setObjectName("collapseBtn")
        self.btn_collapse.setFixedHeight(26)
        self.btn_collapse.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.btn_collapse.setToolTip("收起到悬浮球（可拖动；下次点击悬浮球展开）")
        self.btn_collapse.clicked.connect(lambda: self.collapse_to_ball(suppress_next_release_expand=True))

        row.addWidget(icon)
        row.addWidget(self.input, 1)
        row.addWidget(self.btn_collapse, 0)
        row.addWidget(self.btn_close)
        self.search_container = container
        self.root_layout.addWidget(container)

        # Collapsed floating ball (click to expand; drag to move) + close button.
        self.ball_label = QtWidgets.QLabel("⌕")
        self.ball_label.setObjectName("ballLabel")
        self.ball_label.setFixedSize(self._ball_size, self._ball_size)
        self.ball_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        # Let mouse events pass through so parent widget can handle drag-to-move.
        self.ball_label.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.ball_close_btn = QtWidgets.QPushButton("×")
        self.ball_close_btn.setObjectName("ballCloseBtn")
        self.ball_close_btn.setFixedSize(28, 28)
        self.ball_close_btn.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.ball_close_btn.setToolTip("关闭悬浮球")
        self.ball_close_btn.clicked.connect(self.hide_overlay)

        self.ball_row_widget = QtWidgets.QWidget()
        ball_row_layout = QtWidgets.QHBoxLayout(self.ball_row_widget)
        ball_row_layout.setContentsMargins(0, 0, 0, 0)
        ball_row_layout.setSpacing(10)
        ball_row_layout.addWidget(self.ball_label, 0, QtCore.Qt.AlignmentFlag.AlignCenter)
        ball_row_layout.addWidget(self.ball_close_btn, 0, QtCore.Qt.AlignmentFlag.AlignCenter)

        self.ball_row_widget.hide()
        self.root_layout.addWidget(self.ball_row_widget, alignment=QtCore.Qt.AlignmentFlag.AlignHCenter)

        shadow = QtWidgets.QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(30)
        shadow.setOffset(0, 10)
        shadow.setColor(QtGui.QColor(0, 0, 0, 160))
        container.setGraphicsEffect(shadow)

        # Result panel
        result_frame = QtWidgets.QFrame()
        result_frame.setObjectName("resultFrame")
        result_layout = QtWidgets.QVBoxLayout(result_frame)
        result_layout.setContentsMargins(10, 10, 10, 10)

        # Provider + model selection
        provider_row = QtWidgets.QHBoxLayout()
        provider_row.setContentsMargins(0, 0, 0, 4)
        provider_row.setSpacing(8)

        provider_label = QtWidgets.QLabel("API")
        provider_label.setStyleSheet("color: rgba(240,240,245,220); font-size: 11pt;")

        self.provider_combo = QtWidgets.QComboBox()
        self.provider_combo.setObjectName("providerCombo")
        self.provider_combo.addItem("Kimi", "kimi")
        self.provider_combo.addItem("OpenAI", "openai_compatible")
        self.provider_combo.addItem("DeepSeek（OpenAI兼容）", "deepseek")

        model_label = QtWidgets.QLabel("Model")
        model_label.setStyleSheet("color: rgba(240,240,245,220); font-size: 11pt;")

        self.model_edit = QtWidgets.QLineEdit()
        self.model_edit.setObjectName("modelEdit")
        self.model_edit.setPlaceholderText("如 kimi-k2.5 / gpt-4o-mini")
        self.model_edit.setText("kimi-k2.5")
        self.model_edit.setFixedHeight(26)

        self.provider_combo.currentIndexChanged.connect(lambda _: self._on_provider_changed())

        provider_row.addWidget(provider_label)
        provider_row.addWidget(self.provider_combo)
        provider_row.addWidget(model_label)
        provider_row.addWidget(self.model_edit, 1)

        # Capture source selection
        capture_row = QtWidgets.QHBoxLayout()
        capture_row.setContentsMargins(0, 0, 0, 4)
        capture_row.setSpacing(8)
        capture_label = QtWidgets.QLabel("截图")
        capture_label.setStyleSheet("color: rgba(240,240,245,220); font-size: 11pt;")

        self.capture_combo = QtWidgets.QComboBox()
        self.capture_combo.setObjectName("captureCombo")
        self.capture_combo.addItem("主屏", "main_monitor")
        self.capture_combo.addItem("框选(自定义)", "custom_rect")

        self.btn_capture_now = QtWidgets.QPushButton("截屏")
        self.btn_capture_now.setObjectName("captureNowBtn")
        self.btn_capture_now.setFixedHeight(26)
        self.btn_capture_now.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.btn_capture_now.clicked.connect(self._on_capture_now)

        capture_row.addWidget(capture_label)
        capture_row.addWidget(self.capture_combo, 1)
        capture_row.addWidget(self.btn_capture_now, 0)

        self.capture_combo.currentIndexChanged.connect(lambda _: self._on_capture_source_changed())
        self._on_capture_source_changed()

        # Put provider/model row above capture/meta/preview, so widgets don't overlap.
        result_layout.addLayout(provider_row)

        # Advanced API keys (collapsible). Place this block right under
        # the provider/model row, so it matches the UI expectation.
        # Inline dropdown-style API input (click to expand/collapse).
        self.api_toggle_btn = QtWidgets.QToolButton()
        self.api_toggle_btn.setObjectName("apiToggleBtn")
        self.api_toggle_btn.setText("API ▸")
        self.api_toggle_btn.setFixedHeight(26)
        self.api_toggle_btn.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.api_toggle_btn.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.api_toggle_btn.setAutoRaise(True)
        result_layout.addWidget(self.api_toggle_btn, alignment=QtCore.Qt.AlignmentFlag.AlignLeft)

        # API popup panel: floats above the dialog (like a dropdown).
        # Important: set parent to this window and add WindowStaysOnTopHint,
        # otherwise it may appear under the dimmer/topmost overlays.
        self._api_group_box = QtWidgets.QGroupBox("", self)
        self._api_group_box.setWindowFlags(
            QtCore.Qt.WindowType.Popup
            | QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self._api_group_box.setObjectName("apiGroupBox")
        self._api_group_box.setVisible(False)
        self._api_group_box.setStyleSheet(
            "QGroupBox#apiGroupBox {"
            "  border: 1px solid rgba(255,255,255,18);"
            "  border-radius: 10px;"
            "  background: rgba(255, 255, 255, 6);"
            "}"
        )
        self._api_group_box.installEventFilter(self)

        api_group_layout = QtWidgets.QVBoxLayout(self._api_group_box)
        api_group_layout.setContentsMargins(12, 10, 12, 10)
        api_group_layout.setSpacing(8)

        # Kimi
        kimi_row = QtWidgets.QHBoxLayout()
        kimi_label = QtWidgets.QLabel("KIMI_API_KEY")
        kimi_label.setStyleSheet("color: rgba(240,240,245,220); font-size: 11pt;")
        self.kimi_api_key_edit = QtWidgets.QLineEdit()
        self.kimi_api_key_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.kimi_api_key_edit.setPlaceholderText("必填：KIMI_API_KEY")
        kimi_row.addWidget(kimi_label)
        kimi_row.addWidget(self.kimi_api_key_edit, 1)
        api_group_layout.addLayout(kimi_row)

        # OpenAI-compatible api key row
        self.openai_api_row_widget = QtWidgets.QWidget()
        openai_key_row = QtWidgets.QHBoxLayout(self.openai_api_row_widget)
        openai_key_row.setContentsMargins(0, 0, 0, 0)
        openai_key_row.setSpacing(10)
        openai_key_label = QtWidgets.QLabel("OPENAI_API_KEY")
        openai_key_label.setStyleSheet("color: rgba(240,240,245,220); font-size: 11pt;")
        self.openai_api_key_edit = QtWidgets.QLineEdit()
        self.openai_api_key_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.openai_api_key_edit.setPlaceholderText("必填：OPENAI_API_KEY")
        openai_key_row.addWidget(openai_key_label)
        openai_key_row.addWidget(self.openai_api_key_edit, 1)
        self.openai_api_row_widget.setVisible(False)
        api_group_layout.addWidget(self.openai_api_row_widget)

        # DeepSeek api key row
        self.deepseek_api_row_widget = QtWidgets.QWidget()
        deepseek_key_row = QtWidgets.QHBoxLayout(self.deepseek_api_row_widget)
        deepseek_key_row.setContentsMargins(0, 0, 0, 0)
        deepseek_key_row.setSpacing(10)
        deepseek_key_label = QtWidgets.QLabel("DEEPSEEK_API_KEY")
        deepseek_key_label.setStyleSheet("color: rgba(240,240,245,220); font-size: 11pt;")
        self.deepseek_api_key_edit = QtWidgets.QLineEdit()
        self.deepseek_api_key_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.deepseek_api_key_edit.setPlaceholderText("必填：DEEPSEEK_API_KEY")
        deepseek_key_row.addWidget(deepseek_key_label)
        deepseek_key_row.addWidget(self.deepseek_api_key_edit, 1)
        self.deepseek_api_row_widget.setVisible(False)
        api_group_layout.addWidget(self.deepseek_api_row_widget)

        # Confirm button (must click to enable sending for api providers).
        confirm_row = QtWidgets.QHBoxLayout()
        confirm_row.setContentsMargins(0, 4, 0, 0)
        confirm_row.setSpacing(10)
        self.btn_api_confirm = QtWidgets.QPushButton("✓ 确认")
        self.btn_api_confirm.setObjectName("apiConfirmBtn")
        self.btn_api_confirm.setFixedHeight(28)
        self.btn_api_confirm.clicked.connect(self._on_api_confirm)
        confirm_row.addStretch(1)
        confirm_row.addWidget(self.btn_api_confirm, 0)
        api_group_layout.addLayout(confirm_row)

        # Toggle visibility (click once show, click again hide).
        def _toggle_api_panel() -> None:
            if self._suppress_next_api_toggle:
                self._suppress_next_api_toggle = False
                self._api_group_box.hide()
                self.api_toggle_btn.setText("API ▸")
                return
            if self._api_group_box.isVisible():
                self._api_group_box.hide()
                self.api_toggle_btn.setText("API ▸")
                return

            # Position popup right under the API button (global coords).
            self._api_group_box.adjustSize()
            btn = self.api_toggle_btn
            # Place popup exactly below the button to avoid covering it.
            gp = btn.mapToGlobal(QtCore.QPoint(0, btn.height() + 2))
            # Keep within virtual screen bounds by clamping using the main window helper.
            w = max(420, self._api_group_box.sizeHint().width())
            h = max(160, self._api_group_box.sizeHint().height())
            self._api_group_box.resize(w, h)
            x, y = self._clamp_top_left_to_virtual_screen(gp.x(), gp.y())
            self._api_group_box.move(x, y)
            self._api_group_box.show()
            self._api_group_box.raise_()
            self.api_toggle_btn.setText("API ▾")

        self.api_toggle_btn.clicked.connect(_toggle_api_panel)

        result_layout.addLayout(capture_row)

        meta_row = QtWidgets.QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 4)
        meta_row.setSpacing(8)

        self.image_path_label = QtWidgets.QLabel(f"截图：{os.path.basename(self._output_path)}")
        self.image_path_label.setObjectName("imagePathLabel")
        self.image_path_label.setStyleSheet("color: rgba(240,240,245,200); font-size: 10.5pt;")

        self.chk_auto_delete = QtWidgets.QCheckBox("发送后删除截图")
        self.chk_auto_delete.setObjectName("autoDeleteChk")
        # 默认不自动删除：回答后图片仍保留，直到你再次截屏或点击“清理”
        self.chk_auto_delete.setChecked(False)

        self.chk_use_current_image = QtWidgets.QCheckBox("附带当前截图（debug_temp.png）")
        self.chk_use_current_image.setObjectName("useCurrentImageChk")
        self.chk_use_current_image.setChecked(False)

        self.btn_clear_image = QtWidgets.QPushButton("清理")
        self.btn_clear_image.setObjectName("clearImageBtn")
        self.btn_clear_image.setFixedHeight(26)
        self.btn_clear_image.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.btn_clear_image.clicked.connect(self._manual_clear_screenshot)

        self.btn_save_image = QtWidgets.QPushButton("保存")
        self.btn_save_image.setObjectName("saveImageBtn")
        self.btn_save_image.setFixedHeight(26)
        self.btn_save_image.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.btn_save_image.clicked.connect(self._on_save_image)

        meta_row.addWidget(self.image_path_label, 1)
        meta_row.addWidget(self.chk_auto_delete)
        meta_row.addWidget(self.chk_use_current_image)
        meta_row.addWidget(self.btn_clear_image, 0)
        meta_row.addWidget(self.btn_save_image, 0)
        result_layout.addLayout(meta_row)

        # Result font size control
        font_row = QtWidgets.QHBoxLayout()
        font_row.setContentsMargins(0, 0, 0, 4)
        font_row.setSpacing(8)

        font_label = QtWidgets.QLabel("字号")
        font_label.setStyleSheet("color: rgba(240,240,245,220); font-size: 11pt;")

        self.font_size_spin = QtWidgets.QSpinBox()
        self.font_size_spin.setObjectName("fontSizeSpin")
        self.font_size_spin.setRange(10, 24)
        self.font_size_spin.setValue(self._result_font_pt)
        self.font_size_spin.setFixedWidth(84)
        self.font_size_spin.setToolTip("调整回答显示字体大小")
        self.font_size_spin.valueChanged.connect(self._on_result_font_size_changed)

        font_row.addWidget(font_label)
        font_row.addWidget(self.font_size_spin, 0)
        font_row.addStretch(1)
        result_layout.addLayout(font_row)

        # Screenshot preview + hints (no overlap: hint is to the right, answer is below).
        # Use a clickable label instead of an eventFilter to make click handling reliable.
        self.preview_label = ClickableLabel("未截屏预览")
        self.preview_label.setObjectName("previewLabel")
        # Smaller thumbnail preview (more compact layout).
        self.preview_label.setFixedSize(280, 160)
        self.preview_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.preview_label.clicked.connect(self._show_large_preview_dialog)
        self.preview_label.setStyleSheet(
            "background: rgba(255, 255, 255, 10); border: 1px solid rgba(255, 255, 255, 18); "
            "border-radius: 12px; color: rgba(240,240,245,150); font-size: 10.5pt;"
        )

        self.status_label = QtWidgets.QLabel()
        self.status_label.setObjectName("statusLabel")
        self.status_label.setWordWrap(True)
        self.status_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        self.status_label.setText("提示：先截屏（或勾选“附带当前截图”）再提问；也支持直接纯文本对话。")
        self.status_label.setMinimumHeight(200)

        preview_row = QtWidgets.QHBoxLayout()
        preview_row.setContentsMargins(0, 0, 0, 4)
        preview_row.setSpacing(10)
        preview_row.addWidget(self.preview_label, 0)
        preview_row.addWidget(self.status_label, 1)
        result_layout.addLayout(preview_row)

        self.result = QtWidgets.QTextEdit()
        self.result.setObjectName("result")
        self.result.setReadOnly(True)
        self.result.setPlaceholderText("回答将显示在这里（支持 Markdown）…")
        self.result.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.result.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.result.setMinimumHeight(180)
        self.result.setMaximumHeight(650)
        self.result.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding)
        # Reserve space on the right side so resize grip won't overlap the scrollbar.
        try:
            self.result.setViewportMargins(0, 0, 18, 0)
        except Exception:
            pass

        # Apply initial font size (must be after result is created).
        self._on_result_font_size_changed(self.font_size_spin.value())

        result_layout.addWidget(self.result)
        # Make the result area take remaining space; enable internal scrolling.
        try:
            result_layout.setStretchFactor(self.result, 1)
        except Exception:
            pass
        self.result_frame = result_frame
        self.root_layout.addWidget(result_frame)

        # Avoid showing placeholder/empty answer area before first response.
        self.result.hide()

        # Frameless window doesn't have native resize handles; provide axis-only handles.
        self._resize_handle_right = AxisResizeHandle(self, axis="width", cursor=QtCore.Qt.CursorShape.SizeHorCursor)
        self._resize_handle_bottom = AxisResizeHandle(
            self, axis="height", cursor=QtCore.Qt.CursorShape.SizeVerCursor
        )
        self._resize_handle_right.show()
        self._resize_handle_bottom.show()

        rshadow = QtWidgets.QGraphicsDropShadowEffect(result_frame)
        rshadow.setBlurRadius(22)
        rshadow.setOffset(0, 6)
        rshadow.setColor(QtGui.QColor(0, 0, 0, 150))
        result_frame.setGraphicsEffect(rshadow)

        self.setStyleSheet(
            """
            QWidget {
                font-family: "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif;
            }
            QFrame#container {
                background: rgba(20, 20, 22, 230);
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 12px;
            }
            QFrame#resultFrame {
                background: rgba(18, 18, 20, 235);
                border: 1px solid rgba(255, 255, 255, 22);
                border-radius: 10px;
            }
            QLabel#icon {
                color: rgba(255, 255, 255, 200);
                font-size: 14pt;
            }
            QLabel#previewLabel {
                background: rgba(255, 255, 255, 10);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 12px;
            }
            QLabel#ballLabel {
                background: rgba(20, 20, 22, 235);
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 22px;
                color: rgba(240,240,245,235);
                font-size: 16pt;
                font-weight: 700;
            }
            QLineEdit#input {
                background: transparent;
                border: none;
                color: rgba(255, 255, 255, 230);
                font-size: 12pt;
                selection-background-color: rgba(90, 160, 255, 120);
            }
            QLineEdit#input:focus { outline: none; }
            QComboBox#providerCombo {
                background: rgba(255, 255, 255, 14);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 10px;
                color: rgba(240,240,245,235);
                padding: 6px 10px;
                font-size: 11pt;
            }
            QComboBox#captureCombo {
                background: rgba(255, 255, 255, 14);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 10px;
                color: rgba(240,240,245,235);
                padding: 6px 10px;
                font-size: 11pt;
            }
            QPushButton#captureNowBtn {
                background: rgba(255, 255, 255, 18);
                border: none;
                border-radius: 10px;
                color: rgba(255, 255, 255, 220);
                font-size: 11pt;
                font-weight: 700;
                padding: 0px 12px;
            }
            QPushButton#captureNowBtn:hover {
                background: rgba(90, 160, 255, 120);
            }
            QLineEdit#modelEdit {
                background: rgba(255, 255, 255, 14);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 10px;
                color: rgba(240,240,245,235);
                padding: 4px 10px;
                font-size: 11pt;
            }
            QPushButton#startSelectBtn {
                background: rgba(255, 255, 255, 18);
                border: none;
                border-radius: 10px;
                color: rgba(255, 255, 255, 220);
                font-size: 11pt;
                font-weight: 600;
                padding: 0px 10px;
            }
            QPushButton#startSelectBtn:hover {
                background: rgba(90, 160, 255, 120);
            }
            QPushButton#closeBtn {
                background: rgba(255, 255, 255, 18);
                border: none;
                border-radius: 16px;
                color: rgba(255, 255, 255, 200);
                font-size: 16pt;
                font-weight: bold;
                padding: 0px;
            }
            QPushButton#closeBtn:hover {
                background: rgba(255, 80, 80, 160);
                color: rgba(255, 255, 255, 250);
            }
            QPushButton#closeBtn:pressed {
                background: rgba(200, 50, 50, 200);
            }
            QTextEdit#result {
                background: transparent;
                border: none;
                color: rgba(240, 240, 245, 245);
                /* font-size is controlled by code via QFont.setPointSize */
            }
            QLabel#statusLabel {
                background: transparent;
                border: none;
                color: rgba(240, 240, 245, 210);
                font-size: 11pt;
            }
            QScrollBar:vertical {
                background: rgba(255, 255, 255, 20);
                width: 8px;
                border-radius: 4px;
                margin: 2px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 90);
                border-radius: 4px;
                min-height: 24px;
            }
            """
        )

    def _on_result_font_size_changed(self, value: int) -> None:
        self._result_font_pt = int(value)
        try:
            font = self.result.font()
            font.setPointSize(self._result_font_pt)
            self.result.setFont(font)
        except Exception:
            pass

    def _center(self) -> None:
        if self._collapsed:
            return
        screen = QtGui.QGuiApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        w = min(920, int(geo.width() * 0.72))
        # Don't force a fixed width: allow manual resizing after the user drags.
        if self.height() > 0:
            self.resize(w, self.height())
        else:
            self.resize(w, self.sizeHint().height())
        x = geo.x() + (geo.width() - w) // 2
        y = geo.y() + int(geo.height() * 0.14)
        self.move(x, y)
        self.adjustSize()

    def _clamp_frame_to_virtual_screen(self) -> None:
        """Keep the window fully within the virtual screen bounds."""
        try:
            user32 = ctypes.windll.user32
            SM_XVIRTUALSCREEN = 76
            SM_YVIRTUALSCREEN = 77
            SM_CXVIRTUALSCREEN = 78
            SM_CYVIRTUALSCREEN = 79
            xv = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
            yv = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
            xw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
            yh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
            if xw <= 0 or yh <= 0:
                return

            w = max(1, self.width())
            h = max(1, self.height())

            max_x = xv + xw - w
            max_y = yv + yh - h
            x = self.x()
            y = self.y()

            if max_x < xv:
                x = xv
            else:
                x = max(xv, min(x, max_x))

            if max_y < yv:
                y = yv
            else:
                y = max(yv, min(y, max_y))

            self.move(x, y)
        except Exception:
            pass

    def _clamp_top_left_to_virtual_screen(self, x: int, y: int) -> tuple[int, int]:
        """Return clamped top-left without moving (used during drag to avoid flicker)."""
        try:
            user32 = ctypes.windll.user32
            SM_XVIRTUALSCREEN = 76
            SM_YVIRTUALSCREEN = 77
            SM_CXVIRTUALSCREEN = 78
            SM_CYVIRTUALSCREEN = 79
            xv = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
            yv = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
            xw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
            yh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
            if xw <= 0 or yh <= 0:
                return x, y

            w = max(1, self.width())
            h = max(1, self.height())

            max_x = xv + xw - w
            max_y = yv + yh - h

            if max_x < xv:
                max_x = xv
            if max_y < yv:
                max_y = yv

            x = max(xv, min(x, max_x))
            y = max(yv, min(y, max_y))
            return x, y
        except Exception:
            return x, y

    def _apply_collapsed_state(self) -> None:
        if self._collapsed:
            self.search_container.hide()
            self.result_frame.hide()
            self.ball_row_widget.show()
            try:
                self._resize_handle_right.hide()
                self._resize_handle_bottom.hide()
            except Exception:
                pass
            self.root_layout.setContentsMargins(0, 0, 0, 0)
            self.root_layout.setSpacing(0)
            # Overall floating ball window needs to fit both the magnifier label
            # and the close ("×") button.
            try:
                close_w = self.ball_close_btn.width()
                close_h = self.ball_close_btn.height()
            except Exception:
                close_w = close_h = 28
            spacing = 10  # keep in sync with ball_row_layout.setSpacing(10)
            collapsed_w = self._ball_size + close_w + spacing
            collapsed_h = max(self._ball_size, close_h)
            self.setFixedSize(collapsed_w, collapsed_h)
        else:
            self.search_container.show()
            self.result_frame.show()
            self.ball_row_widget.hide()
            self.root_layout.setContentsMargins(16, 16, 16, 16)
            self.root_layout.setSpacing(12)
            self.setMinimumSize(380, 240)
            self.setMaximumSize(1200, 900)
            try:
                self._resize_handle_right.show()
                self._resize_handle_bottom.show()
            except Exception:
                pass
            if not self._restoring_expanded_size:
                self.adjustSize()

    def _on_outside_clicked(self, global_x: int, global_y: int) -> None:
        if self._collapsed:
            return

        # If the click is actually inside the panel, ignore it.
        try:
            pt_local = self.mapFromGlobal(QtCore.QPoint(global_x, global_y))
            if self.rect().contains(pt_local):
                return
        except Exception:
            # Fallback: previous behavior (best-effort).
            try:
                if self.frameGeometry().contains(global_x, global_y):
                    return
            except Exception:
                pass

        # Click outside panel: collapse to floating ball (not full hide).
        self.collapse_to_ball()

    def collapse_to_ball(self, suppress_next_release_expand: bool = False) -> None:
        """Collapse the panel to floating ball (keep content/state)."""
        if self._collapsed:
            return
        self._collapsed = True
        self._should_center_on_show = False
        self._suppress_next_release_expand = bool(suppress_next_release_expand)
        self._expand_from_ball = True
        # Store last expanded size so re-expanding from the ball
        # doesn't snap back to the default computed width.
        self._last_expanded_size = self.size()
        self._apply_collapsed_state()
        # Ensure the floating ball stays within the visible virtual screen.
        self._clamp_frame_to_virtual_screen()
        try:
            self.dimmer.set_select_mode(False)
            self.dimmer.hide()
        except Exception:
            pass

    def show_and_focus(self, use_dimmer: bool = True, dimmer_opacity: float = 0.0) -> None:
        apply_margin_compensation = self._expand_from_ball
        self._expand_from_ball = False
        self._restoring_expanded_size = bool(apply_margin_compensation and self._last_expanded_size)
        # Any explicit show means we don't want to suppress future release logic.
        self._suppress_next_release_expand = False

        self._collapsed = False
        self._apply_collapsed_state()
        screen = QtGui.QGuiApplication.primaryScreen()
        if use_dimmer and screen:
            # Cover full virtual screen (supports multi-monitor + negative coords),
            # so selection-box coordinates match MSS region coordinates.
            user32 = ctypes.windll.user32
            SM_XVIRTUALSCREEN = 76
            SM_YVIRTUALSCREEN = 77
            SM_CXVIRTUALSCREEN = 78
            SM_CYVIRTUALSCREEN = 79
            xv = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
            yv = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
            xw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
            yh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
            try:
                self.dimmer.set_opacity(dimmer_opacity)
            except Exception:
                pass
            self.dimmer.setGeometry(QtCore.QRect(xv, yv, xw, yh))
            self.dimmer.show()
        else:
            # When opening via floating ball, do not darken/cover the whole screen.
            try:
                self.dimmer.set_select_mode(False)
                self.dimmer.hide()
            except Exception:
                pass
        if self._should_center_on_show:
            self._center()
        else:
            # Expand but keep current top-left position (do not re-center).
            if apply_margin_compensation and self._last_expanded_size:
                # Restore the user's last adjusted width/height.
                self.resize(self._last_expanded_size)
            else:
                geo = screen.availableGeometry()
                w = min(920, int(geo.width() * 0.72))
                # Resize without forcing fixed width; keep current top-left.
                if self.height() > 0:
                    self.resize(w, self.height())
                else:
                    self.resize(w, self.sizeHint().height())
                self.adjustSize()
        if apply_margin_compensation:
            # root_layout contents margins change from (0,0,0,0) -> (16,16,16,16),
            # so the search bar shifts visually by +16/+16. Move window up-left
            # to keep it anchored to the floating ball location.
            self.move(self.x() - 16, self.y() - 16)
        self._clamp_frame_to_virtual_screen()
        self._restoring_expanded_size = False
        self.show()
        # 保证面板叠在变暗层之上，避免误点整块暗层当成「点外面」
        try:
            self.dimmer.stackUnder(self)
        except Exception:
            pass
        self.raise_()
        self.activateWindow()
        self.input.setFocus()

    def hide_overlay(self) -> None:
        self._collapsed = False
        self._should_center_on_show = True
        self._expand_from_ball = False
        self._suppress_next_release_expand = False
        # 恢复布局（下次 show_and_focus 会重新定位）
        self._pending_image_ready = False
        self._waiting_for_custom_selection = False
        try:
            self.chk_use_current_image.setChecked(False)
        except Exception:
            pass
        try:
            self._apply_collapsed_state()
        except Exception:
            pass
        try:
            self.dimmer.set_select_mode(False)
        except Exception:
            pass
        self.hide()
        self.dimmer.hide()
        self.input.clear()
        # 让正在飞的请求结果失效，避免晚到回包覆盖当前状态
        self._request_id += 1
        self._busy = False
        self.input.setEnabled(True)

    def _clear_screenshot_file(self) -> None:
        try:
            if os.path.exists(self._output_path):
                os.remove(self._output_path)
            self._pending_image_ready = False
            try:
                if hasattr(self, "chk_use_current_image"):
                    self.chk_use_current_image.setChecked(False)
            except Exception:
                pass
            self._clear_preview()
        except Exception:
            pass

    def _manual_clear_screenshot(self) -> None:
        self._clear_preview()
        self._clear_screenshot_file()
        try:
            self.image_path_label.setText("截图：无")
        except Exception:
            pass
        self._pending_image_ready = False
        try:
            self.chk_use_current_image.setChecked(False)
        except Exception:
            pass

    def _on_save_image(self) -> None:
        """Save the current full-resolution screenshot PNG."""
        if not os.path.exists(self._output_path):
            self.status_label.setText("没有可保存的截图：请先点“截屏”。")
            return

        default_name = os.path.basename(self._output_path)
        home_dir = QtCore.QDir.homePath()
        suggested = os.path.join(home_dir, default_name)

        save_path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "保存截图",
            suggested,
            "PNG Files (*.png)",
        )
        if not save_path:
            return

        # Ensure PNG suffix (keep it predictable for the user).
        if not save_path.lower().endswith(".png"):
            save_path = save_path + ".png"

        try:
            shutil.copy2(self._output_path, save_path)
            self.status_label.setText(f"已保存截图：{save_path}")
        except Exception as exc:
            self.status_label.setText(f"保存失败：\n{exc}")

    def _maybe_delete_screenshot(self) -> None:
        if not hasattr(self, "chk_auto_delete"):
            return
        if not self.chk_auto_delete.isChecked():
            return
        # Don't delete immediately: some apps may still read clipboard/image data asynchronously.
        try:
            if self._delete_after_timer is not None:
                self._delete_after_timer.stop()
        except Exception:
            pass

        delay_ms = 5000
        self._delete_after_timer = QtCore.QTimer.singleShot(delay_ms, self._clear_screenshot_file)

    def _ensure_blank_image(self) -> str:
        """
        When user sends a question without taking a screenshot yet,
        we still pass an image_path to the vision providers.
        """
        try:
            if os.path.exists(self._blank_image_path):
                return self._blank_image_path

            img = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_ARGB32)
            img.fill(QtGui.QColor(255, 255, 255, 0))  # transparent
            img.save(self._blank_image_path)
            return self._blank_image_path
        except Exception:
            # Fallback: return debug_temp.png if it exists.
            return self._output_path

    def _prepare_clipboard_image(self, image_path: str) -> None:
        """
        Prepare clipboard so browsers/apps can paste an image via Ctrl+V.
        Some apps are picky: set both QImage and QPixmap.
        """
        try:
            clipboard = QtGui.QGuiApplication.clipboard()
            if not os.path.exists(image_path):
                return

            # QImage: best for browser paste.
            img = QtGui.QImage(image_path)
            if not img.isNull():
                clipboard.setImage(img)

            # QPixmap: best-effort for native apps.
            pix = QtGui.QPixmap(image_path)
            if not pix.isNull():
                clipboard.setPixmap(pix)
        except Exception:
            pass

    def _on_capture_source_changed(self) -> None:
        source = self.capture_combo.currentData()
        # No extra buttons: "截屏" triggers capture.
        # If switching away from custom_rect, cancel selection mode.
        self._selection_rect = None
        try:
            self.dimmer.set_select_mode(False)
        except Exception:
            pass

    def _on_provider_changed(self) -> None:
        provider = self.provider_combo.currentData()
        if provider == "kimi":
            self.model_edit.setText("kimi-k2.5")
        elif provider == "openai_compatible":
            self.model_edit.setText("gpt-4o-mini")
        elif provider == "deepseek":
            # DeepSeek OpenAI-compatible endpoints.
            self.model_edit.setText("deepseek-chat")
        # Reset api confirm state hint when switching provider.
        # (User needs to press "确认" after editing api_key.)
        if getattr(self, "status_label", None):
            self.status_label.setText(f"已切换到 {provider}。请输入 API key 并点击“确认”。")

        # Show/hide api key inputs based on provider selection.
        try:
            if provider == "kimi":
                self.kimi_api_key_edit.setVisible(True)
                self.openai_api_row_widget.setVisible(False)
                self.deepseek_api_row_widget.setVisible(False)
            elif provider == "openai_compatible":
                self.kimi_api_key_edit.setVisible(False)
                self.openai_api_row_widget.setVisible(True)
                self.deepseek_api_row_widget.setVisible(False)
            elif provider == "deepseek":
                self.kimi_api_key_edit.setVisible(False)
                self.openai_api_row_widget.setVisible(False)
                self.deepseek_api_row_widget.setVisible(True)
            else:
                self.kimi_api_key_edit.setVisible(False)
                self.openai_api_row_widget.setVisible(False)
                self.deepseek_api_row_widget.setVisible(False)
        except Exception:
            pass

    def _on_api_confirm(self) -> None:
        """Confirm API key for the currently selected provider."""
        provider = str(self.provider_combo.currentData())
        try:
            if provider == "kimi":
                k = self.kimi_api_key_edit.text().strip()
                if not k:
                    self.status_label.setText("KIMI_API_KEY 不能为空，请输入后再点“确认”。")
                    return
                self._confirmed_api_overrides[provider] = {"api_key": k}
                self.status_label.setText("KIMI_API_KEY 已确认。可以发送问题了。")
            elif provider == "openai_compatible":
                k = self.openai_api_key_edit.text().strip()
                if not k:
                    self.status_label.setText("OPENAI_API_KEY 不能为空，请输入后再点“确认”。")
                    return
                self._confirmed_api_overrides[provider] = {"api_key": k, "base_url": OPENAI_BASE_URL_DEFAULT}
                self.status_label.setText("OpenAI API 已确认。可以发送问题了。")
            elif provider == "deepseek":
                k = self.deepseek_api_key_edit.text().strip()
                if not k:
                    self.status_label.setText("DEEPSEEK_API_KEY 不能为空，请输入后再点“确认”。")
                    return
                self._confirmed_api_overrides[provider] = {"api_key": k, "base_url": DEEPSEEK_BASE_URL_DEFAULT}
                self.status_label.setText("DeepSeek API 已确认。可以发送问题了。")
            else:
                self.status_label.setText("当前 provider 不需要 API key 确认。")
        except Exception as exc:
            self.status_label.setText(f"API 确认失败：{exc}")

    def _start_box_selection(self) -> None:
        self._selection_rect = None
        self.status_label.setText("已进入框选模式：按住鼠标拖拽选择区域，松开确认。")
        self._waiting_for_custom_selection = True
        try:
            # 框选期间需要让 dimmer 拦截鼠标事件，否则面板控件会抢焦点/吃掉点击。
            try:
                self.dimmer.set_opacity(0.35)
            except Exception:
                pass
            self.dimmer.show()
            self.dimmer.raise_()
            self.dimmer.set_select_mode(True)
        except Exception:
            self._waiting_for_custom_selection = False
            self.status_label.setText("开启框选失败，请重试。")
        self.input.setFocus()

    def _on_selection_done(self, left: int, top: int, width: int, height: int) -> None:
        try:
            self.dimmer.set_select_mode(False)
            # 框选结束后立刻把 dimmer 压到面板下面，避免 dimmer 继续吞掉面板内部按钮点击。
            try:
                self.dimmer.stackUnder(self)
            except Exception:
                pass
            self.raise_()
        except Exception:
            pass
        if width <= 10 or height <= 10:
            self._selection_rect = None
            if self._waiting_for_custom_selection:
                self.status_label.setText("框选区域太小，请重新按“截屏”再框选一次。")
            else:
                self.status_label.setText("框选区域太小，请重新框选。")
            self._waiting_for_custom_selection = False
            return
        self._selection_rect = (left, top, width, height)
        if self._waiting_for_custom_selection:
            self._waiting_for_custom_selection = False
            ok = self._capture_current_source()
            if ok:
                try:
                    self.chk_use_current_image.setChecked(True)
                except Exception:
                    pass
                self._pending_image_ready = True
                self.status_label.setText("框选截图已准备好。现在输入问题并回车发送（会用当前截图）。")
                self.input.setFocus()
            else:
                self.status_label.setText("框选截图失败：请重试。")
        else:
            self.status_label.setText("已完成框选。现在可以输入问题并按 Enter。")
            self.input.setFocus()

    def _capture_main_monitor(self) -> bool:
        if not self._capture_lock.acquire(blocking=False):
            return False
        try:
            with mss.mss() as sct:
                monitor = sct.monitors[1]
                screenshot = sct.grab(monitor)
                mss.tools.to_png(screenshot.rgb, screenshot.size, output=OUTPUT_FILE)
            print("Captured!", flush=True)
            return True
        except Exception as exc:
            print(f"Capture failed: {exc}", flush=True)
            return False
        finally:
            self._capture_lock.release()

    def _capture_current_source(self) -> bool:
        source = self.capture_combo.currentData()
        selection_rect = self._selection_rect if source == "custom_rect" else None
        if source == "custom_rect" and not selection_rect:
            self.status_label.setText("请选择截图来源为“框选(自定义)”，并先完成框选区域。")
            return False

        if not self._capture_lock.acquire(blocking=False):
            return False
        try:
            self._capture_service.capture(
                source=str(source),
                output_file=self._output_path,
                selection_rect=selection_rect,
            )
            print("Captured!", flush=True)
            self.image_path_label.setText(f"截图：{os.path.basename(self._output_path)}")
            self._update_preview(self._output_path)

            if source == "custom_rect":
                # After using selection once, require a fresh box next time.
                self._selection_rect = None
                try:
                    self.dimmer.set_select_mode(False)
                except Exception:
                    pass

            return True
        except Exception as exc:
            print(f"Capture failed: {exc}", flush=True)
            self.status_label.setText(f"截图失败：{exc}")
            return False
        finally:
            self._capture_lock.release()

    def _on_capture_now(self) -> None:
        if self._busy:
            return
        source = self.capture_combo.currentData()
        # Two-stage screenshot:
        # - main_monitor: capture immediately -> preview update -> auto check "use current image"
        # - custom_rect: enter selection mode now; after selection done, auto capture & preview
        if source == "custom_rect":
            self._pending_image_ready = False
            self.chk_use_current_image.setChecked(False)
            self._start_box_selection()
            return

        ok = self._capture_current_source()
        if not ok:
            return
        self._pending_image_ready = True
        try:
            self.chk_use_current_image.setChecked(True)
        except Exception:
            pass
        self.status_label.setText("截图已准备好。你可以选择是否使用当前截图，然后输入问题并发送。")
        self.input.setFocus()

    def _on_enter(self) -> None:
        if self._busy:
            return
        prompt = self.input.text().strip()
        if not prompt:
            return

        # Long-term memory command
        if prompt.lower().startswith("/remember"):
            content = prompt[len("/remember") :].strip()
            if not content:
                self.status_label.setText("用法：/remember <你想记住的关键信息>（例如：我偏好中文、需要先给结论）")
                return
            try:
                self._memory.add_long_term(content)
                self.status_label.setText("已写入长期记忆。")
                self.input.clear()
            except Exception as exc:
                self.status_label.setText(f"写入记忆失败：\n{exc}")
            return

        # Allow chatting without taking screenshots.
        # If user enables "附带当前截图" but no screenshot exists yet, we use a blank placeholder image.
        use_current_checked = bool(
            getattr(self, "chk_use_current_image", None) and self.chk_use_current_image.isChecked()
        )
        if use_current_checked and os.path.exists(self._output_path):
            image_path = self._output_path
        else:
            image_path = self._ensure_blank_image()
            if use_current_checked and not os.path.exists(self._output_path):
                self.status_label.setText("当前没有可用截图，已使用空白占位图继续对话。")

        self._busy = True
        self._request_id += 1
        local_request_id = self._request_id
        provider = self.provider_combo.currentData()
        model = self.model_edit.text().strip()
        if not model:
            self.status_label.setText("请先选择/输入 Model。")
            self._busy = False
            return

        # UI 自动化类 provider：把截图放到剪贴板，让它能“自动 Ctrl+V 粘贴图片”。
        if provider in ("gemini_web", "cursor_ui"):
            self._prepare_clipboard_image(image_path)

        self._pending_prompt = prompt  # store raw prompt for short-term context
        effective_prompt = self._memory.build_prompt_with_memory(prompt)
        self.status_label.setText(f"正在调用 {provider}，请稍候…（按 × 取消）")
        # Don't recenter while the user may have dragged/resized the panel.
        try:
            self.raise_()
        except Exception:
            pass

        api_overrides: dict[str, str] = {}
        provider_str = str(provider)
        try:
            if provider_str == "kimi":
                api_overrides = dict(self._confirmed_api_overrides.get(provider_str, {}))
                if not api_overrides.get("api_key"):
                    self.status_label.setText("请先在 API 面板中输入 KIMI_API_KEY，并点击“确认”。")
                    self._busy = False
                    return
            elif provider_str in ("openai_compatible", "deepseek"):
                api_overrides = dict(self._confirmed_api_overrides.get(provider_str, {}))
                if not api_overrides.get("api_key") or not api_overrides.get("base_url"):
                    self.status_label.setText("请先在 API 面板中输入 OPENAI_API_KEY/DEEPSEEK_API_KEY，并点击“确认”。")
                    self._busy = False
                    return
        except Exception:
            api_overrides = {}

        def work() -> None:
            try:
                # provider 调用在 worker 线程，避免卡 UI
                text = self._router.generate(
                    provider=str(provider),
                    image_path=image_path,
                    prompt=effective_prompt,
                    history=self._memory.get_short_term_history(),
                    model=model,
                    timeout_s=45,
                    **api_overrides,
                )
                self.kimi_bridge.finished.emit(local_request_id, text)
            except Exception as exc:
                self.kimi_bridge.failed.emit(local_request_id, str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_kimi_finished(self, request_id: int, text: str) -> None:
        if not self.isVisible():
            return
        if request_id != self._request_id:
            return
        self._busy = False
        self.result.show()
        self._has_answer = True
        try:
            self.status_label.setText("回答已就绪。")
        except Exception:
            pass
        if text:
            self.result.setMarkdown(text)
            # 追加到短期上下文（session scoped）
            self._memory.append_short_term_turn(self._pending_prompt, text)
        else:
            self.result.setPlainText("(模型返回为空)")
        # Give focus to the answer area so the user can scroll immediately.
        self.result.setFocus()
        self.result.moveCursor(QtGui.QTextCursor.MoveOperation.End)
        self.input.setFocus(QtCore.Qt.FocusReason.OtherFocusReason)
        self._maybe_delete_screenshot()
        # Keep/consume "附带当前截图" depending on whether auto-delete actually removed the file.
        # Default expectation: if the user did NOT enable "发送后删除截图",
        # subsequent questions should continue using the same screenshot.
        auto_delete = bool(getattr(self, "chk_auto_delete", None) and self.chk_auto_delete.isChecked())
        image_still_exists = os.path.exists(self._output_path)
        if auto_delete or not image_still_exists:
            try:
                self.chk_use_current_image.setChecked(False)
            except Exception:
                pass
        self._pending_image_ready = False
        # Keep user's position/size if they already moved it.
        if not self._user_moved and self._should_center_on_show:
            self._center()
        else:
            try:
                self.raise_()
                self.adjustSize()
            except Exception:
                pass

    def _on_kimi_failed(self, request_id: int, message: str) -> None:
        if not self.isVisible():
            return
        if request_id != self._request_id:
            return
        self._busy = False
        self.result.show()
        self._has_answer = True
        try:
            self.status_label.setText("请求失败。")
        except Exception:
            pass
        self.result.setPlainText(f"请求失败：\n{message}")
        self.result.setFocus()
        self.result.moveCursor(QtGui.QTextCursor.MoveOperation.End)
        self._maybe_delete_screenshot()
        auto_delete = bool(getattr(self, "chk_auto_delete", None) and self.chk_auto_delete.isChecked())
        image_still_exists = os.path.exists(self._output_path)
        if auto_delete or not image_still_exists:
            try:
                self.chk_use_current_image.setChecked(False)
            except Exception:
                pass
        self._pending_image_ready = False
        # Keep user's position/size if they already moved it.
        if not self._user_moved and self._should_center_on_show:
            self._center()
        else:
            try:
                self.raise_()
                self.adjustSize()
            except Exception:
                pass

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        if self._collapsed:
            # 悬浮球：允许拖拽移动；若没有移动则点击展开。
            self._dragging = True
            gp = event.globalPosition().toPoint()
            self._drag_offset = gp - self.frameGeometry().topLeft()
            self._drag_moved = False
            self._drag_start_global = gp
            self._should_center_on_show = False
            event.accept()
            return

        # 展开态：点击交互控件则交互（不拖动），否则允许拖动面板。
        pos = event.position().toPoint()
        child = self.childAt(pos)
        if child and isinstance(
            child,
            (
                QtWidgets.QLineEdit,
                QtWidgets.QTextEdit,
                QtWidgets.QComboBox,
                QtWidgets.QPushButton,
                QtWidgets.QAbstractButton,
                QtWidgets.QAbstractSpinBox,
                ClickableLabel,
                AxisResizeHandle,
            ),
        ):
            super().mousePressEvent(event)
            return

        self._dragging = True
        gp = event.globalPosition().toPoint()
        self._drag_offset = gp - self.frameGeometry().topLeft()
        self._drag_moved = False
        self._drag_start_global = gp
        self._should_center_on_show = False
        event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if not self._dragging:
            super().mouseMoveEvent(event)
            return

        gp = event.globalPosition().toPoint()
        if hasattr(self, "_drag_start_global"):
            if (gp - self._drag_start_global).manhattanLength() > 4:
                self._drag_moved = True

        new_top_left = gp - self._drag_offset
        x, y = self._clamp_top_left_to_virtual_screen(new_top_left.x(), new_top_left.y())
        self.move(x, y)
        event.accept()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if not self._dragging:
            super().mouseReleaseEvent(event)
            return

        self._dragging = False

        # 悬浮球：若仅点击未移动，则展开。
        if self._collapsed and not self._drag_moved:
            if self._suppress_next_release_expand:
                # This release was triggered by an internal collapse click
                # (e.g. the small icon), so keep the panel collapsed.
                self._suppress_next_release_expand = False
            else:
                self.show_and_focus(use_dimmer=True, dimmer_opacity=0.0)
        # Expanded: if user actually dragged the panel, stop future forced centering.
        if not self._collapsed and self._drag_moved:
            self._user_moved = True
            self._should_center_on_show = False

        # Clamp once after releasing (avoid flicker during continuous drag).
        self._clamp_frame_to_virtual_screen()

        event.accept()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        try:
            handle_size = 18
            if hasattr(self, "_resize_handle_right") and self._resize_handle_right.isVisible():
                self._resize_handle_right.setGeometry(
                    self.width() - handle_size, self.height() // 2 - handle_size // 2, handle_size, handle_size
                )
            if hasattr(self, "_resize_handle_bottom") and self._resize_handle_bottom.isVisible():
                self._resize_handle_bottom.setGeometry(
                    self.width() // 2 - handle_size // 2, self.height() - handle_size, handle_size, handle_size
                )
        except Exception:
            pass

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        # Close API popup first.
        if event.key() == QtCore.Qt.Key.Key_Escape:
            if getattr(self, "_api_group_box", None) and self._api_group_box.isVisible():
                self._api_group_box.hide()
                try:
                    self.api_toggle_btn.setText("API ▸")
                except Exception:
                    pass
                event.accept()
                return
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.hide_overlay()
            event.accept()
            return
        super().keyPressEvent(event)


def _start_hotkey_thread(bridge: HotkeyBridge) -> None:
    def _on_hotkey() -> None:
        # 防误触：某些输入状态下（例如在控件里使用 Ctrl+C），
        # 全局热键回调可能被错误触发。二次校验必须同时按着 Shift+Space。
        try:
            if not keyboard.is_pressed("shift") or not keyboard.is_pressed("space"):
                return
        except Exception:
            # best-effort：校验失败时不阻塞显示（保持原行为兜底）
            pass
        bridge.show_requested.emit()

    keyboard.add_hotkey(HOTKEY, _on_hotkey)

    # 使用独立的全局退出热键，避免劫持控制台 Ctrl+C。
    def _on_exit() -> None:
        bridge.quit_requested.emit()

    keyboard.add_hotkey("ctrl+alt+q", _on_exit)

    while True:
        time.sleep(1)


def main() -> None:
    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    bridge = HotkeyBridge()
    dimmer = Dimmer()
    ui = SpotlightApp(dimmer=dimmer)

    bridge.show_requested.connect(lambda: ui.show_and_focus(use_dimmer=True, dimmer_opacity=0.0))
    bridge.quit_requested.connect(app.quit)

    t = threading.Thread(target=_start_hotkey_thread, args=(bridge,), daemon=True)
    t.start()

    # 系统托盘：后台常驻、可右键退出；热键仍可直接唤出，不依赖托盘
    if QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
        tray = QtWidgets.QSystemTrayIcon(app)
        tray.setIcon(
            app.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_ComputerIcon)
        )
        tray.setToolTip("Vision Copilot — Ctrl+Shift+Space 唤出")
        menu = QtWidgets.QMenu()
        act_show = menu.addAction("显示提问面板")
        act_show.triggered.connect(lambda: ui.show_and_focus(use_dimmer=True, dimmer_opacity=0.0))
        menu.addSeparator()
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(app.quit)
        tray.setContextMenu(menu)
        tray.show()
        tray.setVisible(True)

        def _on_tray_activated(reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
            if reason == QtWidgets.QSystemTrayIcon.ActivationReason.DoubleClick:
                ui.show_and_focus(use_dimmer=True, dimmer_opacity=0.0)

        tray.activated.connect(_on_tray_activated)
    else:
        print("系统托盘不可用，程序仍可通过热键运行。", flush=True)

    print(f"Listening for hotkey: {HOTKEY}", flush=True)
    print("点击暗区或 × 或 Esc 关闭。Enter 发送。退出热键: Ctrl+Alt+Q。", flush=True)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
