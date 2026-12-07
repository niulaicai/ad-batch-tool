"""变色龙悬浮网页小窗（Windows 11）

底部实时抓取窗口后方的桌面画面，做高斯模糊生成迷彩背景；
上层是无边框、置顶的网页窗口，网页铺满窗口。
鼠标移出窗口立即整体隐藏，鼠标移到屏幕顶部触发条唤出，Alt+Q 全局强制切换。
"""

import configparser
import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import ImageGrab
import win32api
import win32con
import win32gui

from PyQt6.QtCore import (
    QAbstractNativeEventFilter,
    QPoint,
    QRect,
    QThread,
    QTimer,
    Qt,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QGuiApplication,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPixmap,
)
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QVBoxLayout, QWidget

APP_TITLE = "变色龙悬浮小窗"
FROZEN = bool(getattr(sys, "frozen", False))
BASE_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
INI_PATH = BASE_DIR / "config.ini"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(BASE_DIR))) / "ChameleonOverlay"

WDA_EXCLUDEFROMCAPTURE = 0x00000011
WM_NCHITTEST = 0x0084
WM_HOTKEY = 0x0312
VK_LBUTTON = 0x01
HOTKEY_ID = 0x4A51
MOD_ALT = 0x0001

HTCLIENT = 1
HTCAPTION = 2
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17

BORDER_PX = 8
TICK_MS = 40

DEFAULT_INI = """[chameleon]
; 网页地址，支持 http(s):// 或本地文件 file:///
url = https://www.douyin.com
; 窗口初始宽度、高度（像素），启动时生效
width = 1000
height = 720
; 迷彩背景刷新帧率
fps = 10
; 高斯模糊半径（0 表示不模糊）
blur = 24
; 屏幕顶部触发条高度（像素）
trigger_height = 3
"""

DEFAULTS = {
    "url": "https://www.douyin.com",
    "width": "1000",
    "height": "720",
    "fps": "10",
    "blur": "24",
    "trigger_height": "3",
}


def load_config() -> dict:
    """读取 config.ini；文件不存在时自动生成带注释的默认配置。"""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    if not INI_PATH.exists():
        try:
            INI_PATH.write_text(DEFAULT_INI, encoding="utf-8")
        except OSError:
            pass
    cp = configparser.ConfigParser()
    if INI_PATH.exists():
        try:
            cp.read(INI_PATH, encoding="utf-8")
        except (configparser.Error, OSError, UnicodeDecodeError):
            pass
    if not cp.has_section("chameleon"):
        cp.add_section("chameleon")
    changed = False
    for key, value in DEFAULTS.items():
        if not cp.has_option("chameleon", key):
            cp.set("chameleon", key, value)
            changed = True
    if changed:
        try:
            with INI_PATH.open("w", encoding="utf-8") as f:
                cp.write(f)
        except OSError:
            pass

    sec = cp["chameleon"]

    def num(key: str, lo, hi, cast=int):
        try:
            value = cast(float(sec.get(key, DEFAULTS[key])))
        except (TypeError, ValueError):
            value = cast(float(DEFAULTS[key]))
        return max(lo, min(hi, value))

    url = (sec.get("url") or DEFAULTS["url"]).strip()
    return {
        "url": url,
        "width": num("width", 200, 10000),
        "height": num("height", 150, 10000),
        "fps": num("fps", 1, 30),
        "blur": num("blur", 0, 80),
        "trigger_height": num("trigger_height", 1, 40),
    }


class CaptureWorker(QThread):
    """后台线程：定时抓取窗口所在屏幕区域并模糊，避免卡住界面。"""

    frameReady = pyqtSignal(QImage)

    def __init__(self, fps: int, blur: int, parent=None):
        super().__init__(parent)
        self._fps = max(1, int(fps))
        self._blur = int(blur)
        self._region = None
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def set_region(self, region):
        with self._lock:
            self._region = region

    def stop(self):
        self._stop.set()
        self.wait(3000)

    def run(self):
        while not self._stop.is_set():
            started = time.perf_counter()
            with self._lock:
                region = self._region
            if region:
                image = self._grab(region)
                if image is not None:
                    self.frameReady.emit(image)
            remaining = 1.0 / self._fps - (time.perf_counter() - started)
            if remaining > 0:
                self._stop.wait(remaining)

    def _grab(self, region):
        x, y, w, h = region
        if w < 8 or h < 8:
            return None
        try:
            shot = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
            arr = np.asarray(shot)
        except Exception:
            return None
        if arr.size == 0 or arr.ndim != 3:
            return None
        try:
            th, tw = arr.shape[0], arr.shape[1]
            scale = min(1.0, 200.0 / max(1, tw))
            sw, sh = max(1, int(tw * scale)), max(1, int(th * scale))
            small = cv2.resize(arr, (sw, sh), interpolation=cv2.INTER_AREA)
            if self._blur > 0:
                sigma = max(0.5, self._blur * scale)
                ksize = max(3, int(sigma * 3) | 1)
                small = cv2.GaussianBlur(small, (ksize, ksize), sigma)
            small = np.ascontiguousarray(small)
            return QImage(
                small.data, sw, sh, sw * 3, QImage.Format.Format_RGB888
            ).copy()
        except Exception:
            return None


class NativeFilter(QAbstractNativeEventFilter):
    """处理 WM_HOTKEY（Alt+Q）与 WM_NCHITTEST（边缘缩放 / Ctrl 拖动）。"""

    def __init__(self, window):
        super().__init__()
        self.window = window

    def nativeEventFilter(self, event_type, message):
        try:
            if bytes(event_type) != b"windows_generic_MSG":
                return False, 0
            msg = wt.MSG.from_address(int(message))
        except Exception:
            return False, 0
        if msg.message == WM_HOTKEY:
            self.window.toggle()
            return True, 0
        if msg.message == WM_NCHITTEST:
            htc = self.window.hit_test(msg)
            if htc:
                return True, htc
        return False, 0


def make_tray_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(8, 8, 56, 56)
    grad.setColorAt(0.0, QColor("#39d353"))
    grad.setColorAt(1.0, QColor("#0a8f63"))
    p.setBrush(grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(6, 6, 52, 52)
    p.setBrush(QColor(255, 255, 255, 235))
    p.drawEllipse(19, 24, 26, 17)
    p.setBrush(QColor("#0b1f16"))
    p.drawEllipse(28, 28, 9, 9)
    p.end()
    return QIcon(pm)


class OverlayWindow(QWidget):
    def __init__(self, cfg: dict, url: str, demo: bool, selftest: bool, no_affinity: bool = False):
        super().__init__()
        self.cfg = cfg
        self.demo = demo
        self.selftest = selftest
        self.no_affinity = no_affinity
        self._bg: QPixmap | None = None
        self._last_frame: QImage | None = None
        self._armed = False
        self._grace = None
        self._shown_at = 0.0
        self._quitting = False
        self._hotkey_ok = False
        self._affinity_done = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setWindowTitle(APP_TITLE)
        self.resize(cfg["width"], cfg["height"])
        self._place_default()

        self.profile = QWebEngineProfile("chameleon", self)
        try:
            self.profile.setPersistentStoragePath(str(DATA_DIR / "storage"))
            self.profile.setCachePath(str(DATA_DIR / "cache"))
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
            )
        except Exception:
            pass
        self.view = QWebEngineView(self)
        self.page = QWebEnginePage(self.profile, self.view)
        self.view.setPage(self.page)
        self.page.setBackgroundColor(QColor(0, 0, 0, 0))
        self.view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.view.setStyleSheet("background: transparent;")
        self.view.setUrl(QUrl.fromUserInput(url))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.view)

        self.worker = CaptureWorker(cfg["fps"], cfg["blur"], self)
        self.worker.frameReady.connect(self._on_frame)
        self.worker.start()

        self.timer = QTimer(self)
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

        self.tray = QSystemTrayIcon(make_tray_icon(), self)
        self.tray.setToolTip(f"{APP_TITLE}（Alt+Q 显示/隐藏）")
        menu = QMenu()
        self.act_toggle = menu.addAction("显示/隐藏 (Alt+Q)")
        self.act_toggle.triggered.connect(self.toggle)
        menu.addSeparator()
        self.act_quit = menu.addAction("退出程序")
        self.act_quit.triggered.connect(self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.show()

        self.native_filter = NativeFilter(self)
        QApplication.instance().installNativeEventFilter(self.native_filter)
        self._register_hotkey()

        self.hide()

        if self.selftest:
            QTimer.singleShot(1500, self._selftest_stage1)
            QTimer.singleShot(3000, self._selftest_stage2)

    def _place_default(self):
        screen = QGuiApplication.primaryScreen()
        if not screen:
            return
        geo = screen.geometry()
        x = geo.left() + max(0, (geo.width() - self.width()) // 2)
        y = geo.top() + 60
        self.move(x, y)

    def _on_frame(self, image: QImage):
        self._last_frame = image
        self._bg = QPixmap.fromImage(image)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        if self._bg is not None:
            painter.drawPixmap(self.rect(), self._bg)
        else:
            painter.fillRect(self.rect(), QColor("#1b1b1b"))
        painter.end()

    def _window_rect(self) -> QRect:
        try:
            hwnd = int(self.winId())
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            return QRect(left, top, right - left, bottom - top)
        except Exception:
            return self.frameGeometry()

    def _sync_region(self):
        if not self.isVisible():
            self.worker.set_region(None)
            return
        r = self._window_rect()
        self.worker.set_region((r.x(), r.y(), r.width(), r.height()))

    def moveEvent(self, event):
        super().moveEvent(event)
        self._sync_region()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_region()

    def showEvent(self, event):
        super().showEvent(event)
        self._ensure_native_style()
        if not self.no_affinity and not self._affinity_done:
            try:
                ok = ctypes.windll.user32.SetWindowDisplayAffinity(
                    int(self.winId()), WDA_EXCLUDEFROMCAPTURE
                )
                self._affinity_done = bool(ok)
            except Exception:
                self._affinity_done = False
        self._sync_region()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.worker.set_region(None)

    def _ensure_native_style(self):
        """给无边框窗口补上可缩放样式，并把 DWM 边框/圆角去掉。"""
        try:
            hwnd = int(self.winId())
            style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
            new_style = style | win32con.WS_THICKFRAME
            if new_style != style:
                win32gui.SetWindowLong(hwnd, win32con.GWL_STYLE, new_style)
                win32gui.SetWindowPos(
                    hwnd,
                    0,
                    0,
                    0,
                    0,
                    0,
                    win32con.SWP_NOMOVE
                    | win32con.SWP_NOSIZE
                    | win32con.SWP_NOZORDER
                    | win32con.SWP_FRAMECHANGED,
                )
            dwm = ctypes.windll.dwmapi
            border_none = ctypes.c_uint(0xFFFFFFFE)
            dwm.DwmSetWindowAttribute(
                hwnd, 34, ctypes.byref(border_none), ctypes.sizeof(border_none)
            )
            no_round = ctypes.c_uint(1)
            dwm.DwmSetWindowAttribute(
                hwnd, 33, ctypes.byref(no_round), ctypes.sizeof(no_round)
            )
        except Exception:
            pass

    def _in_trigger(self, pos: QPoint) -> bool:
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        if not screen:
            return False
        geo = screen.geometry()
        return geo.top() <= pos.y() <= geo.top() + self.cfg["trigger_height"] and (
            geo.left() <= pos.x() <= geo.right()
        )

    def _mouse_pressed(self) -> bool:
        try:
            return bool(win32api.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
        except Exception:
            return False

    def _tick(self):
        if self.demo:
            return
        pos = QCursor.pos()
        if self.isVisible():
            if self._mouse_pressed():
                return
            inside = self._window_rect().contains(pos)
            if not self._armed:
                if inside:
                    self._armed = True
                elif (
                    self._grace is not None
                    and not self._in_trigger(pos)
                    and time.monotonic() - self._shown_at > self._grace
                ):
                    self.hide_overlay()
            elif not inside:
                self.hide_overlay()
        else:
            if self._in_trigger(pos):
                self.show_overlay(by_trigger=True)

    def show_overlay(self, by_trigger: bool = False):
        # 触发条唤出：1.5 秒内鼠标没移进窗口就收回，避免误触发后窗口一直挂着
        # 主动唤出（Alt+Q / 托盘）：持续显示，直到鼠标进入过窗口再移出，或再次切换
        self._armed = False
        self._grace = 1.5 if by_trigger else None
        self._shown_at = time.monotonic()
        self.show()
        self.raise_()
        if not by_trigger:
            self.activateWindow()
        self._sync_region()

    def hide_overlay(self):
        self.hide()

    def toggle(self):
        if self.isVisible():
            self.hide_overlay()
        else:
            self.show_overlay()

    def hit_test(self, msg) -> int:
        try:
            lp = msg.lParam
            x = ctypes.c_short(lp & 0xFFFF).value
            y = ctypes.c_short((lp >> 16) & 0xFFFF).value
            left, top, right, bottom = win32gui.GetWindowRect(int(self.winId()))
            dl, dt = x - left, y - top
            dr, db = right - x, bottom - y
            if dl < 0 or dt < 0 or dr < 0 or db < 0:
                return 0
            on_l, on_r = dl <= BORDER_PX, dr <= BORDER_PX
            on_t, on_b = dt <= BORDER_PX, db <= BORDER_PX
            if on_t and on_l:
                return HTTOPLEFT
            if on_t and on_r:
                return HTTOPRIGHT
            if on_b and on_l:
                return HTBOTTOMLEFT
            if on_b and on_r:
                return HTBOTTOMRIGHT
            if on_l:
                return HTLEFT
            if on_r:
                return HTRIGHT
            if on_t:
                return HTTOP
            if on_b:
                return HTBOTTOM
            if win32api.GetAsyncKeyState(win32con.VK_CONTROL) & 0x8000:
                return HTCAPTION
            return 0
        except Exception:
            return 0

    def _register_hotkey(self):
        try:
            hwnd = int(self.winId())
            self._hotkey_ok = bool(
                ctypes.windll.user32.RegisterHotKey(hwnd, HOTKEY_ID, MOD_ALT, ord("Q"))
            )
        except Exception:
            self._hotkey_ok = False
        if not self._hotkey_ok:
            self.tray.showMessage(
                APP_TITLE,
                "全局热键 Alt+Q 注册失败（可能被其他程序占用），仍可用托盘菜单显示/隐藏。",
                QSystemTrayIcon.MessageIcon.Warning,
                4000,
            )

    def quit_app(self):
        self._quitting = True
        try:
            ctypes.windll.user32.UnregisterHotKey(int(self.winId()), HOTKEY_ID)
        except Exception:
            pass
        try:
            self.worker.stop()
        except Exception:
            pass
        self.tray.hide()
        QApplication.quit()

    def closeEvent(self, event):
        if self._quitting:
            event.accept()
        else:
            event.ignore()
            self.hide()

    def _selftest_stage1(self):
        print("[selftest] visible =", self.isVisible(), flush=True)
        print("[selftest] hotkey_ok =", self._hotkey_ok, flush=True)
        print("[selftest] tray_available =", QSystemTrayIcon.isSystemTrayAvailable(), flush=True)
        if self._last_frame is not None:
            dump = os.environ.get("CHAM_DUMP")
            if dump:
                try:
                    self._last_frame.save(dump)
                    print("[selftest] dump ->", dump, flush=True)
                except Exception:
                    pass
            img = self._last_frame.convertToFormat(QImage.Format.Format_RGB888)
            ptr = img.constBits()
            ptr.setsize(img.sizeInBytes())
            arr = np.frombuffer(ptr, dtype=np.uint8).reshape(
                img.height(), img.width(), 3
            )
            print(
                "[selftest] frame size =",
                img.width(),
                "x",
                img.height(),
                "| mean =",
                round(float(arr.mean()), 2),
                "| std =",
                round(float(arr.std()), 2),
                flush=True,
            )
        else:
            print("[selftest] frame = None（尚未抓到画面）", flush=True)
        left, top, right, bottom = win32gui.GetWindowRect(int(self.winId()))
        print("[selftest] window rect =", (left, top, right, bottom), flush=True)

        def probe(px, py):
            msg = wt.MSG()
            msg.lParam = (int(py) << 16) | (int(px) & 0xFFFF)
            return self.hit_test(msg)

        print("[selftest] hit left edge  =", probe(left + 2, (top + bottom) // 2), flush=True)
        print("[selftest] hit right edge =", probe(right - 2, (top + bottom) // 2), flush=True)
        print("[selftest] hit corner     =", probe(left + 2, top + 2), flush=True)
        print("[selftest] hit client     =", probe((left + right) // 2, (top + bottom) // 2), flush=True)

    def _selftest_stage2(self):
        self.toggle()
        hidden = not self.isVisible()
        self.toggle()
        shown = self.isVisible()
        print("[selftest] toggle hide =", hidden, "| toggle show =", shown, flush=True)
        print("[selftest] page url =", self.view.url().toString(), flush=True)


def main():
    argv = sys.argv[1:]
    demo = "--demo" in argv or "--selftest" in argv
    selftest = "--selftest" in argv
    cfg = load_config()
    url = cfg["url"]
    if "--blank" in argv:
        url = "about:blank"
    if "--url" in argv:
        idx = argv.index("--url")
        if idx + 1 < len(argv):
            url = argv[idx + 1]
    seconds = None
    if "--seconds" in argv:
        idx = argv.index("--seconds")
        try:
            seconds = float(argv[idx + 1])
        except (IndexError, ValueError):
            seconds = None

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    window = OverlayWindow(
        cfg, url=url, demo=demo, selftest=selftest, no_affinity="--noaffinity" in argv
    )
    if demo:
        window.show_overlay()
    if seconds:
        QTimer.singleShot(int(seconds * 1000), window.quit_app)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
