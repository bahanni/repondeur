"""VMware Workstation : vmrun (liste, démarrage, arrêt, IP de la VM), fichier .vmx (lecture,
modification avec sauvegarde), preferences.ini. Aucune fenêtre console n'est ouverte."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW : pas de fenêtre noire pour vmrun / PowerShell
BACKUP_DIR = Path(__file__).resolve().parent / "backups"


def run(cmd: list[str], timeout: float = 20) -> tuple[int, str]:
    """Lance une commande sans console. Retourne (code, sortie texte)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                           encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        return -1, "timeout"
    except OSError as exc:
        return -1, str(exc)


# ------------------------------------------------------------------ installation
def find_vmrun() -> str | None:
    candidates = []
    try:
        import winreg
        for root in (r"SOFTWARE\WOW6432Node\VMware, Inc.\VMware Workstation", r"SOFTWARE\VMware, Inc.\VMware Workstation"):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as k:
                    candidates.append(Path(winreg.QueryValueEx(k, "InstallPath")[0]) / "vmrun.exe")
            except OSError:
                pass
    except ImportError:
        pass
    candidates += [Path(r"C:\Program Files\VMware\VMware Workstation\vmrun.exe"),
                   Path(r"C:\Program Files (x86)\VMware\VMware Workstation\vmrun.exe")]
    return next((str(p) for p in candidates if p.exists()), None)


def find_vmware_exe() -> str | None:
    vmrun = find_vmrun()
    if vmrun:
        p = Path(vmrun).with_name("vmware.exe")
        if p.exists():
            return str(p)
    return None


def appdata_dir() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "VMware"


def list_vms() -> list[tuple[str, str]]:
    """VM connues de VMware (bibliothèque) : [(nom, chemin .vmx)]."""
    inv = appdata_dir() / "inventory.vmls"
    vms: dict[str, dict] = {}
    try:
        for line in inv.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r'\s*(vmlist\d+)\.(config|DisplayName)\s*=\s*"(.*)"', line)
            if m:
                vms.setdefault(m.group(1), {})[m.group(2)] = m.group(3)
    except OSError:
        pass
    out = []
    for v in vms.values():
        cfg = v.get("config", "")
        if cfg.lower().endswith(".vmx") and Path(cfg).exists():
            out.append((v.get("DisplayName") or Path(cfg).stem, cfg))
    return out


# ------------------------------------------------------------------ vmrun
def running_vms() -> list[str]:
    vmrun = find_vmrun()
    if not vmrun:
        return []
    code, out = run([vmrun, "-T", "ws", "list"], timeout=15)
    return [l.strip() for l in out.splitlines()[1:] if l.strip().lower().endswith(".vmx")] if code == 0 else []


def is_running(vmx: str) -> bool:
    return any(os.path.normcase(r) == os.path.normcase(vmx) for r in running_vms())


def start_vm(vmx: str) -> tuple[bool, str]:
    vmrun = find_vmrun()
    if not vmrun:
        return False, "vmrun not found"
    code, out = run([vmrun, "-T", "ws", "start", vmx, "gui"], timeout=120)
    return code == 0, out or "started"


def stop_vm(vmx: str) -> tuple[bool, str]:
    vmrun = find_vmrun()
    if not vmrun:
        return False, "vmrun not found"
    code, out = run([vmrun, "-T", "ws", "stop", vmx, "soft"], timeout=120)
    return code == 0, out or "stopped"


def guest_ip(vmx: str, timeout: float = 15) -> str | None:
    """IP de la VM vue par les VMware Tools (VM allumée et Tools installés), sinon None."""
    vmrun = find_vmrun()
    if not vmrun:
        return None
    code, out = run([vmrun, "-T", "ws", "getGuestIPAddress", vmx], timeout=timeout)
    ip = out.strip().splitlines()[-1].strip() if out.strip() else ""
    return ip if code == 0 and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip) else None


# ------------------------------------------------------------------ fichier .vmx
class VmxFile:
    """Lecture / modification d'un .vmx en gardant tout le reste du fichier intact.
    Chaque modification fait d'abord une copie dans vmdesk/backups/."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()

    def get(self, key: str, default: str | None = None) -> str | None:
        rx = re.compile(rf'^\s*{re.escape(key)}\s*=\s*"(.*)"\s*$', re.I)
        for line in self.lines:
            m = rx.match(line)
            if m:
                return m.group(1)
        return default

    def items(self, prefix: str) -> dict[str, str]:
        rx = re.compile(rf'^\s*({re.escape(prefix)}[^=\s]*)\s*=\s*"(.*)"\s*$', re.I)
        return {m.group(1): m.group(2) for m in (rx.match(l) for l in self.lines) if m}

    def set(self, key: str, value: str | None):
        """value=None : supprime la clé."""
        rx = re.compile(rf'^\s*{re.escape(key)}\s*=', re.I)
        idx = [i for i, l in enumerate(self.lines) if rx.match(l)]
        if value is None:
            self.lines = [l for i, l in enumerate(self.lines) if i not in idx]
        elif idx:
            self.lines[idx[0]] = f'{key} = "{value}"'
            for i in reversed(idx[1:]):
                del self.lines[i]
        else:
            self.lines.append(f'{key} = "{value}"')

    def save(self) -> Path:
        """Enregistre (la VM doit être éteinte : VMware réécrit le .vmx en s'arrêtant)."""
        if is_running(str(self.path)):
            raise RuntimeError("The VM is running: shut it down first (VMware rewrites the .vmx on exit).")
        for prefix in ("usb.quirks.device", "usb.autoConnect.device"):
            self._renumber(prefix)  # jamais de trou dans les index : voir _renumber
        backup = backup_file(self.path)
        self.path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        return backup

    # --- réseau
    def network_mode(self) -> str:
        return (self.get("ethernet0.connectionType") or "nat").lower() if self.get("ethernet0.present", "TRUE").upper() == "TRUE" else "none"

    # --- USB : périphériques donnés à la VM à son démarrage
    def autoconnect(self) -> dict[str, str]:
        """{clé: "0xVID:0xPID"} des usb.autoConnect.deviceN."""
        return self.items("usb.autoConnect.device")

    def quirks(self) -> dict[str, str]:
        """{clé: "0xVID:0xPID allow"} des usb.quirks.deviceN, telles qu'écrites dans le fichier."""
        return self.items("usb.quirks.device")

    def effective_quirks(self) -> dict[str, str]:
        """Celles que VMware applique vraiment : la suite d'index qui part de 0 sans trou
        (voir _renumber). Les autres sont lues puis ignorées, en silence."""
        by_index = {int(re.sub(r"\D", "", k) or 0): (k, v) for k, v in self.quirks().items()}
        out, i = {}, 0
        while i in by_index:
            key, value = by_index[i]
            out[key] = value
            i += 1
        return out

    def _free_index(self, prefix: str) -> int:
        used = {int(re.sub(r"\D", "", k) or 0) for k in self.items(prefix)}
        return next(i for i in range(100) if i not in used)

    def _renumber(self, prefix: str):
        """Renumérote deviceN de 0 à N-1, sans trou.

        VMware lit les usb.quirks.deviceN tant que N se suit et s'arrête au premier index
        manquant : les lignes suivantes sont chargées (elles apparaissent dans le DICT du
        journal) mais jamais appliquées. Un retrait laissant un trou décroche donc en silence
        tous les claviers / souris placés après lui (vérifié le 07/12/2026 : quirks 0,1,_,3,4,
        journal « configuring device quirks entry » pour 0 et 1 seulement, puis « Cancelling HID
        autoconnect » et status(0x11) pour les devices 3 et 4)."""
        items = sorted(self.items(prefix).items(), key=lambda kv: int(re.sub(r"\D", "", kv[0]) or 0))
        for key, _ in items:
            self.set(key, None)
        for i, (_, value) in enumerate(items):
            self.set(f"{prefix}{i}", value)

    def _quirk_keys(self, vid: str, pid: str, source=None) -> list[str]:
        target = norm_vidpid(f"{vid}:{pid}")
        src = self.quirks() if source is None else source
        return [k for k, v in src.items() if v.split() and norm_vidpid(v.split()[0]) == target]

    def has_quirk(self, vid: str, pid: str) -> bool:
        """Le « allow » est-il actif pour cet appareil ? Une ligne présente mais hors de la
        suite d'index (effective_quirks) ne compte pas : VMware ne la lit pas."""
        return bool(self._quirk_keys(vid, pid, self.effective_quirks()))

    def add_quirk(self, vid: str, pid: str):
        """« allow » : sans lui, VMware refuse de donner tout seul un clavier ou une souris à la VM.
        Le journal de la VM affiche alors « Cancelling HID autoconnect » puis status(0x11), même avec
        usb.generic.allowHID et allowLastHID (vérifié le 29/11/2026, Workstation 26.0.1)."""
        if self._quirk_keys(vid, pid):  # déjà écrite ; save() la remettra dans la suite d'index
            return
        self.set(f"usb.quirks.device{self._free_index('usb.quirks.device')}",
                 f"0x{vid.lower()}:0x{pid.lower()} allow")

    def remove_quirk(self, vid: str, pid: str):
        for k in self._quirk_keys(vid, pid):
            self.set(k, None)
        self._renumber("usb.quirks.device")  # le trou laissé ici décrocherait les suivants

    def add_autoconnect(self, vid: str, pid: str, hid: bool = False):
        """hid=True pour un clavier ou une souris : ajoute aussi le quirk « allow », indispensable."""
        if hid:
            self.add_quirk(vid, pid)
        value = f"0x{vid.lower()}:0x{pid.lower()}"
        if any(norm_vidpid(v) == norm_vidpid(value) for v in self.autoconnect().values()):
            return
        self.set(f"usb.autoConnect.device{self._free_index('usb.autoConnect.device')}", value)

    def remove_autoconnect(self, vid: str, pid: str):
        target = norm_vidpid(f"{vid}:{pid}")
        for k, v in self.autoconnect().items():
            if norm_vidpid(v) == target:
                self.set(k, None)
        self._renumber("usb.autoConnect.device")
        self.remove_quirk(vid, pid)


def norm_vidpid(s: str) -> str:
    """"0x5c8:0x82f" / "05C8:082F" -> "05c8:082f"."""
    parts = [p.strip().lower().removeprefix("0x") for p in s.split(":")[:2]]
    return ":".join(p.zfill(4) for p in parts) if len(parts) == 2 else s.lower()


def backup_file(path: Path) -> Path:
    BACKUP_DIR.mkdir(exist_ok=True)
    dest = BACKUP_DIR / f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}.bak"
    shutil.copy2(path, dest)
    return dest


# ------------------------------------------------------------------ preferences.ini
# Clés connues par la communauté (non documentées officiellement) : à vérifier dans
# Edit > Preferences > Input après application.
INPUT_PREFS = {
    "pref.grabOnMouseClick": "FALSE",   # ne pas capturer clavier/souris du PC au clic dans la VM
    "pref.grabOnKeyPress": "FALSE",     # ni à la frappe
    "pref.motionGrab": "FALSE",         # ni quand le pointeur entre dans la fenêtre
}


def vmware_gui_running() -> bool:
    code, out = run(["tasklist", "/FI", "IMAGENAME eq vmware.exe", "/NH"], timeout=10)
    return "vmware.exe" in out.lower()


def read_prefs() -> dict[str, str]:
    p = appdata_dir() / "preferences.ini"
    out = {}
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r'\s*([\w.]+)\s*=\s*"(.*)"', line)
            if m:
                out[m.group(1)] = m.group(2)
    except OSError:
        pass
    return out


def _set_prefs(values: dict[str, str | None]) -> Path:
    """Écrit des clés dans preferences.ini (valeur None = retirer la clé), avec sauvegarde.
    VMware doit être fermé : il réécrit ce fichier en quittant, ce qui effacerait tout."""
    if vmware_gui_running():
        raise RuntimeError("Close VMware Workstation first (it rewrites preferences.ini on exit).")
    p = appdata_dir() / "preferences.ini"
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines() if p.exists() else ['.encoding = "UTF-8"']
    backup = backup_file(p) if p.exists() else None
    for key, val in values.items():
        lines = [l for l in lines if not re.match(rf"\s*{re.escape(key)}\s*=", l)]
        if val is not None:
            lines.append(f'{key} = "{val}"')
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return backup or p


def write_input_prefs(isolate: bool) -> Path:
    """isolate=True : le clavier/la souris du PC n'entrent plus dans la VM par un clic ou une
    touche. isolate=False : retour au comportement par défaut de VMware."""
    return _set_prefs({k: (v if isolate else None) for k, v in INPUT_PREFS.items()})


# Barres de la fenêtre VMware qui rognent l'image de la VM : l'onglet du haut et la barre d'état
# du bas (~56 px à elles deux). La barre d'outils, elle, se décoche dans View > Toolbars.
UI_BARS = ("pref.ws.session.window0.tabs", "pref.ws.session.window0.statusBar")
# Le bandeau « To direct input to this VM, press Ctrl+G. » n'est PAS la barre d'état : c'est un
# « hint », avec sa propre clé, et il mange une cinquantaine de pixels sous l'image de la VM.
HINTS_KEY = "hints.hideAll"


def bars_hidden() -> bool:
    prefs = read_prefs()
    return (all(prefs.get(k, "TRUE").upper() == "FALSE" for k in UI_BARS)
            and prefs.get(HINTS_KEY, "FALSE").upper() == "TRUE")


def write_ui_prefs(hide: bool) -> Path:
    """Cache (ou remet) l'onglet, la barre d'état et les bandeaux d'aide de VMware : autant de
    pixels rendus à l'image de la VM. S'applique à la prochaine ouverture de VMware."""
    values = {k: ("FALSE" if hide else "TRUE") for k in UI_BARS}
    values[HINTS_KEY] = "TRUE" if hide else "FALSE"
    return _set_prefs(values)
