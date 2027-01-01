#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""피클 PC 브리지 — 파이썬 일반 버전 (v2.0)

윈도우 PC의 화면을 찍어 보내고, 마우스와 키보드를 대신 움직이는 작은 프로그램입니다.
파이썬 표준 라이브러리만으로 동작합니다. 따로 설치할 패키지는 없습니다.

- 중계: ntfy.sh의 비밀 방 두 개 (명령용 pcb-<코드>-c, 결과용 pcb-<코드>-r)
- 연결 코드(20자 난수)를 아는 사람만 명령을 보낼 수 있습니다.
- 연결 코드는 %LOCALAPPDATA%\\PCBridge\\code.txt 에 저장되어 다음에 다시 켜도 그대로입니다.

실행: 같은 폴더의 Start-Python.bat을 두 번 클릭 (또는  py -3 PCBridge.py)
끄기: 이 검은 창을 닫으면 됩니다.
"""

import ctypes
import getpass
import json
import os
import re
import secrets
import shlex
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib

VERSION = "2.0"
UA = "PCBridge-python/2.0"
RELAY_BASE = "https://ntfy.sh"

CODE_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"  # 헷갈리는 i, l, o, 0, 1 뺀 31자
CODE_LEN = 20


class BridgeError(Exception):
    """사용자에게 그대로 보여 줄 한국어 오류 메시지."""


# ---------------------------------------------------------------------------
# 작은 도우미들
# ---------------------------------------------------------------------------
def to_int(value, default):
    if value is None or value == "":
        return default
    try:
        return int(value)
    except Exception:
        return default


def to_float(value, default):
    if value is None or value == "":
        return default
    try:
        return float(value)
    except Exception:
        return default


def ascii_json(obj):
    """HTTP 헤더(Message)에 실을 수 있게 비ASCII 글자를 \\uXXXX 로 바꾼 한 줄 JSON."""
    return json.dumps(obj, ensure_ascii=True, separators=(",", ":"))


def fit_size(src_w, src_h, maxw):
    """가로가 maxw(400~1920)보다 크면 비율을 지켜 줄인 크기를 돌려줍니다."""
    maxw = to_int(maxw, 1280)
    if maxw < 400:
        maxw = 400
    if maxw > 1920:
        maxw = 1920
    nw, nh = int(src_w), int(src_h)
    if nw > maxw:
        nh = int(round(src_h * maxw / float(src_w)))
        if nh < 1:
            nh = 1
        nw = maxw
    return nw, nh


def bgra_to_rgb(buf, width, height):
    """Win32 DIB 픽셀(BGRA, 4바이트/픽셀)을 PNG에 넣을 RGB(3바이트/픽셀)로 바꿉니다."""
    n = width * height
    if len(buf) < n * 4:
        raise BridgeError("픽셀 데이터가 모자라요.")
    src = memoryview(buf)[: n * 4]
    out = bytearray(n * 3)
    out[0::3] = src[2::4]
    out[1::3] = src[1::4]
    out[2::3] = src[0::4]
    return bytes(out)


def png_encode(width, height, rgb):
    """RGB 바이트(위→아래, 3바이트/픽셀)를 표준 zlib만으로 PNG 파일 바이트로 만듭니다."""
    stride = width * 3
    if len(rgb) != stride * height:
        raise BridgeError("PNG로 만들 픽셀 크기가 맞지 않아요.")
    raw = bytearray((stride + 1) * height)
    mv = memoryview(rgb)
    for y in range(height):
        start = y * (stride + 1)
        raw[start] = 0  # 필터 없음
        raw[start + 1:start + 1 + stride] = mv[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8비트 RGB
    return (b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(bytes(raw), 6)) +
            chunk(b"IEND", b""))


# ---------------------------------------------------------------------------
# 연결 코드 (한 번 만들면 이 PC에 저장되어 다음부터 그대로 씁니다)
# ---------------------------------------------------------------------------
def code_file_path():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "PCBridge", "code.txt")


def normalize_flat(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def new_code():
    return "".join(secrets.choice(CODE_CHARS) for _ in range(CODE_LEN))


def load_or_create_code(path=None):
    path = path or code_file_path()
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                c = normalize_flat(f.read())
            if re.fullmatch(r"[a-z0-9]{20}", c):
                return c
    except Exception:
        pass
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    c = new_code()
    with open(path, "w", encoding="ascii") as f:
        f.write(c + "\n")
    return c


def format_code(flat):
    if len(flat) == CODE_LEN:
        return "-".join(flat[i:i + 4] for i in range(0, CODE_LEN, 4))
    return flat


# ---------------------------------------------------------------------------
# 키 이름 → 윈도우 가상 키 코드 (PowerShell 버전과 같은 표)
# ---------------------------------------------------------------------------
KEY_NAMES = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "backspace": 0x08, "bksp": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "apps": 0x5D,
    "capslock": 0x14, "printscreen": 0x2C, "prtsc": 0x2C, "pause": 0x13,
    "numlock": 0x90, "scrolllock": 0x91,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "-": 0xBD, "=": 0xBB, ",": 0xBC, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, ";": 0xBA, "'": 0xDE,
}


def vk_code(name):
    n = (name or "").strip().lower()
    if n in KEY_NAMES:
        return KEY_NAMES[n]
    if len(n) == 1:
        code = ord(n.upper())
        if 65 <= code <= 90 or 48 <= code <= 57:
            return code
    raise BridgeError("키 이름을 모르겠어요: %s" % name)


# ---------------------------------------------------------------------------
# 콘솔 출력
# ---------------------------------------------------------------------------
def current_user():
    name = os.environ.get("USERNAME") or os.environ.get("USER")
    if name:
        return name
    try:
        return getpass.getuser()
    except Exception:
        return ""


def log(text, color="gray"):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), text)
    try:
        print(line, flush=True)
    except Exception:
        pass


def print_banner(display_code):
    print("")
    print("  ==================================================")
    print("     피클 PC 브리지가 준비됐어요!")
    print("")
    print("     연결 코드:  " + display_code)
    print("  ==================================================")
    print("")
    print("  1) 연결 코드를 복사해서 피클과의 채팅에 붙여넣어 보내세요.")
    print("     (복사도 자동으로 됐어요. Ctrl+V 로 붙여넣으면 됩니다.)")
    print("  2) 피클이 보낸 명령은 여기에 하나씩 표시됩니다.")
    print("  3) 끄려면 이 검은 창을 닫으면 됩니다.")
    print("")


# ---------------------------------------------------------------------------
# HTTP (ntfy.sh 중계)
# ---------------------------------------------------------------------------
def http_request(method, url, data=None, headers=None, timeout=30):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    return urllib.request.urlopen(req, timeout=timeout)


# ---------------------------------------------------------------------------
# 윈도우 실제 기능 (ctypes 로 user32 / gdi32 / kernel32 호출)
# ---------------------------------------------------------------------------
class WindowsPlatform(object):
    """윈도우 Win32 API 로 화면 캡처·마우스·키보드·클립보드를 다룹니다."""

    EXTENDED_VKS = {
        0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E,
        0x5B, 0x5C, 0x5D, 0x90, 0xA3, 0xA5, 0x6F,
    }

    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("이 프로그램은 윈도우에서만 동작합니다.")
        from ctypes import wintypes as wt
        self.wt = wt
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._setup_structs()
        self._setup_prototypes()
        self._init_dpi()

    # -- 구조체와 함수 원형 (64비트에서 포인터가 잘리지 않게 직접 지정) --------
    def _setup_structs(self):
        from ctypes import wintypes as wt
        c = ctypes

        class POINT(c.Structure):
            _fields_ = [("x", wt.LONG), ("y", wt.LONG)]

        class RECT(c.Structure):
            _fields_ = [("left", wt.LONG), ("top", wt.LONG),
                        ("right", wt.LONG), ("bottom", wt.LONG)]

        class MONITORINFOEXW(c.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
                        ("dwFlags", wt.DWORD), ("szDevice", wt.WCHAR * 32)]

        class BITMAPINFOHEADER(c.Structure):
            _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                        ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                        ("biClrImportant", wt.DWORD)]

        class MOUSEINPUT(c.Structure):
            _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                        ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", c.c_size_t)]

        class KEYBDINPUT(c.Structure):
            _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                        ("time", wt.DWORD), ("dwExtraInfo", c.c_size_t)]

        class HARDWAREINPUT(c.Structure):
            _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]

        class INPUTUNION(c.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(c.Structure):
            _fields_ = [("type", wt.DWORD), ("u", INPUTUNION)]

        self.POINT = POINT
        self.RECT = RECT
        self.MONITORINFOEXW = MONITORINFOEXW
        self.BITMAPINFOHEADER = BITMAPINFOHEADER
        self.MOUSINPUT = MOUSEINPUT
        self.KEYBDINPUT = KEYBDINPUT
        self.INPUT = INPUT
        self.MONITORENUMPROC = c.WINFUNCTYPE(
            c.c_int, c.c_void_p, c.c_void_p, c.POINTER(RECT), c.c_ssize_t)

    def _setup_prototypes(self):
        from ctypes import wintypes as wt
        c = ctypes
        p = c.c_void_p
        u, g, k = self.user32, self.gdi32, self.kernel32

        u.SetProcessDPIAware.argtypes = []
        u.SetProcessDPIAware.restype = wt.BOOL
        try:  # 윈도우 10 1703 이전에는 없는 함수라 따로 감쌉니다
            u.SetProcessDpiAwarenessContext.argtypes = [p]
            u.SetProcessDpiAwarenessContext.restype = wt.BOOL
        except Exception:
            pass
        u.SetCursorPos.argtypes = [c.c_int, c.c_int]
        u.SetCursorPos.restype = wt.BOOL
        u.GetCursorPos.argtypes = [c.POINTER(self.POINT)]
        u.GetCursorPos.restype = wt.BOOL
        u.mouse_event.argtypes = [wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, c.c_size_t]
        u.mouse_event.restype = None
        u.SendInput.argtypes = [wt.UINT, c.POINTER(self.INPUT), c.c_int]
        u.SendInput.restype = wt.UINT
        u.LockWorkStation.argtypes = []
        u.LockWorkStation.restype = wt.BOOL
        u.GetDC.argtypes = [p]
        u.GetDC.restype = p
        u.ReleaseDC.argtypes = [p, p]
        u.ReleaseDC.restype = c.c_int
        u.GetSystemMetrics.argtypes = [c.c_int]
        u.GetSystemMetrics.restype = c.c_int
        u.EnumDisplayMonitors.argtypes = [p, p, self.MONITORENUMPROC, c.c_ssize_t]
        u.EnumDisplayMonitors.restype = wt.BOOL
        u.GetMonitorInfoW.argtypes = [p, c.POINTER(self.MONITORINFOEXW)]
        u.GetMonitorInfoW.restype = wt.BOOL
        u.OpenClipboard.argtypes = [p]
        u.OpenClipboard.restype = wt.BOOL
        u.EmptyClipboard.argtypes = []
        u.EmptyClipboard.restype = wt.BOOL
        u.CloseClipboard.argtypes = []
        u.CloseClipboard.restype = wt.BOOL
        u.SetClipboardData.argtypes = [wt.UINT, p]
        u.SetClipboardData.restype = p

        g.CreateCompatibleDC.argtypes = [p]
        g.CreateCompatibleDC.restype = p
        g.CreateCompatibleBitmap.argtypes = [p, c.c_int, c.c_int]
        g.CreateCompatibleBitmap.restype = p
        g.SelectObject.argtypes = [p, p]
        g.SelectObject.restype = p
        g.DeleteObject.argtypes = [p]
        g.DeleteObject.restype = wt.BOOL
        g.DeleteDC.argtypes = [p]
        g.DeleteDC.restype = wt.BOOL
        g.BitBlt.argtypes = [p, c.c_int, c.c_int, c.c_int, c.c_int, p, c.c_int, c.c_int, wt.DWORD]
        g.BitBlt.restype = wt.BOOL
        g.StretchBlt.argtypes = [p, c.c_int, c.c_int, c.c_int, c.c_int,
                                 p, c.c_int, c.c_int, c.c_int, c.c_int, wt.DWORD]
        g.StretchBlt.restype = wt.BOOL
        g.SetStretchBltMode.argtypes = [p, c.c_int]
        g.SetStretchBltMode.restype = c.c_int
        g.SetBrushOrgEx.argtypes = [p, c.c_int, c.c_int, p]
        g.SetBrushOrgEx.restype = wt.BOOL
        g.GetDIBits.argtypes = [p, p, wt.UINT, wt.UINT, p, p, wt.UINT]
        g.GetDIBits.restype = c.c_int

        k.GlobalAlloc.argtypes = [wt.UINT, c.c_size_t]
        k.GlobalAlloc.restype = p
        k.GlobalLock.argtypes = [p]
        k.GlobalLock.restype = p
        k.GlobalUnlock.argtypes = [p]
        k.GlobalUnlock.restype = wt.BOOL
        k.GlobalFree.argtypes = [p]
        k.GlobalFree.restype = p
        k.GetStdHandle.argtypes = [wt.DWORD]
        k.GetStdHandle.restype = p
        k.GetConsoleMode.argtypes = [p, c.POINTER(wt.DWORD)]
        k.GetConsoleMode.restype = wt.BOOL
        k.SetConsoleMode.argtypes = [p, wt.DWORD]
        k.SetConsoleMode.restype = wt.BOOL
        k.SetConsoleTitleW.argtypes = [wt.LPCWSTR]
        k.SetConsoleTitleW.restype = wt.BOOL

    def _init_dpi(self):
        """모니터 배율(125%, 150%)과 관계없이 실제 픽셀 좌표로 다루게 해 줍니다."""
        try:
            ptr_bits = 8 * ctypes.sizeof(ctypes.c_void_p)
            ctx = ctypes.c_void_p(-4 & ((1 << ptr_bits) - 1))
            if self.user32.SetProcessDpiAwarenessContext(ctx):
                return
        except Exception:
            pass
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
            return
        except Exception:
            pass
        try:
            self.user32.SetProcessDPIAware()
        except Exception:
            pass

    # -- 콘솔 꾸미기 ---------------------------------------------------------
    def prepare_console(self):
        try:
            self.kernel32.SetConsoleTitleW("피클 PC 브리지")
        except Exception:
            pass
        try:
            h = self.kernel32.GetStdHandle(0xFFFFFFF6)  # STD_INPUT_HANDLE
            mode = self.wt.DWORD()
            if self.kernel32.GetConsoleMode(h, ctypes.byref(mode)):
                # 빠른 편집(QuickEdit) 끔: 창을 잘못 눌러도 입력이 멈추지 않게
                mode.value = (mode.value & ~0x0040) | 0x0080
                self.kernel32.SetConsoleMode(h, mode.value)
        except Exception:
            pass

    def set_title(self, text):
        try:
            self.kernel32.SetConsoleTitleW(text)
        except Exception:
            pass

    # -- 모니터 --------------------------------------------------------------
    def monitors(self):
        found = []

        def callback(hmon, hdc, lprc, lparam):
            info = self.MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(self.MONITORINFOEXW)
            if self.user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                found.append({
                    "device": info.szDevice,
                    "primary": bool(info.dwFlags & 1),
                    "x": int(r.left), "y": int(r.top),
                    "w": int(r.right - r.left), "h": int(r.bottom - r.top),
                })
            return 1

        try:
            proc = self.MONITORENUMPROC(callback)
            self.user32.EnumDisplayMonitors(None, None, proc, 0)
        except Exception:
            found = []

        if not found:
            w = self.user32.GetSystemMetrics(0)
            h = self.user32.GetSystemMetrics(1)
            found = [{"device": "DISPLAY1", "primary": True, "x": 0, "y": 0, "w": w, "h": h}]

        # 주 모니터를 맨 앞(1번)으로: PowerShell 판의 Screen.AllScreens[0] 과 같게
        found.sort(key=lambda m: 0 if m["primary"] else 1)
        out = []
        for i, m in enumerate(found, 1):
            out.append({"index": i, "device": m["device"], "primary": m["primary"],
                        "x": m["x"], "y": m["y"], "w": m["w"], "h": m["h"]})

        vx = self.user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
        vy = self.user32.GetSystemMetrics(77)
        vw = self.user32.GetSystemMetrics(78)
        vh = self.user32.GetSystemMetrics(79)
        if vw <= 0 or vh <= 0:
            x0 = min(m["x"] for m in out)
            y0 = min(m["y"] for m in out)
            x1 = max(m["x"] + m["w"] for m in out)
            y1 = max(m["y"] + m["h"] for m in out)
            vx, vy, vw, vh = x0, y0, x1 - x0, y1 - y0
        return {"monitors": out, "virtual": {"x": vx, "y": vy, "w": vw, "h": vh}}

    # -- 화면 캡처 -----------------------------------------------------------
    def capture(self, x, y, src_w, src_h, maxw):
        """x,y에서 src_w x src_h 만큼 화면을 찍어 maxw 이하로 줄이고 RGB 바이트로 돌려줍니다."""
        nw, nh = fit_size(src_w, src_h, maxw)
        user32, gdi32 = self.user32, self.gdi32
        SRCCOPY = 0x00CC0020
        CAPTUREBLT = 0x40000000
        HALFTONE = 4

        hdc_screen = user32.GetDC(None)
        if not hdc_screen:
            raise BridgeError("화면을 가져오지 못했어요.")
        hdc_mem = None
        hbmp = None
        old = None
        try:
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, nw, nh)
            if not hdc_mem or not hbmp:
                raise BridgeError("화면 캡처 준비에 실패했어요.")
            old = gdi32.SelectObject(hdc_mem, hbmp)
            if nw == int(src_w) and nh == int(src_h):
                ok = gdi32.BitBlt(hdc_mem, 0, 0, nw, nh, hdc_screen, int(x), int(y),
                                  SRCCOPY | CAPTUREBLT)
            else:
                # Win32 StretchBlt 로 줄여서 순수 파이썬 픽셀 반복을 피합니다.
                gdi32.SetStretchBltMode(hdc_mem, HALFTONE)
                gdi32.SetBrushOrgEx(hdc_mem, 0, 0, None)
                ok = gdi32.StretchBlt(hdc_mem, 0, 0, nw, nh, hdc_screen,
                                      int(x), int(y), int(src_w), int(src_h),
                                      SRCCOPY | CAPTUREBLT)
            if not ok:
                raise BridgeError("화면 캡처에 실패했어요 (오류 %d)." % ctypes.get_last_error())

            # GetDIBits 는 비트맵이 DC에 선택되어 있지 않아야 합니다.
            gdi32.SelectObject(hdc_mem, old)
            old = None

            bih = self.BITMAPINFOHEADER()
            bih.biSize = ctypes.sizeof(self.BITMAPINFOHEADER)
            bih.biWidth = nw
            bih.biHeight = -nh  # 음수: 위에서 아래 순서
            bih.biPlanes = 1
            bih.biBitCount = 32
            bih.biCompression = 0  # BI_RGB
            buf = ctypes.create_string_buffer(nw * nh * 4)
            lines = gdi32.GetDIBits(hdc_mem, hbmp, 0, nh, buf, ctypes.byref(bih), 0)
            if lines == 0:
                raise BridgeError("화면 픽셀을 읽지 못했어요.")

            rgb = bgra_to_rgb(buf.raw, nw, nh)
            return {"width": nw, "height": nh, "srcWidth": int(src_w),
                    "srcHeight": int(src_h), "rgb": rgb}
        finally:
            try:
                if old:
                    gdi32.SelectObject(hdc_mem, old)
                if hbmp:
                    gdi32.DeleteObject(hbmp)
                if hdc_mem:
                    gdi32.DeleteDC(hdc_mem)
            finally:
                user32.ReleaseDC(None, hdc_screen)

    # -- 마우스 --------------------------------------------------------------
    def cursor(self):
        pt = self.POINT()
        self.user32.GetCursorPos(ctypes.byref(pt))
        return "%d,%d" % (pt.x, pt.y)

    def move(self, x, y):
        self.user32.SetCursorPos(int(x), int(y))

    def mouse_button(self, button, down):
        b = (button or "left").lower()
        if b == "right":
            flag = 0x0008 if down else 0x0010
        elif b == "middle":
            flag = 0x0020 if down else 0x0040
        else:
            flag = 0x0002 if down else 0x0004
        self.user32.mouse_event(flag, 0, 0, 0, 0)

    def wheel(self, dy, dx):
        if dy:
            self.user32.mouse_event(0x0800, 0, 0, (int(dy) * 120) & 0xFFFFFFFF, 0)
        if dx:
            self.user32.mouse_event(0x1000, 0, 0, (int(dx) * 120) & 0xFFFFFFFF, 0)

    # -- 키보드 --------------------------------------------------------------
    def send_vk(self, vk, up):
        vk = int(vk) & 0xFFFF
        inp = self.INPUT()
        inp.type = 1  # INPUT_KEYBOARD
        inp.u.ki.wVk = vk
        inp.u.ki.wScan = 0
        flags = 0x0002 if up else 0x0000  # KEYEVENTF_KEYUP
        if vk in self.EXTENDED_VKS:
            flags |= 0x0001  # KEYEVENTF_EXTENDEDKEY
        inp.u.ki.dwFlags = flags
        inp.u.ki.time = 0
        inp.u.ki.dwExtraInfo = 0
        self.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(self.INPUT))

    def type_text(self, text, delay_ms):
        """글자를 유니코드(KEYEVENTF_UNICODE)로 입력합니다. 한글·이모지도 됩니다."""
        data = text.encode("utf-16-le")
        n = len(data) // 2
        if n == 0:
            return
        units = struct.unpack("<%dH" % n, data)  # 이모지 등은 UTF-16 두 칸으로 나뉨
        arr = (self.INPUT * 2)()
        for unit in units:
            arr[0].type = 1
            arr[0].u.ki.wVk = 0
            arr[0].u.ki.wScan = unit
            arr[0].u.ki.dwFlags = 0x0004  # KEYEVENTF_UNICODE
            arr[0].u.ki.time = 0
            arr[0].u.ki.dwExtraInfo = 0
            arr[1].type = 1
            arr[1].u.ki.wVk = 0
            arr[1].u.ki.wScan = unit
            arr[1].u.ki.dwFlags = 0x0004 | 0x0002  # UNICODE | KEYUP
            arr[1].u.ki.time = 0
            arr[1].u.ki.dwExtraInfo = 0
            self.user32.SendInput(2, arr, ctypes.sizeof(self.INPUT))
            if delay_ms > 0:
                time.sleep(delay_ms / 1000.0)

    # -- 클립보드 ------------------------------------------------------------
    def set_clipboard(self, text):
        """텍스트를 클립보드에 넣습니다. 성공하면 True."""
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        u, k = self.user32, self.kernel32
        opened = False
        for _ in range(10):
            if u.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.05)
        if not opened:
            return False
        try:
            u.EmptyClipboard()
            data = (text + "\0").encode("utf-16-le")
            hmem = k.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not hmem:
                return False
            ptr = k.GlobalLock(hmem)
            if not ptr:
                k.GlobalFree(hmem)
                return False
            ctypes.memmove(ptr, data, len(data))
            k.GlobalUnlock(hmem)
            if not u.SetClipboardData(CF_UNICODETEXT, hmem):
                k.GlobalFree(hmem)
                return False
            return True
        except Exception:
            return False
        finally:
            try:
                u.CloseClipboard()
            except Exception:
                pass

    # -- 기타 ----------------------------------------------------------------
    def lock(self):
        return bool(self.user32.LockWorkStation())

    def open(self, target, args=None):
        if args not in (None, ""):
            parts = [p.strip('"') for p in shlex.split(str(args), posix=False)]
            subprocess.Popen([target] + parts)
        else:
            os.startfile(target)


# ---------------------------------------------------------------------------
# 명령 처리 (윈도우/시험용 플랫폼 어느 쪽에서도 똑같이 동작)
# ---------------------------------------------------------------------------
class Bridge(object):
    def __init__(self, platform, code, relay=RELAY_BASE):
        self.platform = platform
        self.relay = relay.rstrip("/")
        self.code_flat = normalize_flat(code)
        self.topic_cmd = "pcb-%s-c" % self.code_flat
        self.topic_res = "pcb-%s-r" % self.code_flat
        self.last_id = str(int(time.time()))
        self.seen = {}
        self.current_id = ""

    # -- 결과 보내기 ---------------------------------------------------------
    def send_result(self, result, att=None):
        """att = (파일명, content-type, 바이트) 이면 PUT 첨부로, 아니면 POST 본문으로 보냅니다."""
        text = ascii_json(result)
        url = "%s/%s" % (self.relay, self.topic_res)
        tries = 0
        while True:
            try:
                if att:
                    filename, content_type, blob = att
                    headers = {"Filename": filename, "Message": text,
                               "Content-Type": content_type}
                    with http_request("PUT", url, blob, headers, timeout=90) as r:
                        r.read()
                else:
                    with http_request("POST", url, text.encode("utf-8"),
                                      {"Content-Type": "text/plain; charset=utf-8"},
                                      timeout=25) as r:
                        r.read()
                return
            except urllib.error.HTTPError as e:
                tries += 1
                if tries >= 5 or e.code not in (429, 500, 502, 503, 504):
                    raise
                time.sleep(3)
            except Exception:
                tries += 1
                if tries >= 5:
                    raise
                time.sleep(3)

    def send_hello(self):
        try:
            mons = self.platform.monitors()
            hello = {
                "bridge": "hello",
                "version": VERSION,
                "host": os.environ.get("COMPUTERNAME") or socket.gethostname(),
                "screens": len(mons.get("monitors") or []),
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            text = ascii_json(hello)
            with http_request("POST", "%s/%s" % (self.relay, self.topic_res),
                              text.encode("utf-8"),
                              {"Content-Type": "text/plain; charset=utf-8"},
                              timeout=25) as r:
                r.read()
        except Exception as e:
            log("처음 연결 확인 실패(곧 다시 시도합니다): %s" % e, "yellow")

    # -- 화면 캡처 -----------------------------------------------------------
    def _screenshot(self, cmd):
        mons = self.platform.monitors()
        monitors = mons.get("monitors") or []
        mon = cmd.get("monitor", "1")
        mon = "1" if mon is None or mon == "" else str(mon).lower()
        quality = to_int(cmd.get("quality"), 75)
        if quality < 30:
            quality = 30
        if quality > 95:
            quality = 95
        maxw = to_int(cmd.get("maxw"), 1280)

        if mon == "all":
            v = mons.get("virtual") or {}
            x, y, w, h = v.get("x", 0), v.get("y", 0), v.get("w", 0), v.get("h", 0)
            label = "all"
        elif mon == "primary":
            primary = None
            for m in monitors:
                if m.get("primary"):
                    primary = m
                    break
            if primary is None and monitors:
                primary = monitors[0]
            if primary is None:
                raise BridgeError("모니터를 찾지 못했어요.")
            x, y, w, h = primary["x"], primary["y"], primary["w"], primary["h"]
            label = 1
        else:
            try:
                idx = int(mon)
            except Exception:
                raise BridgeError("모니터 번호가 맞지 않아요. 1~%d 중에서 고르세요." % len(monitors))
            if idx < 1 or idx > len(monitors):
                raise BridgeError("모니터 번호가 맞지 않아요. 1~%d 중에서 고르세요." % len(monitors))
            m = monitors[idx - 1]
            x, y, w, h = m["x"], m["y"], m["w"], m["h"]
            label = idx

        cap = self.platform.capture(x, y, w, h, maxw)
        png = png_encode(cap["width"], cap["height"], cap["rgb"])
        data = {
            "monitor": label,
            "width": cap["width"],
            "height": cap["height"],
            "quality": quality,
            "format": "png",
            "srcWidth": cap["srcWidth"],
            "srcHeight": cap["srcHeight"],
        }
        return data, png

    # -- 키보드 --------------------------------------------------------------
    def _key_combo(self, combo):
        parts = [p.strip() for p in str(combo).split("+") if p.strip() != ""]
        if not parts:
            raise BridgeError("누를 키가 없어요.")
        vks = [vk_code(p) for p in parts]
        for vk in vks:
            self.platform.send_vk(vk, False)
            time.sleep(0.015)
        time.sleep(0.04)
        for vk in reversed(vks):
            self.platform.send_vk(vk, True)
            time.sleep(0.015)

    def _type_text(self, cmd):
        if cmd.get("text") is None:
            raise BridgeError("text 가 비었어요.")
        text = str(cmd["text"])
        method = str(cmd.get("method") or "unicode").lower()

        if method == "paste":
            if not self.platform.set_clipboard(text):
                raise BridgeError("클립보드에 넣지 못했어요.")
            time.sleep(0.25)
            self._key_combo("ctrl+v")
            return {"method": "paste", "chars": len(text)}

        delay = to_int(cmd.get("delay"), 12)
        if delay < 0:
            delay = 0
        if delay > 200:
            delay = 200
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        buf = []

        def flush():
            if buf:
                self.platform.type_text("".join(buf), delay)
                del buf[:]

        for ch in text:
            if ch == "\n":
                flush()
                self._key_combo("enter")
            elif ch == "\t":
                flush()
                self._key_combo("tab")
            else:
                buf.append(ch)
        flush()
        return {"method": "unicode", "chars": len(text)}

    # -- 명령 하나 실행 ------------------------------------------------------
    def run_command(self, cmd):
        """명령 하나를 실행해 (data, 첨부 or None) 을 돌려줍니다. 첨부 = (파일명, content-type, 바이트)."""
        name = str(cmd.get("cmd") or "").lower()

        if name == "ping":
            mons = self.platform.monitors()
            return {
                "host": os.environ.get("COMPUTERNAME") or socket.gethostname(),
                "user": current_user(),
                "version": VERSION,
                "screens": len(mons.get("monitors") or []),
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            }, None

        if name == "monitors":
            return self.platform.monitors(), None

        if name == "screenshot":
            data, png = self._screenshot(cmd)
            return data, ("shot.png", "image/png", png)

        if name == "move":
            if cmd.get("x") is None or cmd.get("y") is None:
                raise BridgeError("x, y 좌표가 필요해요.")
            x, y = to_int(cmd.get("x"), 0), to_int(cmd.get("y"), 0)
            self.platform.move(x, y)
            time.sleep(0.03)
            return {"x": x, "y": y, "cursor": self.platform.cursor()}, None

        if name == "click":
            btn = str(cmd.get("button") or "left").lower()
            count = to_int(cmd.get("count"), 1)
            if count < 1:
                count = 1
            if count > 5:
                count = 5
            if cmd.get("x") is not None and cmd.get("y") is not None:
                self.platform.move(to_int(cmd.get("x"), 0), to_int(cmd.get("y"), 0))
                time.sleep(0.06)
            for i in range(count):
                self.platform.mouse_button(btn, True)
                time.sleep(0.04)
                self.platform.mouse_button(btn, False)
                if i < count - 1:
                    time.sleep(0.07)
            return {"button": btn, "count": count, "cursor": self.platform.cursor()}, None

        if name == "drag":
            for k in ("x1", "y1", "x2", "y2"):
                if cmd.get(k) is None:
                    raise BridgeError("x1, y1, x2, y2 좌표가 필요해요.")
            x1, y1 = to_int(cmd.get("x1"), 0), to_int(cmd.get("y1"), 0)
            x2, y2 = to_int(cmd.get("x2"), 0), to_int(cmd.get("y2"), 0)
            btn = str(cmd.get("button") or "left").lower()
            ms = to_int(cmd.get("ms"), 400)
            if ms < 60:
                ms = 60
            if ms > 5000:
                ms = 5000
            self.platform.move(x1, y1)
            time.sleep(0.08)
            self.platform.mouse_button(btn, True)
            time.sleep(0.08)
            steps = int(ms / 20)
            if steps < 5:
                steps = 5
            for i in range(1, steps + 1):
                px = int(round(x1 + (x2 - x1) * i / float(steps)))
                py = int(round(y1 + (y2 - y1) * i / float(steps)))
                self.platform.move(px, py)
                time.sleep(0.02)
            time.sleep(0.08)
            self.platform.mouse_button(btn, False)
            return {"from": "%d,%d" % (x1, y1), "to": "%d,%d" % (x2, y2),
                    "cursor": self.platform.cursor()}, None

        if name == "scroll":
            dy = to_int(cmd.get("dy"), 0)
            dx = to_int(cmd.get("dx"), 0)
            if cmd.get("x") is not None and cmd.get("y") is not None:
                self.platform.move(to_int(cmd.get("x"), 0), to_int(cmd.get("y"), 0))
                time.sleep(0.06)
            self.platform.wheel(dy, dx)
            return {"dy": dy, "dx": dx, "cursor": self.platform.cursor()}, None

        if name == "type":
            return self._type_text(cmd), None

        if name == "key":
            keys = cmd.get("keys")
            if keys is None:
                keys = cmd.get("key")
            keys = "" if keys is None else str(keys)
            if keys.strip() == "":
                raise BridgeError("누를 키(keys)가 필요해요.")
            combos = [c.strip() for c in keys.split(",") if c.strip() != ""]
            for c in combos:
                self._key_combo(c)
                time.sleep(0.06)
            return {"keys": combos}, None

        if name == "open":
            target = str(cmd.get("target") or "").strip()
            if target == "":
                raise BridgeError("열 대상(target)이 필요해요.")
            self.platform.open(target, cmd.get("args"))
            return {"opened": target}, None

        if name == "wait":
            sec = to_float(cmd.get("seconds"), 1.0)
            if sec < 0:
                sec = 0
            if sec > 60:
                sec = 60
            time.sleep(sec)
            return {"waited": sec}, None

        if name == "lock":
            return {"locked": bool(self.platform.lock())}, None

        if name == "batch":
            steps = cmd.get("steps") or []
            if isinstance(steps, dict):
                steps = [steps]
            arr = []
            for n, st in enumerate(steps, 1):
                if not isinstance(st, dict):
                    raise BridgeError("단계 %d 형식이 잘못됐어요." % n)
                try:
                    data, _att = self.run_command(st)
                except Exception as e:
                    raise BridgeError("단계 %d(%s) 실패: %s" % (n, st.get("cmd"), e))
                arr.append({"step": str(st.get("cmd")), "data": data})
            data = {"count": len(arr), "results": arr}
            att = None
            shot = cmd.get("shot")
            if shot is not None and shot is not False and str(shot).lower() not in ("", "false"):
                shot_cmd = {"monitor": "1", "maxw": 1280, "quality": 75}
                if isinstance(shot, dict):
                    shot_cmd.update(shot)
                sdata, png = self._screenshot(shot_cmd)
                data["shot"] = sdata
                att = ("shot.png", "image/png", png)
            return data, att

        raise BridgeError("모르는 명령이에요: %s" % name)

    # -- 받은 메시지 하나 처리 ------------------------------------------------
    def handle_envelope(self, env_text):
        """ntfy SSE data 한 줄을 처리합니다. 보낼 결과가 있으면 (result, 첨부) 를, 아니면 None."""
        try:
            env = json.loads(env_text)
        except Exception:
            return None
        if not isinstance(env, dict):
            return None
        if env.get("event") != "message":
            return None
        if env.get("id"):
            self.last_id = str(env["id"])
        msg = env.get("message")
        if not msg:
            return None
        try:
            cmd = json.loads(msg)
        except Exception:
            return None
        if not isinstance(cmd, dict) or "cmd" not in cmd:
            return None

        cid = "" if cmd.get("id") is None else str(cmd["id"])
        if cid:
            if cid in self.seen:
                return None
            self.seen[cid] = 1
            if len(self.seen) > 300:
                self.seen = {cid: 1}
        self.current_id = cid

        cname = str(cmd.get("cmd"))
        log("명령 받음: " + cname, "white")
        att = None
        try:
            data, att = self.run_command(cmd)
            result = {"re": cid, "ok": True, "data": data}
            log("  완료: " + cname, "gray")
        except Exception as e:
            message = str(e) or e.__class__.__name__
            result = {"re": cid, "ok": False, "error": message}
            att = None
            log("실패: " + message, "yellow")
        return result, att

    # -- 무한 루프: ntfy 명령 방을 SSE로 듣는다 -------------------------------
    def run(self):
        self.send_hello()
        backoff = 2
        while True:
            try:
                url = "%s/%s/sse?since=%s" % (self.relay, self.topic_cmd, self.last_id)
                req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                           "Accept": "text/event-stream"})
                with urllib.request.urlopen(req, timeout=90) as r:
                    backoff = 2
                    self.platform.set_title("피클 PC 브리지 — 연결됨")
                    log("피클과 연결됐어요. 명령을 기다리는 중...", "green")
                    for raw in r:
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if not payload:
                            continue
                        out = self.handle_envelope(payload)
                        if out is not None:
                            result, att = out
                            try:
                                self.send_result(result, att)
                            except Exception as e:
                                log("결과를 보내지 못했어요: %s" % e, "yellow")
                log("연결이 잠시 끊겨서 다시 연결합니다...", "yellow")
            except KeyboardInterrupt:
                raise
            except Exception as e:
                log("연결이 잠시 끊겨서 다시 연결합니다... (%s)" % e, "yellow")
                self.platform.set_title("피클 PC 브리지 — 연결 중...")
            time.sleep(backoff)
            if backoff < 8:
                backoff += 2


# ---------------------------------------------------------------------------
# 시작
# ---------------------------------------------------------------------------
def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if os.name != "nt":
        print("이 프로그램은 윈도우 PC에서 실행하는 프로그램입니다.")
        return 1

    try:
        platform = WindowsPlatform()
    except Exception as e:
        print("윈도우 기능을 준비하지 못했어요: %s" % e)
        return 1

    platform.prepare_console()
    flat = load_or_create_code()
    display = format_code(flat)
    print_banner(display)

    copied = False
    try:
        copied = platform.set_clipboard(display)
    except Exception:
        copied = False
    if not copied:
        print("  (클립보드 복사는 안 됐어요. 위 연결 코드를 직접 선택해서 복사하세요.)")
        print("")

    bridge = Bridge(platform, flat)
    try:
        bridge.run()
    except KeyboardInterrupt:
        print("")
        print("  브리지를 껐어요. 수고하셨습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
