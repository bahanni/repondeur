"""Groupe Responder H + fenêtre de la VM (VMware) : elles se comportent comme une seule application.

· réduire l'une  -> l'autre se réduit aussi
· restaurer l'une (barre des tâches, Alt+Tab…) -> l'autre revient aussi, à sa place
· activer l'une  -> l'autre remonte juste derrière (sans lui voler le focus)

Réagit aux événements Windows (SetWinEventHook) : rien ne tourne en boucle, aucun coût au repos.
"""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes as W
from typing import Callable

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND = 0x0016, 0x0017
WINEVENT_OUTOFCONTEXT, WINEVENT_SKIPOWNTHREAD = 0x0000, 0x0001
OBJID_WINDOW = 0
WM_QUIT = 0x0012
SW_SHOWMINNOACTIVE, SW_SHOWNOACTIVATE = 7, 4
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
GA_ROOT = 2
VMWARE_EXES = {"vmware.exe", "vmplayer.exe", "vmrc.exe", "vmware-view.exe"}

WINEVENTPROC = ctypes.WINFUNCTYPE(None, W.HANDLE, W.DWORD, W.HWND, W.LONG, W.LONG, W.DWORD, W.DWORD)
WNDENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
user32.SetWinEventHook.restype = W.HANDLE
user32.SetWinEventHook.argtypes = [W.DWORD, W.DWORD, W.HMODULE, WINEVENTPROC, W.DWORD, W.DWORD, W.DWORD]
user32.UnhookWinEvent.argtypes = [W.HANDLE]
user32.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
user32.PostThreadMessageW.argtypes = [W.DWORD, W.UINT, W.WPARAM, W.LPARAM]
user32.GetAncestor.restype = W.HWND
user32.GetAncestor.argtypes = [W.HWND, W.UINT]
user32.IsIconic.argtypes = [W.HWND]
user32.IsWindow.argtypes = [W.HWND]
user32.IsWindowVisible.argtypes = [W.HWND]
user32.ShowWindow.argtypes = [W.HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [W.HWND, W.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.UINT]
user32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
user32.GetWindowTextLengthW.argtypes = [W.HWND]
user32.GetWindowPlacement.argtypes = [W.HWND, ctypes.c_void_p]
kernel32.OpenProcess.restype = W.HANDLE
kernel32.GetCurrentThreadId.restype = W.DWORD


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", W.UINT), ("flags", W.UINT), ("showCmd", W.UINT), ("ptMinPosition", W.POINT),
                ("ptMaxPosition", W.POINT), ("rcNormalPosition", W.RECT)]


_exe_cache: dict[int, str] = {}


def _exe(hwnd) -> str:
    pid = W.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value in _exe_cache:
        return _exe_cache[pid.value]
    name = ""
    h = kernel32.OpenProcess(0x1000, False, pid.value)
    if h:
        try:
            buf, size = ctypes.create_unicode_buffer(1024), W.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                name = buf.value.rsplit("\\", 1)[-1].lower()
        finally:
            kernel32.CloseHandle(h)
    if len(_exe_cache) > 300:
        _exe_cache.clear()
    _exe_cache[pid.value] = name
    return name


def find_vm_window():
    """Fenêtre principale de VMware, même réduite (la plus grande, d'après sa taille « normale »)."""
    best, area = None, 0

    def cb(hwnd, _l):
        nonlocal best, area
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) and _exe(hwnd) in VMWARE_EXES:
            wp = WINDOWPLACEMENT()
            wp.length = ctypes.sizeof(wp)
            user32.GetWindowPlacement(hwnd, ctypes.byref(wp))
            r = wp.rcNormalPosition
            a = (r.right - r.left) * (r.bottom - r.top)
            if a > area:
                best, area = hwnd, a
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return best


class WindowGroup:
    """Lie la fenêtre de Responder H (`own_hwnd()`) à celle de la VM."""

    def __init__(self, own_hwnd: Callable[[], int], enabled: Callable[[], bool] = lambda: True):
        self.own_hwnd = own_hwnd
        self.enabled = enabled
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._proc = WINEVENTPROC(self._on_event)  # gardé en mémoire (sinon Python le libère)
        self._quiet_until = 0.0                    # ignore nos propres actions un court instant

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="WindowGroup")
        self._thread.start()

    def stop(self):
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(timeout=2)
        self._thread = None

    # ------------------------------------------------------------ interne
    def _run(self):
        self._tid = kernel32.GetCurrentThreadId()
        flags = WINEVENT_OUTOFCONTEXT
        hooks = [user32.SetWinEventHook(EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND, None, self._proc,
                                        0, 0, flags),
                 user32.SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, self._proc,
                                        0, 0, flags)]
        msg = W.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            for h in hooks:
                if h:
                    user32.UnhookWinEvent(h)
            self._tid = 0

    def _pair(self, hwnd):
        """(fenêtre touchée, sa partenaire) si l'événement concerne le groupe, sinon None."""
        try:
            own = user32.GetAncestor(W.HWND(self.own_hwnd()), GA_ROOT)
        except Exception:
            return None
        if not own or not hwnd:
            return None
        hwnd = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
        if hwnd == own:
            vm = find_vm_window()
            return (own, vm) if vm else None
        if _exe(hwnd) in VMWARE_EXES:
            vm = find_vm_window()
            if vm and hwnd == vm:
                return vm, own
        return None

    def _on_event(self, _hook, event, hwnd, id_obj, _id_child, _thread, _time):
        if id_obj != OBJID_WINDOW or not self.enabled() or time.monotonic() < self._quiet_until:
            return
        try:
            pair = self._pair(hwnd)
            if not pair:
                return
            me, other = pair
            if not user32.IsWindow(other):
                return
            if event == EVENT_SYSTEM_MINIMIZESTART:
                if not user32.IsIconic(other):
                    self._act(lambda: user32.ShowWindow(other, SW_SHOWMINNOACTIVE))
            elif event == EVENT_SYSTEM_MINIMIZEEND:
                if user32.IsIconic(other):
                    # revient à sa place et à sa taille, sans prendre le focus ; puis juste derrière
                    self._act(lambda: (user32.ShowWindow(other, SW_SHOWNOACTIVATE),
                                       user32.SetWindowPos(other, me, 0, 0, 0, 0,
                                                           SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)))
            elif event == EVENT_SYSTEM_FOREGROUND:
                if not user32.IsIconic(other):
                    # la partenaire remonte juste derrière la fenêtre activée : le groupe passe devant
                    self._act(lambda: user32.SetWindowPos(other, me, 0, 0, 0, 0,
                                                          SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE))
        except Exception:
            pass

    def _act(self, fn):
        self._quiet_until = time.monotonic() + 0.35  # nos propres changements ne relancent rien
        fn()
