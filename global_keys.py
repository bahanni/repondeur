"""Touches globales (Windows), même quand une autre fenêtre est active (application d'appel…) :
← → changent la phrase d'attente, ↓ et Ctrl+E envoient tout de suite la question (« Send »).

Ctrl+E est un vrai raccourci Windows (RegisterHotKey) : pendant l'écoute, il est réservé à
Responder H (l'application active ne le reçoit pas). Les flèches, elles, ne sont PAS bloquées.

Les touches ne sont PAS bloquées : l'application active les reçoit normalement. On regarde
seulement si c'est ←, → ou ↓ (rien d'autre n'est lu ni enregistré). Ignorées quand :
- la fenêtre Responder H est elle-même active (Tkinter s'en charge déjà) ;
- Shift, Ctrl, Alt ou Windows est enfoncé (sélection de texte, Win+← pour ranger les fenêtres…).
"""

from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes as W
from typing import Callable

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_SYSKEYDOWN, WM_QUIT, WM_HOTKEY = 0x0100, 0x0104, 0x0012, 0x0312
MOD_CONTROL, MOD_NOREPEAT = 0x0002, 0x4000
SEND_HOTKEY = (MOD_CONTROL, ord("E"), "Ctrl+E")  # raccourci « Send »
_HOTKEY_ID = 1
VK_CONTROL = 0x11
VK_LEFT, VK_RIGHT, VK_DOWN = 0x25, 0x27, 0x28
KEYS = {VK_LEFT: "left", VK_RIGHT: "right", VK_DOWN: "down"}
MODIFIERS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, Windows gauche/droite


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", W.DWORD), ("scanCode", W.DWORD), ("flags", W.DWORD),
        ("time", W.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, W.WPARAM, W.LPARAM)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, W.HINSTANCE, W.DWORD]
_user32.SetWindowsHookExW.restype = W.HHOOK
_user32.CallNextHookEx.argtypes = [W.HHOOK, ctypes.c_int, W.WPARAM, W.LPARAM]
_user32.CallNextHookEx.restype = LRESULT
_user32.UnhookWindowsHookEx.argtypes = [W.HHOOK]
_user32.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
_user32.PostThreadMessageW.argtypes = [W.DWORD, W.UINT, W.WPARAM, W.LPARAM]
_user32.GetForegroundWindow.restype = W.HWND
_user32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_kernel32.GetModuleHandleW.argtypes = [W.LPCWSTR]
_kernel32.GetModuleHandleW.restype = W.HMODULE
_kernel32.GetCurrentThreadId.restype = W.DWORD
_user32.RegisterHotKey.argtypes = [W.HWND, ctypes.c_int, W.UINT, W.UINT]
_user32.RegisterHotKey.restype = W.BOOL
_user32.UnregisterHotKey.argtypes = [W.HWND, ctypes.c_int]


class GlobalArrows:
    """`on_key("left" | "right" | "down")` est appelé (depuis un thread à part) à chaque flèche."""

    def __init__(self, on_key: Callable[[str], None]):
        self.on_key = on_key
        self._pid = os.getpid()
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._ready = threading.Event()
        self.ok = False  # True si le crochet clavier est bien installé
        self.hotkey_ok = False  # True si Ctrl+E a pu être réservé auprès de Windows
        self._proc = HOOKPROC(self._hook)  # gardé en mémoire (sinon Python le libère)

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return self.ok
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="GlobalArrows")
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
        pid = W.DWORD()
        _user32.GetWindowThreadProcessId(_user32.GetForegroundWindow(), ctypes.byref(pid))
        return pid.value == self._pid

    def wants(self, vk: int) -> str | None:
        """"left" / "right" / "down" / "send" si la touche nous concerne, None sinon."""
        mod, key_vk, _ = SEND_HOTKEY
        if vk == key_vk and not self.hotkey_ok:
            # Ctrl+E déjà pris par une autre application : on le repère quand même ici
            ctrl = _user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
            others = any(_user32.GetAsyncKeyState(k) & 0x8000 for k in (0x10, 0x12, 0x5B, 0x5C))
            return "send" if ctrl and not others and not self._own_window_active() else None
        if vk not in KEYS:
            return None
        if any(_user32.GetAsyncKeyState(k) & 0x8000 for k in MODIFIERS):
            return None
        if self._own_window_active():
            return None
        return KEYS[vk]

    def _hook(self, n_code, w_param, l_param):
        # doit rester très rapide : on ne fait que repérer la flèche puis on laisse passer la touche
        if n_code == 0 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
            vk = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents.vkCode
            key = self.wants(vk)
            if key:
                try:
                    self.on_key(key)
                except Exception:
                    pass
        return _user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _run(self):
        self._tid = _kernel32.GetCurrentThreadId()
        hook = _user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, _kernel32.GetModuleHandleW(None), 0)
        self.ok = bool(hook)
        mod, key_vk, _ = SEND_HOTKEY
        self.hotkey_ok = bool(_user32.RegisterHotKey(None, _HOTKEY_ID, mod | MOD_NOREPEAT, key_vk))
        self._ready.set()  # start() rend la main une fois crochet ET raccourci en place
        if not hook and not self.hotkey_ok:
            self._tid = 0
            return
        msg = W.MSG()
        try:
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == _HOTKEY_ID:
                    try:
                        self.on_key("send")
                    except Exception:
                        pass
        finally:
            if self.hotkey_ok:
                _user32.UnregisterHotKey(None, _HOTKEY_ID)
                self.hotkey_ok = False
            if hook:
                _user32.UnhookWindowsHookEx(hook)
            self._tid = 0
