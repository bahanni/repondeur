"""Claviers et souris du PC : lesquels peuvent être donnés à la VM (USB uniquement).

Interne (clavier / pavé tactile du portable, en I2C ou PS/2) et Bluetooth : impossibles à donner
à la VM seuls. USB (filaire ou dongle sans fil) : oui, via usb.autoConnect dans le .vmx.
Un même récepteur USB peut gérer clavier ET souris : il est regroupé en un seul appareil.
"""

from __future__ import annotations

import ctypes
import re
import uuid
from ctypes import wintypes as W
from dataclasses import dataclass, field

from vmware import norm_vidpid

# ---------------------------------------------- accès direct à Windows (rapide : quelques ms)
_setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
_cfgmgr = ctypes.WinDLL("cfgmgr32", use_last_error=True)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", W.DWORD), ("Data2", W.WORD), ("Data3", W.WORD), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_str(cls, s: str) -> "GUID":
        g = cls()
        ctypes.memmove(ctypes.byref(g), uuid.UUID(s).bytes_le, 16)
        return g


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("ClassGuid", GUID), ("DevInst", W.DWORD), ("Reserved", ctypes.c_void_p)]


class DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", W.ULONG)]


CLASS_GUIDS = {"keyboard": "4d36e96b-e325-11ce-bfc1-08002be10318",
               "mouse": "4d36e96f-e325-11ce-bfc1-08002be10318"}
DIGCF_PRESENT = 0x2
SPDRP_DEVICEDESC, SPDRP_FRIENDLYNAME = 0x0, 0xC
BUS_REPORTED_DESC = DEVPROPKEY(GUID.from_str("540b947e-8b40-45bc-a8a2-6a0b894cbda2"), 4)

_setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
_setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), W.LPCWSTR, W.HWND, W.DWORD]
_setupapi.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, W.DWORD, ctypes.POINTER(SP_DEVINFO_DATA)]
_setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), W.LPWSTR,
                                                  W.DWORD, ctypes.POINTER(W.DWORD)]
_setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), W.DWORD,
                                                        ctypes.POINTER(W.DWORD), ctypes.c_void_p, W.DWORD,
                                                        ctypes.POINTER(W.DWORD)]
_setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]


def _dev_id(devinst: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    return buf.value if _cfgmgr.CM_Get_Device_IDW(W.DWORD(devinst), buf, 512, 0) == 0 else ""


def _parent(devinst: int) -> int | None:
    p = W.DWORD()
    return p.value if _cfgmgr.CM_Get_Parent(ctypes.byref(p), W.DWORD(devinst), 0) == 0 else None


def _bus_desc(devinst: int) -> str:
    """Nom donné par l'appareil lui-même (ex. « USB Receiver », « G502 HERO »)."""
    ptype, size = W.ULONG(), W.ULONG(512)
    buf = ctypes.create_string_buffer(512)
    if _cfgmgr.CM_Get_DevNode_PropertyW(W.DWORD(devinst), ctypes.byref(BUS_REPORTED_DESC), ctypes.byref(ptype),
                                        buf, ctypes.byref(size), 0) == 0:
        return ctypes.wstring_at(buf).strip()
    return ""


def _reg_prop(hdev, info, prop) -> str:
    buf = ctypes.create_unicode_buffer(512)
    if _setupapi.SetupDiGetDeviceRegistryPropertyW(hdev, ctypes.byref(info), prop, None, buf,
                                                   ctypes.sizeof(buf), None):
        return buf.value
    return ""


def _raw_devices() -> list[dict]:
    """Claviers et souris présents : nom, identifiant, chaîne des parents, parent USB."""
    rows = []
    for kind, guid in CLASS_GUIDS.items():
        g = GUID.from_str(guid)
        hdev = _setupapi.SetupDiGetClassDevsW(ctypes.byref(g), None, None, DIGCF_PRESENT)
        if not hdev or hdev == ctypes.c_void_p(-1).value:
            continue
        try:
            i = 0
            while True:
                info = SP_DEVINFO_DATA()
                info.cbSize = ctypes.sizeof(info)
                if not _setupapi.SetupDiEnumDeviceInfo(hdev, i, ctypes.byref(info)):
                    break
                i += 1
                name = _reg_prop(hdev, info, SPDRP_FRIENDLYNAME) or _reg_prop(hdev, info, SPDRP_DEVICEDESC)
                chain, usb, usb_inst, cur = [_dev_id(info.DevInst)], "", None, info.DevInst
                for _ in range(6):
                    cur = _parent(cur)
                    if cur is None:
                        break
                    did = _dev_id(cur)
                    chain.append(did)
                    if did.upper().startswith("USB\\VID_"):
                        usb, usb_inst = did, cur
                        break
                rows.append({"kind": kind, "name": name, "chain": chain, "usb": usb,
                             "usbname": _bus_desc(usb_inst) if usb_inst else ""})
        finally:
            _setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return rows


@dataclass
class Device:
    key: str                     # "05c8:082f" pour l'USB, sinon l'identifiant Windows
    name: str
    kinds: set = field(default_factory=set)  # {"keyboard", "mouse"}
    bus: str = "internal"        # "usb" / "bluetooth" / "internal"
    vid: str = ""
    pid: str = ""

    @property
    def kind_label(self) -> str:
        return " + ".join(sorted(k.capitalize() for k in self.kinds)) or "?"

    @property
    def can_go_to_vm(self) -> bool:
        return self.bus == "usb"


def list_input_devices() -> list[Device]:
    devs: dict[str, Device] = {}
    for r in _raw_devices():
        kind = r["kind"]
        chain = "|".join(r["chain"]).upper()
        usb = r.get("usb") or ""
        m = re.match(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", usb, re.I)
        if m:
            vid, pid = m.group(1).lower(), m.group(2).lower()
            key = f"{vid}:{pid}"
            d = devs.setdefault(key, Device(key, r.get("usbname") or r.get("name") or "USB device",
                                            bus="usb", vid=vid, pid=pid))
        else:
            bt = "BTHENUM" in chain or "BTHLE" in chain or "{00001124" in chain or "{00001812" in chain
            if bt:  # un appareil Bluetooth = son parent commun (clavier + souris d'un même appareil)
                parts = r["chain"]
                key = parts[1] if len(parts) > 1 else parts[0]
                d = devs.setdefault(key, Device(key, r.get("name") or "Bluetooth device", bus="bluetooth"))
            else:  # interne : Windows en montre plusieurs morceaux, on n'en garde qu'un par type
                key = f"internal:{kind}"
                d = devs.setdefault(key, Device(key, {"keyboard": "Built-in keyboard",
                                                      "mouse": "Built-in touchpad / mouse"}[kind]))
        d.kinds.add(kind)
    return sorted(devs.values(), key=lambda d: (d.bus != "usb", d.name.lower()))


def safety_check(devs: list[Device], giving: Device, already_in_vm: set[str]) -> str | None:
    """Message d'erreur si donner `giving` à la VM laisserait le PC sans clavier ou sans souris."""
    for kind in giving.kinds:
        left = [d for d in devs if kind in d.kinds and d.key != giving.key
                and not (d.bus == "usb" and norm_vidpid(d.key) in already_in_vm)]
        if not left:
            label = "keyboard" if kind == "keyboard" else "mouse"
            return (f"This is the last {label} of your PC: if it goes to the VM, you can no longer "
                    f"control the PC. Plug in another {label} first.")
    return None
