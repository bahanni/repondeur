"""Réseau du PC et de la VM : la VM doit sortir sur Internet comme le PC (même adresse publique),
sans proxy ni VPN qui change son chemin, pour que le navigateur de la VM voie les sites normalement.

Rappel : la VM ne peut pas avoir la MÊME adresse locale que le PC. En mode NAT (conseillé), elle a
une adresse privée VMware (192.168.x.x de VMnet8) et sort par la connexion du PC : les sites voient
exactement la même adresse publique que le PC, VPN du PC compris.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import urllib.request
from dataclasses import dataclass

from vmware import run

VPN_WORDS = ("vpn", "tap-", "tap adapter", "tun", "wireguard", "wintun", "openvpn", "anyconnect", "fortinet",
             "forticlient", "globalprotect", "pangp", "juniper", "pulse secure", "nordlynx", "protonvpn",
             "mullvad", "zerotier", "tailscale", "hamachi", "cisco", "sonicwall", "checkpoint")


@dataclass
class Adapter:
    name: str
    ips: list[str]
    masks: list[str]
    gateway: str
    dns: list[str]

    @property
    def ip(self) -> str:
        return next((i for i in self.ips if "." in i), "")

    @property
    def network(self):
        for ip, m in zip(self.ips, self.masks):
            if "." in ip and "." in m:
                try:
                    return ipaddress.ip_network(f"{ip}/{m}", strict=False)
                except ValueError:
                    pass
        return None

    @property
    def is_vpn(self) -> bool:
        n = self.name.lower()
        return any(w in n for w in VPN_WORDS) and "vmware" not in n


def adapters() -> list[Adapter]:
    ps = ("Get-CimInstance Win32_NetworkAdapterConfiguration -Filter 'IPEnabled=TRUE' | "
          "Select-Object Description, IPAddress, IPSubnet, DefaultIPGateway, DNSServerSearchOrder | "
          "ConvertTo-Json -Compress")
    code, out = run(["powershell", "-NoProfile", "-Command", ps], timeout=30)
    try:
        data = json.loads(out[out.find("["):] if out.lstrip().startswith("[") else "[" + out[out.find("{"):] + "]")
    except (json.JSONDecodeError, ValueError):
        return []
    res = []
    for a in data:
        gw = a.get("DefaultIPGateway") or []
        res.append(Adapter(a.get("Description") or "?", a.get("IPAddress") or [], a.get("IPSubnet") or [],
                           next((g for g in gw if "." in g), ""), a.get("DNSServerSearchOrder") or []))
    return res


def main_ip() -> str:
    """Adresse locale utilisée pour sortir sur Internet (aucun paquet n'est envoyé)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return ""


def public_ip(timeout: float = 6) -> str:
    """Adresse vue par les sites Internet (demandée seulement quand tu cliques « Check »)."""
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                ip = r.read().decode().strip()
                ipaddress.ip_address(ip)
                return ip
        except Exception:
            continue
    return ""


def proxy_settings() -> list[str]:
    """Proxys du PC (navigateurs / Windows, WinHTTP, variables d'environnement)."""
    found = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            def val(n):
                try:
                    return winreg.QueryValueEx(k, n)[0]
                except OSError:
                    return None
            if val("ProxyEnable"):
                found.append(f"Windows proxy: {val('ProxyServer')}")
            if val("AutoConfigURL"):
                found.append(f"Proxy script (PAC): {val('AutoConfigURL')}")
    except ImportError:
        pass
    code, out = run(["netsh", "winhttp", "show", "proxy"], timeout=10)
    if code == 0 and "direct access" not in out.lower() and "accès direct" not in out.lower():
        line = next((l.strip() for l in out.splitlines() if "proxy server" in l.lower() or "serveur" in l.lower()), "")
        found.append(f"WinHTTP proxy: {line or 'set'}")
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        if os.environ.get(var) or os.environ.get(var.lower()):
            found.append(f"{var} = {os.environ.get(var) or os.environ.get(var.lower())}")
    return found


@dataclass
class Report:
    level: str          # "ok" / "warn" / "bad"
    title: str
    lines: list[str]


def check(mode: str, guest: str | None, running: bool) -> Report:
    """Verdict : la VM sort-elle sur Internet comme le PC ?"""
    ads = adapters()
    host_ip = main_ip()
    host = next((a for a in ads if a.ip == host_ip), None)
    vmnet8 = next((a for a in ads if "vmnet8" in a.name.lower()), None)
    vmnet1 = next((a for a in ads if "vmnet1" in a.name.lower()), None)
    vpns = [a for a in ads if a.is_vpn]
    proxies = proxy_settings()

    lines = [f"PC: {host_ip or '?'}" + (f" via {host.name} (gateway {host.gateway})" if host else ""),
             f"VM network mode: {mode.upper()}" + (f" · VM address: {guest}" if guest else
                                                   (" · VM address: start the VM to see it" if not running else
                                                    " · VM address: unknown (install VMware Tools in the VM)"))]
    level, title = "ok", ""
    if mode == "nat":
        title = "✔ NAT: the VM uses your PC's connection — websites see the SAME public IP as your PC"
        if guest and vmnet8 and vmnet8.network and ipaddress.ip_address(guest) not in vmnet8.network:
            level, title = "warn", f"⚠ NAT, but the VM address {guest} is not in VMnet8 ({vmnet8.network})"
    elif mode == "bridged":
        level = "warn"
        title = "⚠ Bridged: the VM is a separate device on your network (own local IP)"
        lines.append("Websites see the router's public IP, usually the same as the PC — but NOT if the PC uses a "
                     "VPN, and some Wi-Fi / company networks block bridged VMs. NAT is simpler and safer.")
        if guest and host and host.network and ipaddress.ip_address(guest) not in host.network:
            level, title = "bad", f"✖ Bridged, but the VM ({guest}) is not on the PC's network ({host.network})"
    elif mode == "hostonly":
        level, title = "bad", "✖ Host-only: the VM has NO internet access"
    elif mode == "none":
        level, title = "bad", "✖ The VM has no network card"
    else:
        level, title = "warn", f"⚠ Custom network ({mode}): check it in VM > Settings > Network Adapter"
    if vpns:
        names = ", ".join(a.name for a in vpns)
        if mode == "nat":
            lines.append(f"VPN on the PC ({names}): the VM in NAT goes through it too (same public IP).")
        else:
            level = "warn" if level == "ok" else level
            lines.append(f"⚠ VPN on the PC ({names}): a bridged VM does NOT go through it (different public IP).")
    if proxies:
        level = "warn" if level == "ok" else level
        lines.append("⚠ Proxy on the PC: " + " · ".join(proxies) +
                     " — the VM does not use it automatically: set the same proxy inside the VM if websites need it.")
    else:
        lines.append("No proxy on the PC: direct connection.")
    if vmnet8 is None and mode == "nat":
        level = "bad"
        lines.append("✖ The VMnet8 (NAT) adapter is missing on the PC: repair it in VMware (Edit > Virtual Network Editor).")
    if vmnet1 is not None:
        pass  # host-only réseau présent : normal, inutilisé en NAT
    return Report(level, title, lines)
