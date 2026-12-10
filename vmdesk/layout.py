"""Écrans et placement des fenêtres : Responder H sur une partie de l'écran, VMware sur le reste.

Les fenêtres de Windows 10/11 ont une bordure invisible de quelques pixels : on la compense
(DwmGetWindowAttribute) pour que les deux fenêtres se touchent exactement, sans trou ni chevauchement.
"""

from __future__ import annotations

import ctypes
import re
import time
from ctypes import wintypes as W
from dataclasses import dataclass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi")
except OSError:
    dwmapi = None

MONITORENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HMONITOR, W.HDC, ctypes.POINTER(W.RECT), W.LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
user32.GetForegroundWindow.restype = W.HWND
user32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
user32.SetWindowPos.argtypes = [W.HWND, W.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.UINT]
user32.ShowWindow.argtypes = [W.HWND, ctypes.c_int]
user32.IsIconic.argtypes = [W.HWND]
user32.IsZoomed.argtypes = [W.HWND]
user32.IsWindowVisible.argtypes = [W.HWND]
user32.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
user32.GetWindowTextLengthW.argtypes = [W.HWND]
user32.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
kernel32.OpenProcess.restype = W.HANDLE

SW_RESTORE = 9
SWP_NOZORDER, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0004, 0x0010, 0x0040


def make_dpi_aware():
    """Coordonnées en vrais pixels (sinon Windows les « met à l'échelle » à 125 %, 150 %…)."""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


# ------------------------------------------------------------------ écrans
class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT), ("dwFlags", W.DWORD),
                ("szDevice", W.WCHAR * 32)]


@dataclass
class Monitor:
    index: int
    device: str
    x: int
    y: int
    w: int
    h: int
    work: tuple[int, int, int, int]  # x, y, w, h sans la barre des tâches
    primary: bool

    @property
    def label(self) -> str:
        return f"Screen {self.index + 1}{' (main)' if self.primary else ''} — {self.w}×{self.h}"


def monitors() -> list[Monitor]:
    found = []

    def cb(hmon, _hdc, _rc, _l):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r, wk = mi.rcMonitor, mi.rcWork
            found.append(Monitor(0, mi.szDevice, r.left, r.top, r.right - r.left, r.bottom - r.top,
                                 (wk.left, wk.top, wk.right - wk.left, wk.bottom - wk.top), bool(mi.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    found.sort(key=lambda m: (not m.primary, m.x, m.y))  # écran principal d'abord, puis de gauche à droite
    for i, m in enumerate(found):
        m.index = i
    return found


def fit_geometry(geometry: str, mons: list[Monitor] | None = None) -> str:
    """Ramène une géométrie Tk « LxH+X+Y » sur un écran branché maintenant.

    Une fenêtre fermée sur un deuxième écran garde sa position ; rebranché sur le seul écran du
    portable, elle se rouvrirait hors du bureau : elle existe, mais on ne la voit nulle part.
    On garde alors sa taille et on la centre sur l'écran principal.
    """
    # Tk écrit une coordonnée négative « +-1500 » (le « -1500 » seul voudrait dire « depuis la
    # bordure droite » : trop ambigu pour être déplacé, on laisse tel quel).
    m = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geometry.strip())
    if not m:
        return geometry
    w, h, x, y = (int(g) for g in m.groups())
    mons = mons if mons is not None else monitors()
    if not mons:
        return geometry

    def grabbable(s: Monitor) -> bool:
        """Assez de barre de titre sur la zone utile de cet écran pour attraper la fenêtre
        (zone utile = sans la barre des tâches, qui recouvrirait la barre de titre)."""
        wx, wy, ww, wh = s.work
        return (min(x + w, wx + ww) - max(x, wx) >= 80
                and min(y + 30, wy + wh) - max(y, wy) >= 10)

    if any(grabbable(s) for s in mons):
        return geometry
    main = next((s for s in mons if s.primary), mons[0])
    wx, wy, ww, wh = main.work
    w, h = min(w, ww), min(h, wh)
    return f"{w}x{h}+{wx + (ww - w) // 2}+{wy + (wh - h) // 2}"


# ------------------------------------------------------------------ fenêtres
def _exe(hwnd) -> str:
    pid = W.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)
    if not h:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), W.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1].lower()
    finally:
        kernel32.CloseHandle(h)
    return ""


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _top_windows():
    out = []

    def cb(hwnd, _l):
        if user32.IsWindowVisible(hwnd) and _title(hwnd):
            out.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def find_responder():
    """Fenêtre principale de Responder H (pas la fenêtre « Contexts »)."""
    return next((h for h in _top_windows() if _title(h) == "Responder H"), None)


VMWARE_EXES = {"vmware.exe", "vmplayer.exe", "vmrc.exe", "vmware-view.exe"}


def find_vmware():
    """La plus grande fenêtre VMware visible."""
    best, area = None, 0
    for h in _top_windows():
        if _exe(h) in VMWARE_EXES:
            r = W.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            a = (r.right - r.left) * (r.bottom - r.top)
            if a > area:
                best, area = h, a
    return best


def window_title(hwnd) -> str:
    return _title(hwnd) if hwnd else ""


def _frame_margins(hwnd) -> tuple[int, int, int, int]:
    """Bordures invisibles (gauche, haut, droite, bas) entre GetWindowRect et le cadre visible."""
    r, f = W.RECT(), W.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    if dwmapi is None or dwmapi.DwmGetWindowAttribute(W.HWND(hwnd), 9, ctypes.byref(f), ctypes.sizeof(f)) != 0:
        return 0, 0, 0, 0
    return f.left - r.left, f.top - r.top, r.right - f.right, r.bottom - f.bottom


def _set_frame(hwnd, x: int, y: int, w: int, h: int):
    ml, mt, mr, mb = _frame_margins(hwnd)
    user32.SetWindowPos(hwnd, None, x - ml, y - mt, w + ml + mr, h + mt + mb,
                        SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW)


def place(hwnd, x: int, y: int, w: int, h: int):
    """Place le cadre VISIBLE de la fenêtre exactement sur (x, y, w, h).

    Limite connue : une fenêtre qui n'est pas « per-monitor DPI aware » (c'est le cas de
    Responder H, déclarée « system DPI aware ») est redimensionnée par Windows quand elle
    arrive sur un écran dont l'échelle diffère de celle du bureau. Sur deux écrans d'échelles
    différentes, elle n'atterrit donc pas exactement là où on la demande ; la fenêtre VMware,
    elle, est posée au pixel près. Corriger cela demande de rendre Responder H per-monitor
    aware (et de mettre son interface à l'échelle nous-mêmes)."""
    if not hwnd:
        return
    if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)  # une fenêtre agrandie ne se déplace pas
    _set_frame(hwnd, x, y, w, h)


def frame_rect(hwnd) -> tuple[int, int, int, int]:
    """Cadre VISIBLE (x, y, largeur, hauteur) : ce que `place` prend en entrée."""
    r = W.RECT()
    user32.GetWindowRect(W.HWND(hwnd), ctypes.byref(r))
    ml, mt, mr, mb = _frame_margins(hwnd)
    return r.left + ml, r.top + mt, (r.right - r.left) - ml - mr, (r.bottom - r.top) - mt - mb


# ------------------------------------------------------------ écran de la VM
# L'écran de la VM est une fenêtre fille de la fenêtre VMware : tout ce qui l'entoure (barre de
# titre, onglets, barres d'outils et d'état) ne fait pas partie de l'image vue dans la VM.
GUEST_CLASSES = ("MKSEmbedded", "VMware.GuestWindow")


def _class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(W.HWND(hwnd), buf, 256)
    return buf.value


def guest_rect(hwnd) -> tuple[int, int, int, int] | None:
    """Rectangle (x, y, largeur, hauteur) de l'écran de la VM, ou None si introuvable
    (VM éteinte, fenêtre de la bibliothèque, autre produit VMware)."""
    found = []

    def cb(child, _l):
        if _class_name(child) in GUEST_CLASSES and user32.IsWindowVisible(child):
            r = W.RECT()
            user32.GetWindowRect(W.HWND(child), ctypes.byref(r))
            found.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
            return False  # les copies imbriquées ont le même rectangle : la première suffit
        return True

    if not hwnd:
        return None
    user32.EnumChildWindows(W.HWND(hwnd), WNDENUMPROC(cb), 0)
    return found[0] if found and found[0][2] > 50 and found[0][3] > 50 else None


# Barres de VMware autour de l'image (titre, onglets, outils, état) : mesurées sur la fenêtre,
# et gardées d'un appel à l'autre, car la mesure n'est possible que quand l'image remplit la
# fenêtre. Valeur de départ relevée sur Workstation 26 avec la barre d'outils et les onglets.
_LAST_CHROME = (4, 152)
_CHROME_MAX = (60, 300)  # au-delà, ce n'est plus une barre : c'est une bande noire


def guest_chrome(hwnd) -> tuple[int, int] | None:
    """Place prise par VMware AUTOUR de l'image de la VM : (largeur, hauteur) en pixels.

    Quand la VM affiche une résolution plus petite que la fenêtre, VMware centre l'image entre
    des bandes noires : l'écart fenêtre − image ne mesure alors plus les barres du tout. On ne
    retient donc la mesure que si elle est plausible, sinon on garde la dernière bonne."""
    global _LAST_CHROME
    g = guest_rect(hwnd)
    if not g:
        return None
    _, _, fw, fh = frame_rect(hwnd)
    cw, ch = fw - g[2], fh - g[3]
    if 0 <= cw <= _CHROME_MAX[0] and 0 <= ch <= _CHROME_MAX[1]:
        _LAST_CHROME = (cw, ch)
    return _LAST_CHROME


# Tailles d'écran courantes pour un partage (Meet, Teams, Zoom…) : du 16/9 net, que le logiciel
# de visio n'a pas à recadrer. La fenêtre VMware sera plus grande : ses barres s'ajoutent autour.
# Le repère en pouces est celui d'un vrai moniteur de cette définition : c'est ce que les autres
# croient voir. PLUS la définition est petite, PLUS tout paraît grand chez eux — une VM en
# 2256×1270 partagée dans Meet donne un texte minuscule.
SHARE_SIZES = ((1366, 768, "18″"), (1600, 900, "20″"), (1920, 1080, "24″"))


def fits_on(gw: int, gh: int, hwnd, mon: Monitor) -> bool:
    """La fenêtre VMware tiendrait-elle sur l'écran avec cette taille d'image ?"""
    cw, ch = guest_chrome(hwnd) or (4, 152)
    return gw + cw <= mon.work[2] and gh + ch <= mon.work[3]


def biggest_16_9(hwnd, mon: Monitor) -> tuple[int, int]:
    """Plus grande image 16/9 qui tient sur l'écran, barres de VMware déduites (multiple de 2)."""
    cw, ch = guest_chrome(hwnd) or (4, 152)
    w, h = max(640, mon.work[2] - cw), max(360, mon.work[3] - ch)
    if w * 9 > h * 16:   # trop large : c'est la hauteur qui limite
        w = h * 16 // 9
    else:
        h = w * 9 // 16
    return w - w % 2, h - h % 2


def place_image(hwnd, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int] | None:
    """Place la fenêtre VMware pour que son IMAGE occupe exactement (x, y, w, h).

    VMware dessine lui-même son titre, ses menus et ses icônes : impossible de les enlever en
    mode fenêtré. On pousse donc la fenêtre vers le haut d'autant que ces barres mesurent : elles
    sortent de l'écran par le bord, où plus personne ne les voit, et l'image commence pile en
    haut de la zone voulue. Retourne le rectangle obtenu par l'image."""
    if not guest_rect(hwnd):
        return None
    cw, ch = guest_chrome(hwnd) or (4, 152)
    place(hwnd, x - cw // 2, y - ch, w + cw, h + ch)
    # VMware peut mettre un instant à redéfinir l'image (c'est la VM qui change de résolution),
    # et il fait apparaître ou disparaître sa bande jaune « To direct input to this VM… », ce qui
    # décale tout de quelques pixels.
    end = time.monotonic() + 2.5
    while time.monotonic() < end:
        time.sleep(0.2)
        g = guest_rect(hwnd)
        if g and (g[2], g[3]) == (w, h):
            break
    g = guest_rect(hwnd)
    if not g:
        return None
    # Un seul clic doit suffire : on cale le coin haut-gauche de l'IMAGE sur (x, y) sans toucher
    # à sa taille. Si la VM garde sa définition (autofit décoché), il reste simplement une marge
    # noire à droite ou en bas — mais l'image est posée pile où il faut, du premier coup.
    dx, dy = x - g[0], y - g[1]
    if abs(dx) > 1 or abs(dy) > 1:
        fx, fy, fw, fh = frame_rect(hwnd)
        place(hwnd, fx + dx, fy + dy, fw, fh)
        time.sleep(0.25)
    # Combler le bas : sinon une bande de bureau apparaît entre la fenêtre et la barre des tâches.
    # VMware centre son image quand la fenêtre est plus haute, donc agrandir la décale vers le bas :
    # on recale le haut après chaque agrandissement, ce qui réduit l'écart à chaque passe.
    for _ in range(3):
        fx, fy, fw, fh = frame_rect(hwnd)
        gap = (y + h) - (fy + fh)
        if gap <= 2:
            break
        place(hwnd, fx, fy, fw, fh + gap)
        time.sleep(0.25)
        g2 = guest_rect(hwnd)
        if not g2:
            break
        fx, fy, fw, fh = frame_rect(hwnd)
        place(hwnd, fx + (x - g2[0]), fy + (y - g2[1]), fw, fh)
        time.sleep(0.2)
    # Plus bas que la zone utile, c'est impossible : VMware borne lui-même la hauteur de sa
    # fenêtre (mesuré : hauteur demandée 1600, fenêtre restée à 1455). La barre des tâches de
    # Windows reste donc visible sous la VM, sauf en plein écran.
    return guest_rect(hwnd)


def fullscreen_window(mon: Monitor):
    """Fenêtre VMware qui occupe TOUT un écran : en plein écran elle n'a plus de titre, donc
    `find_vmware` (qui ne regarde que les fenêtres titrées) ne la voit pas.

    À savoir : le plein écran ne peut PAS être déclenché par programme. Essayé et mesuré le
    05/12/2026 — Ctrl+Alt+Entrée envoyé par keybd_event, avec la fenêtre VMware réellement passée
    au premier plan (AttachThreadInput), avec et sans clic préalable dans la VM : aucun effet.
    VMware filtre les touches injectées pour ses raccourcis. Seule une vraie frappe au clavier,
    ou son menu View, fait basculer en plein écran."""
    found = []

    def cb(h, _l):
        if user32.IsWindowVisible(h) and _exe(h) in VMWARE_EXES:
            r = W.RECT()
            user32.GetWindowRect(W.HWND(h), ctypes.byref(r))
            if (r.left, r.top, r.right - r.left, r.bottom - r.top) == (mon.x, mon.y, mon.w, mon.h):
                found.append(h)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0] if found else None


def bottom_gap(hwnd, x: int, y: int, w: int, h: int) -> int:
    """Bande de bureau restant sous la fenêtre VMware, en pixels (0 = elle descend bien jusqu'en
    bas de la zone). Tente d'abord de l'absorber en agrandissant la fenêtre."""
    for _ in range(2):
        fx, fy, fw, fh = frame_rect(hwnd)
        gap = (y + h) - (fy + fh)
        if gap <= 2:
            return 0
        place(hwnd, fx, fy, fw, fh + gap)   # VMware refuse souvent : on vérifie juste après
        time.sleep(0.25)
        g = guest_rect(hwnd)
        if not g:
            break
        fx, fy, fw, fh = frame_rect(hwnd)
        place(hwnd, fx + (x - g[0]), fy + (y - g[1]), fw, fh)  # on recale le haut de l'image
        time.sleep(0.2)
    fx, fy, fw, fh = frame_rect(hwnd)
    return max(0, (y + h) - (fy + fh))


def fit_guest(hwnd, gw: int, gh: int, mon: Monitor | None = None,
              timeout: float = 4.0) -> tuple[int, int] | None:
    """Donne à l'ÉCRAN de la VM la taille demandée : la fenêtre VMware est agrandie d'autant que
    ses barres prennent autour, puis la VM change elle-même de résolution pour la remplir.
    Retourne la taille obtenue, ou None si l'écran de la VM est introuvable (VM éteinte).

    L'attente est nécessaire : c'est Windows DANS la VM qui change de résolution, et cela prend
    souvent plus d'une seconde. Si « Autofit Guest » est décoché dans VMware, la VM garde sa
    résolution : la taille rendue est alors différente de celle demandée, et l'appelant le dit.
    À lancer hors du thread de l'interface (elle attend)."""
    if not guest_rect(hwnd):
        return None
    mon = mon or next((m for m in monitors() if m.primary), None)
    chrome = guest_chrome(hwnd) or (4, 152)
    for _ in range(2):  # deuxième essai si une barre est apparue en chemin (ascenseurs…)
        x, y, _, _ = frame_rect(hwnd)
        w, h = gw + chrome[0], gh + chrome[1]
        if mon:  # ne pas sortir de l'écran : on borne et on recale dans la zone utile
            mx, my, mw, mh = mon.work
            w, h = min(w, mw), min(h, mh)
            x, y = min(max(x, mx), mx + mw - w), min(max(y, my), my + mh - h)
        place(hwnd, x, y, w, h)
        end = time.monotonic() + timeout / 2
        while time.monotonic() < end:  # on laisse la VM changer de résolution
            time.sleep(0.15)
            g = guest_rect(hwnd)
            if g and (g[2], g[3]) == (gw, gh):
                return gw, gh
        new_chrome = guest_chrome(hwnd)
        if not new_chrome or new_chrome == chrome:
            break
        chrome = new_chrome
    g = guest_rect(hwnd)
    return (g[2], g[3]) if g else None


# Largeur minimale de la fenêtre Responder H (son `minsize`) : en dessous, Windows refuse de la
# rétrécir et elle déborderait sur la VM. Sur un écran 1920 cela interdit les pourcentages
# inférieurs à ~23 %, sur un 2560 à ~17 %.
RESPONDER_MIN_W = 440


# ------------------------------------------------------------------ dispositions
PRESETS = {
    "responder_left": "Responder H left · VM right",
    "responder_right": "VM left · Responder H right",
    "vm_full_other": "VM full screen · Responder H on another screen",
}


def compute(preset: str, ratio: float, mon: Monitor, other: Monitor | None = None):
    """Rectangles (x, y, w, h) de Responder H et de la VM. ratio = part de Responder H (0,2 à 0,5)."""
    x, y, w, h = mon.work
    rw = round(w * ratio)
    if preset == "vm_full_other" and other is not None:
        ox, oy, ow, oh = other.work
        return (ox, oy, ow, oh), (x, y, w, h)
    if preset == "responder_right":
        return (x + w - rw, y, rw, h), (x, y, w - rw, h)
    return (x, y, rw, h), (x + rw, y, w - rw, h)  # responder_left (défaut)


def apply(preset: str, ratio: float, mon: Monitor, other: Monitor | None = None) -> tuple[bool, bool]:
    """Place les deux fenêtres. Retourne (Responder H trouvé, VMware trouvé)."""
    r_rect, v_rect = compute(preset, ratio, mon, other)
    rh, vh = find_responder(), find_vmware()
    if rh:
        place(rh, *r_rect)
    if vh:
        place(vh, *v_rect)
    return bool(rh), bool(vh)
