"""Capture d'écran de la fenêtre VMware (Windows) + raccourci global Ctrl+S.

Capture :
- fenêtre VMware (au premier plan, sinon la plus grande) -> PrintWindow : la fenêtre se dessine
  elle-même, même cachée, sans ce qui est posé dessus ;
- si PrintWindow rend une image vide (accélération 3D…) -> on copie sa zone de l'écran ;
- VMware introuvable -> écran entier.

Ctrl+S (ajouter une capture) et Ctrl+X (envoyer les captures) sont interceptés SEULEMENT quand
une fenêtre VMware est au premier plan : la VM ne les reçoit pas. Partout ailleurs (Word,
éditeur…), ils gardent leur rôle normal (Enregistrer, Couper). Dans Responder H, Tkinter s'en charge.

Mode « touches simples » (SOLO_KEYS) : les mêmes actions sur une seule touche, sans Ctrl —
Q envoie la question audio, A capture, \\ envoie les captures, Z demande une autre solution.
Tant qu'il est allumé, ces quatre touches ne sont plus tapables : Ctrl+Alt+Q l'allume et
l'éteint depuis n'importe où, y compris depuis la VM.
"""

from __future__ import annotations

import ctypes
import io
import os
import threading
from ctypes import wintypes as W
from typing import Callable

from PIL import Image, ImageGrab

from global_keys import HOOKPROC, KBDLLHOOKSTRUCT, WH_KEYBOARD_LL, WM_KEYDOWN, WM_QUIT, WM_SYSKEYDOWN

# Programmes VMware dont la fenêtre affiche une machine virtuelle
VMWARE_EXES = {"vmware.exe", "vmplayer.exe", "vmrc.exe", "vmware-view.exe", "horizon-client.exe"}
MAX_SIDE = 2400  # au-delà, l'image est réduite (le texte reste lisible, l'envoi est plus rapide)

WM_KEYUP, WM_SYSKEYUP, WM_TIMER = 0x0101, 0x0105, 0x0113
VK_S, VK_X, VK_Z = ord("S"), ord("X"), ord("Z")
# Ctrl+S : ajoute une capture · Ctrl+X : envoie la pile · Ctrl+Z : redemande une AUTRE solution
# pour la dernière analyse, sans reprendre de capture
HOTKEYS = {VK_S: "capture", VK_X: "send", VK_Z: "second"}
# Mode « touches simples » (self.solo) : les mêmes actions SANS Ctrl, pour aller plus vite.
#   Q = Ctrl+E (envoyer la question audio) · A = Ctrl+S · \ = Ctrl+X · Z = Ctrl+Z
# Tant qu'il est allumé, ces quatre touches sont avalées : on ne peut plus les taper ailleurs.
VK_Q, VK_A, VK_BACKSLASH = ord("Q"), ord("A"), 0xDC
SOLO_KEYS = {VK_Q: "audio", VK_A: "capture", VK_BACKSLASH: "send", VK_Z: "second"}
SOLO_LABEL = "Q A \\ Z"
TOGGLE_LABEL = "Ctrl+Alt+Q"  # allume / éteint le mode, même depuis la VM
VK_ALT = 0x12
VK_CTRLS = (0x11, 0xA2, 0xA3)            # Ctrl, Ctrl gauche, Ctrl droit
VK_OTHER_MODS = (0x10, 0x12, 0x5B, 0x5C)  # Shift, Alt, Windows gauche/droite
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_EXTENDED_FRAME_BOUNDS = 9
PW_RENDERFULLCONTENT = 2

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
try:
    _dwmapi = ctypes.WinDLL("dwmapi")
except OSError:
    _dwmapi = None

WNDENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
_user32.EnumWindows.argtypes = [WNDENUMPROC, W.LPARAM]
_user32.GetForegroundWindow.restype = W.HWND
_user32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
_user32.IsWindowVisible.argtypes = [W.HWND]
_user32.IsIconic.argtypes = [W.HWND]
_user32.GetWindowTextLengthW.argtypes = [W.HWND]
_user32.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
_user32.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
_user32.GetAncestor.argtypes = [W.HWND, W.UINT]
_user32.GetAncestor.restype = W.HWND
_user32.PrintWindow.argtypes = [W.HWND, W.HDC, W.UINT]
_user32.GetDC.argtypes = [W.HWND]
_user32.GetDC.restype = W.HDC
_user32.ReleaseDC.argtypes = [W.HWND, W.HDC]
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, W.HINSTANCE, W.DWORD]
_user32.SetWindowsHookExW.restype = W.HHOOK
_user32.CallNextHookEx.argtypes = [W.HHOOK, ctypes.c_int, W.WPARAM, W.LPARAM]
_user32.CallNextHookEx.restype = ctypes.c_ssize_t
_user32.UnhookWindowsHookEx.argtypes = [W.HHOOK]
_user32.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
_user32.PostThreadMessageW.argtypes = [W.DWORD, W.UINT, W.WPARAM, W.LPARAM]
_user32.SetTimer.argtypes = [W.HWND, ctypes.c_size_t, W.UINT, ctypes.c_void_p]
_user32.SetTimer.restype = ctypes.c_size_t
_user32.KillTimer.argtypes = [W.HWND, ctypes.c_size_t]
_kernel32.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
_kernel32.OpenProcess.restype = W.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]
_kernel32.CloseHandle.argtypes = [W.HANDLE]
_kernel32.GetModuleHandleW.argtypes = [W.LPCWSTR]
_kernel32.GetModuleHandleW.restype = W.HMODULE
_kernel32.GetCurrentThreadId.restype = W.DWORD
_gdi32.CreateCompatibleDC.argtypes = [W.HDC]
_gdi32.CreateCompatibleDC.restype = W.HDC
_gdi32.CreateCompatibleBitmap.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.CreateCompatibleBitmap.restype = W.HBITMAP
_gdi32.SelectObject.argtypes = [W.HDC, W.HGDIOBJ]
_gdi32.SelectObject.restype = W.HGDIOBJ
_gdi32.DeleteObject.argtypes = [W.HGDIOBJ]
_gdi32.DeleteDC.argtypes = [W.HDC]
_gdi32.GetDIBits.argtypes = [W.HDC, W.HBITMAP, W.UINT, W.UINT, ctypes.c_void_p, ctypes.c_void_p, W.UINT]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG), ("biPlanes", W.WORD),
        ("biBitCount", W.WORD), ("biCompression", W.DWORD), ("biSizeImage", W.DWORD),
        ("biXPelsPerMeter", W.LONG), ("biYPelsPerMeter", W.LONG), ("biClrUsed", W.DWORD),
        ("biClrImportant", W.DWORD),
    ]


# ------------------------------------------------------------------ fenêtres
_exe_cache: dict[int, str] = {}


def _exe_of(hwnd) -> str:
    pid = W.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value in _exe_cache:
        return _exe_cache[pid.value]
    name = ""
    h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if h:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = W.DWORD(len(buf))
            if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                name = buf.value.rsplit("\\", 1)[-1].lower()
        finally:
            _kernel32.CloseHandle(h)
    if len(_exe_cache) > 500:
        _exe_cache.clear()
    _exe_cache[pid.value] = name
    return name


def window_title(hwnd) -> str:
    n = _user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def is_vmware(hwnd) -> bool:
    return bool(hwnd) and _exe_of(hwnd) in VMWARE_EXES


def vmware_foreground():
    """La fenêtre VMware active, ou None."""
    hwnd = _user32.GetForegroundWindow()
    if hwnd:
        hwnd = _user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT : la fenêtre principale
    return hwnd if is_vmware(hwnd) else None


def _rect(hwnd) -> tuple[int, int, int, int]:
    """Rectangle visible de la fenêtre (sans les bordures invisibles de Windows 10/11)."""
    r = W.RECT()
    if _dwmapi and _dwmapi.DwmGetWindowAttribute(
            W.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) == 0:
        return r.left, r.top, r.right, r.bottom
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def find_vmware():
    """VMware au premier plan, sinon sa plus grande fenêtre visible et non réduite."""
    fg = vmware_foreground()
    if fg:
        return fg
    found = []

    def cb(hwnd, _l):
        if _user32.IsWindowVisible(hwnd) and not _user32.IsIconic(hwnd) and is_vmware(hwnd):
            l, t, r, b = _rect(hwnd)
            if r - l > 200 and b - t > 150:  # pas les petites fenêtres (barre, notifications)
                found.append(((r - l) * (b - t), hwnd))
        return True

    _user32.EnumWindows(WNDENUMPROC(cb), 0)
    return max(found)[1] if found else None


def vmware_minimized() -> bool:
    found = []

    def cb(hwnd, _l):
        if _user32.IsWindowVisible(hwnd) and _user32.IsIconic(hwnd) and is_vmware(hwnd):
            found.append(hwnd)
        return True

    _user32.EnumWindows(WNDENUMPROC(cb), 0)
    return bool(found)


# ------------------------------------------------------------------ capture
def _print_window(hwnd) -> Image.Image | None:
    """La fenêtre se dessine elle-même dans une image (marche même si elle est cachée)."""
    r = W.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        return None
    screen = _user32.GetDC(None)
    mem = _gdi32.CreateCompatibleDC(screen)
    bmp = _gdi32.CreateCompatibleBitmap(screen, w, h)
    old = _gdi32.SelectObject(mem, bmp)
    try:
        if not _user32.PrintWindow(hwnd, mem, PW_RENDERFULLCONTENT):
            return None
        bih = BITMAPINFOHEADER()
        bih.biSize = ctypes.sizeof(bih)
        bih.biWidth, bih.biHeight = w, -h  # hauteur négative : lignes de haut en bas
        bih.biPlanes, bih.biBitCount, bih.biCompression = 1, 32, 0
        buf = ctypes.create_string_buffer(w * h * 4)
        if not _gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bih), 0):
            return None
        img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
    finally:
        _gdi32.SelectObject(mem, old)
        _gdi32.DeleteObject(bmp)
        _gdi32.DeleteDC(mem)
        _user32.ReleaseDC(None, screen)
    # on retire les bordures invisibles (DWM) pour garder la même zone qu'à l'écran
    l, t, rr, b = _rect(hwnd)
    box = (l - r.left, t - r.top, rr - r.left, b - r.top)
    if 0 <= box[0] < box[2] <= w and 0 <= box[1] < box[3] <= h:
        img = img.crop(box)
    return img


def _is_blank(img: Image.Image) -> bool:
    """Image toute noire (ou toute d'une couleur) : PrintWindow n'a pas pu dessiner la VM."""
    small = img.convert("L").resize((64, 40))
    lo, hi = small.getextrema()
    return hi - lo < 8


def capture() -> tuple[Image.Image, str]:
    """Retourne (image, description de ce qui a été capturé)."""
    hwnd = find_vmware()
    if hwnd:
        title = window_title(hwnd) or "VMware"
        front = hwnd == vmware_foreground()
        # PrintWindow d'abord : rien ne se superpose (ni Responder H « Always on top », ni une autre fenêtre)
        img = _print_window(hwnd)
        if img is not None and not _is_blank(img):
            return img, title if front else f"{title} (in the background)"
        # PrintWindow a échoué (accélération 3D…) : on copie sa zone à l'écran
        img = ImageGrab.grab(bbox=_rect(hwnd), all_screens=True)
        return img, title if front else f"{title} (screen area, may be covered)"
    note = "VMware is minimized: full screen" if vmware_minimized() else "VMware not found: full screen"
    return ImageGrab.grab(all_screens=True), note


def to_png(img: Image.Image) -> bytes:
    if max(img.size) > MAX_SIDE:
        img = img.copy()
        img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


# ------------------------------------------------------------------ Ctrl+S
class CaptureHotkey:
    """`on_key("capture" | "send")` est appelé (depuis un thread à part) quand Ctrl+S / Ctrl+X
    est pressé dans VMware.

    Quand une machine virtuelle a la main sur le clavier, VMware installe son propre crochet
    clavier. Windows appelle d'abord le crochet installé en DERNIER : on réinstalle donc le
    nôtre chaque fois que VMware passe au premier plan, pour voir Ctrl+S avant lui.
    """

    def __init__(self, on_key: Callable[[str], None], anywhere: bool = False, solo: bool = False):
        self.on_key = on_key
        # Mode « touches simples » : Q / A / \ / Z seules, sans Ctrl (voir SOLO_KEYS).
        self.solo = solo
        self._pid = os.getpid()
        # False : Ctrl+S / Ctrl+X ne sont pris que si VMware est au premier plan, et gardent leur
        # rôle normal (Enregistrer, Couper) partout ailleurs.
        # True : ils sont pris DEPUIS N'IMPORTE QUELLE fenêtre — plus d'Enregistrer ni de Couper
        # nulle part tant que Responder H est ouvert.
        self.anywhere = anywhere
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._hook = None
        self._ready = threading.Event()
        self._ctrl = False  # Ctrl suivi par nos propres événements (si VMware masque l'état clavier)
        self._swallow_up = False
        self.ok = False
        self._proc = HOOKPROC(self._hook_proc)  # gardé en mémoire (sinon Python le libère)

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return self.ok
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="CaptureHotkey")
        self._thread.start()
        self._ready.wait(2)
        return self.ok

    def stop(self):
        if self._tid:
            _user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(timeout=2)
        self._thread = None

    # -------------------------------------------------------------- interne
    def _own_window_active(self) -> bool:
        """Responder H lui-même est au premier plan : on y tape du texte, pas des raccourcis."""
        pid = W.DWORD()
        _user32.GetWindowThreadProcessId(_user32.GetForegroundWindow(), ctypes.byref(pid))
        return pid.value == self._pid

    def _in_scope(self) -> bool:
        """Là où nos touches ont le droit d'agir : partout, ou seulement dans VMware."""
        return self.anywhere or vmware_foreground() is not None

    def wants(self, vk: int, ctrl_down: bool) -> str | None:
        """L'action que cette touche déclenche, ou None (elle garde alors son rôle habituel) :
        - avec Ctrl : "capture" (Ctrl+S), "send" (Ctrl+X), "second" (Ctrl+Z) ;
        - Ctrl+Alt+Q : "solo_toggle", le seul raccourci actif même hors de VMware ;
        - sans Ctrl, mode « touches simples » allumé : Q / A / \\ / Z (SOLO_KEYS)."""
        alt = bool(_user32.GetAsyncKeyState(VK_ALT) & 0x8000)
        if ctrl_down and alt and vk == VK_Q:
            return "solo_toggle"  # marche dans les deux sens, même mode éteint
        others = any(_user32.GetAsyncKeyState(k) & 0x8000 for k in VK_OTHER_MODS)
        if ctrl_down:
            if vk not in HOTKEYS or others:
                return None  # Ctrl+Shift+S, Ctrl+Alt+X… : on laisse passer
            return HOTKEYS[vk] if self._in_scope() else None
        # touche seule : seulement si le mode est allumé, sans aucun modificateur,
        # et jamais dans Responder H (sinon on ne pourrait plus écrire dans le contexte)
        if not self.solo or vk not in SOLO_KEYS or others:
            return None
        if self._own_window_active():
            return None
        return SOLO_KEYS[vk] if self._in_scope() else None

    def _hook_proc(self, n_code, w_param, l_param):
        if n_code == 0:
            vk = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents.vkCode
            down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
            if vk in VK_CTRLS:
                self._ctrl = down
            elif vk in HOTKEYS or vk in SOLO_KEYS:
                if down:
                    ctrl = self._ctrl or bool(_user32.GetAsyncKeyState(0x11) & 0x8000)
                    action = self.wants(vk, ctrl)
                    if action:
                        self._swallow_up = vk
                        try:
                            self.on_key(action)
                        except Exception:
                            pass
                        return 1  # la VM ne reçoit pas Ctrl+S / Ctrl+X
                elif self._swallow_up == vk:
                    self._swallow_up = False
                    return 1
        return _user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _install(self):
        if self._hook:
            _user32.UnhookWindowsHookEx(self._hook)
        self._hook = _user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._proc, _kernel32.GetModuleHandleW(None), 0)
        return bool(self._hook)

    def _run(self):
        self._tid = _kernel32.GetCurrentThreadId()
        self.ok = self._install()
        self._ready.set()
        if not self.ok:
            self._tid = 0
            return
        timer = _user32.SetTimer(None, 0, 1000, None)  # vérifie le premier plan chaque seconde
        was_vmware = vmware_foreground() is not None
        msg = W.MSG()
        try:
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_TIMER:
                    now_vmware = vmware_foreground() is not None
                    # VMware réinstalle son crochet chaque fois que la VM reprend le clavier
                    # (clic dans la VM, retour au premier plan) : tant qu'elle est devant, on
                    # repasse devant elle à chaque seconde, pas seulement en arrivant.
                    if now_vmware:
                        self._install()
                    was_vmware = now_vmware
        finally:
            if timer:
                _user32.KillTimer(None, timer)
            if self._hook:
                _user32.UnhookWindowsHookEx(self._hook)
                self._hook = None
            self._tid = 0
