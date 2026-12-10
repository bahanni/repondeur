"""VM Desk — prépare ton poste VMware + Responder H.

· Screens  : partage un écran (ex. Responder H ⅓ + VM ⅔) ou un écran chacun, en un clic.
· Devices  : donne un clavier / une souris USB à la VM (le PC garde les siens), sans risque.
· Network  : vérifie que la VM sort sur Internet comme le PC (même adresse publique, pas de proxy).
· Overview : état de tout, démarrage de la VM et de Responder H, « tout lancer et disposer ».

Lancement : raccourci « VM Desk » (sans fenêtre noire), ou  .venv\\Scripts\\pythonw.exe vmdesk\\desk.py
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import devices as dv  # noqa: E402
import layout as lay  # noqa: E402
import network as net  # noqa: E402
import vmware as vmw  # noqa: E402

SETTINGS_FILE = HERE / "settings.json"
RESPONDER_DIR = HERE.parent
DEFAULTS = {"vmx": "", "monitor": 0, "other_monitor": 1, "preset": "responder_left", "ratio": 1 / 3,
            "apply_on_start": False, "geometry": "860x700"}

# Thème (le même que Responder H)
BG, PANEL, BORDER = "#15171c", "#1f2229", "#2c3039"
FG, MUTED = "#e8e8ea", "#8a8f99"
ACCENT, GREEN, ORANGE, BLUE, RED = "#ffcf6b", "#3ecf8e", "#f5a623", "#5aa9ff", "#ff6b6b"
LEVEL_COLORS = {"ok": GREEN, "warn": ORANGE, "bad": RED}
FONT = ("Segoe UI", 10)


def load_settings() -> dict:
    s = dict(DEFAULTS)
    try:
        s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    return s


def save_settings(s: dict):
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    except OSError:
        pass


class Desk:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.s = load_settings()
        self.q: queue.Queue = queue.Queue()
        self.vms = vmw.list_vms()
        if not self.s["vmx"] and self.vms:
            self.s["vmx"] = self.vms[0][1]
        self.mons = lay.monitors()
        self.devs: list[dv.Device] = []
        self.vm_running = False

        root.title("VM Desk")
        # position mémorisée ramenée sur un écran branché : sinon la fenêtre s'ouvre
        # hors du bureau (écran débranché) et reste invisible
        root.geometry(lay.fit_geometry(self.s["geometry"], self.mons))
        root.minsize(640, 520)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._style()

        nb = self.nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True)
        self.tabs = {}
        for key, label in (("home", "🏠 Overview"), ("screens", "🖥 Screens"), ("devices", "⌨ Devices"),
                           ("network", "🌐 Network")):
            f = tk.Frame(nb, bg=BG)
            nb.add(f, text=label)
            self.tabs[key] = f
        self._build_home()
        self._build_screens()
        self._build_devices()
        self._build_network()
        self.log("VM Desk ready.")

        self.refresh_all()
        root.after(100, self._drain)
        root.after(3000, self._tick)
        if self.s["apply_on_start"]:
            root.after(800, self.apply_layout)

    # ============================================================ outils UI
    def _style(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(10, 8, 10, 0))
        st.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(14, 6), borderwidth=0,
                     font=("Segoe UI", 10))
        st.map("TNotebook.Tab", background=[("selected", "#3a4050")], foreground=[("selected", FG)])
        st.configure("TCombobox", fieldbackground=PANEL, background=PANEL, foreground=FG, arrowcolor=FG,
                     bordercolor=BORDER, lightcolor=PANEL, darkcolor=PANEL, selectbackground=PANEL,
                     selectforeground=FG)
        st.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", FG)])
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG, rowheight=26,
                     borderwidth=0, font=FONT)
        st.configure("Treeview.Heading", background="#2a2e37", foreground=MUTED, borderwidth=0,
                     font=("Segoe UI", 9, "bold"))
        st.map("Treeview", background=[("selected", "#3a4050")], foreground=[("selected", FG)])
        st.configure("Vertical.TScrollbar", background=PANEL, troughcolor=BG, bordercolor=BG, arrowcolor=MUTED)
        self.root.option_add("*TCombobox*Listbox.background", PANEL)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.font", FONT)

    def btn(self, parent, text, cmd, bg=PANEL, fg=FG, bold=False, small=False):
        return tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, activebackground="#343946",
                         activeforeground=FG, relief="flat", bd=0, padx=8 if small else 12, pady=3 if small else 6,
                         cursor="hand2", font=("Segoe UI", 9 if small else 10, "bold" if bold else "normal"))

    @staticmethod
    def enable(b: tk.Button, on: bool, bg: str, fg: str):
        """Bouton actif = sa couleur ; désactivé = gris (on voit tout de suite qu'il ne fait rien)."""
        b.configure(state="normal" if on else "disabled", bg=bg if on else PANEL,
                    fg=fg if on else MUTED, cursor="hand2" if on else "arrow")

    def label(self, parent, text, fg=FG, size=10, bold=False, **kw):
        return tk.Label(parent, text=text, bg=kw.pop("bg", BG), fg=fg,
                        font=("Segoe UI", size, "bold" if bold else "normal"), anchor="w", justify="left", **kw)

    def card(self, parent, title):
        outer = tk.Frame(parent, bg=BORDER)
        inner = tk.Frame(outer, bg=PANEL, padx=14, pady=10)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        self.label(inner, title, size=11, bold=True, bg=PANEL).pack(fill="x")
        return outer, inner

    def log(self, msg: str, level: str = "info"):
        if not hasattr(self, "logbox"):
            return
        color = {"info": MUTED, "ok": GREEN, "warn": ORANGE, "bad": RED}.get(level, MUTED)
        self.logbox.insert("end", time.strftime("%H:%M:%S  "), "time")
        self.logbox.insert("end", msg + "\n", level)
        self.logbox.tag_configure(level, foreground=color)
        self.logbox.see("end")

    def bg_task(self, fn, *args, done=None):
        """Lance fn en arrière-plan (l'interface ne gèle jamais) ; done(résultat) dans l'interface."""
        def job():
            try:
                res = fn(*args)
            except Exception as exc:
                res = exc
            if done:
                self.q.put((done, res))
        threading.Thread(target=job, daemon=True).start()

    def _drain(self):
        try:
            while True:
                fn, res = self.q.get_nowait()
                fn(res)
        except queue.Empty:
            pass
        self.root.after(80, self._drain)

    def vmx(self) -> str:
        return self.s.get("vmx") or ""

    # ============================================================ Overview
    def _build_home(self):
        f = self.tabs["home"]
        top = tk.Frame(f, bg=BG)
        top.pack(fill="x", padx=14, pady=(12, 6))
        self.label(top, "Virtual machine", fg=MUTED, size=9).pack(side="left")
        self.vm_cb = ttk.Combobox(top, state="readonly", font=FONT,
                                  values=[f"{n}  —  {p}" for n, p in self.vms] or ["(no VM found in VMware)"])
        self.vm_cb.pack(side="left", fill="x", expand=True, padx=8)
        idx = next((i for i, (_, p) in enumerate(self.vms) if p == self.vmx()), 0)
        if self.vms:
            self.vm_cb.current(idx)
        self.vm_cb.bind("<<ComboboxSelected>>", lambda e: self._on_vm_change())

        grid = tk.Frame(f, bg=BG)
        grid.pack(fill="x", padx=14, pady=6)
        grid.columnconfigure((0, 1), weight=1, uniform="c")

        c1, i1 = self.card(grid, "🖥 VM")
        c1.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=6)
        self.vm_state = self.label(i1, "…", fg=MUTED, bg=PANEL)
        self.vm_state.pack(fill="x", pady=(4, 8))
        r = tk.Frame(i1, bg=PANEL)
        r.pack(fill="x")
        self.btn(r, "▶ Start VM", self.start_vm, bg=GREEN, fg="#0b1a12", bold=True, small=True).pack(side="left")
        self.btn(r, "■ Shut down", self.stop_vm, bg="#343946", small=True).pack(side="left", padx=6)

        c2, i2 = self.card(grid, "🎧 Responder H")
        c2.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=6)
        self.rh_state = self.label(i2, "…", fg=MUTED, bg=PANEL)
        self.rh_state.pack(fill="x", pady=(4, 8))
        self.btn(i2, "▶ Open Responder H", self.launch_responder, bg="#343946", small=True).pack(anchor="w")

        c3, i3 = self.card(grid, "⌨ Keyboard & mouse")
        c3.grid(row=1, column=0, sticky="nsew", padx=(0, 6), pady=6)
        self.dev_state = self.label(i3, "…", fg=MUTED, bg=PANEL, wraplength=360)
        self.dev_state.pack(fill="x", pady=(4, 4))

        c4, i4 = self.card(grid, "🌐 Network")
        c4.grid(row=1, column=1, sticky="nsew", padx=(6, 0), pady=6)
        self.net_state = self.label(i4, "…", fg=MUTED, bg=PANEL, wraplength=360)
        self.net_state.pack(fill="x", pady=(4, 4))

        act = tk.Frame(f, bg=BG)
        act.pack(fill="x", padx=14, pady=(8, 6))
        self.btn(act, "🚀 Launch everything & arrange", self.launch_all, bg=ACCENT, fg="#1a1405",
                 bold=True).pack(side="left")
        self.btn(act, "🖥 Arrange windows now", self.arrange_and_step_aside).pack(side="left", padx=8)
        self.btn(act, "⟳ Refresh", self.refresh_all).pack(side="right")

        self.label(f, "Activity", fg=MUTED, size=9).pack(fill="x", padx=14, pady=(8, 2))
        box = tk.Frame(f, bg=BORDER)
        box.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        self.logbox = tk.Text(box, bg=PANEL, fg=FG, relief="flat", bd=0, height=6, wrap="word",
                              font=("Segoe UI", 9), padx=8, pady=6)
        self.logbox.pack(fill="both", expand=True, padx=1, pady=1)
        self.logbox.tag_configure("time", foreground=MUTED)
        self.logbox.bind("<Key>", lambda e: None if e.state & 4 and e.keysym.lower() in ("a", "c") else "break")

    def _on_vm_change(self):
        i = self.vm_cb.current()
        if 0 <= i < len(self.vms):
            self.s["vmx"] = self.vms[i][1]
            save_settings(self.s)
            self.refresh_all()

    # ============================================================ Screens
    def _build_screens(self):
        f = self.tabs["screens"]
        left = tk.Frame(f, bg=BG)
        left.pack(side="left", fill="y", padx=(14, 6), pady=12)
        right = tk.Frame(f, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(6, 14), pady=12)

        self.label(left, "Screen", fg=MUTED, size=9).pack(fill="x")
        self.mon_cb = ttk.Combobox(left, state="readonly", font=FONT, width=34)
        self.mon_cb.pack(fill="x", pady=(2, 10))
        self.mon_cb.bind("<<ComboboxSelected>>", lambda e: self._on_layout_change())

        self.label(left, "Layout", fg=MUTED, size=9).pack(fill="x")
        self.preset_var = tk.StringVar(value=self.s["preset"])
        for key, text in lay.PRESETS.items():
            tk.Radiobutton(left, text=text, value=key, variable=self.preset_var, command=self._on_layout_change,
                           bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG, activeforeground=FG,
                           font=FONT, anchor="w").pack(fill="x")

        self.label(left, "Responder H width", fg=MUTED, size=9).pack(fill="x", pady=(12, 0))
        self.ratio_var = tk.DoubleVar(value=round(self.s["ratio"] * 100))
        tk.Scale(left, from_=20, to=50, orient="horizontal", variable=self.ratio_var, resolution=1,
                 command=lambda v: self._on_layout_change(), bg=BG, fg=FG, troughcolor=PANEL,
                 highlightthickness=0, length=260).pack(fill="x")
        quick = tk.Frame(left, bg=BG)
        quick.pack(fill="x")
        for txt, v in (("¼", 25), ("⅓", 33.33), ("40 %", 40), ("½", 50)):
            self.btn(quick, txt, lambda v=v: (self.ratio_var.set(round(v)), self._on_layout_change()),
                     small=True).pack(side="left", padx=(0, 4))

        self.other_frame = tk.Frame(left, bg=BG)
        self.label(self.other_frame, "Responder H screen", fg=MUTED, size=9).pack(fill="x", pady=(12, 0))
        self.other_cb = ttk.Combobox(self.other_frame, state="readonly", font=FONT, width=34)
        self.other_cb.pack(fill="x", pady=(2, 0))
        self.other_cb.bind("<<ComboboxSelected>>", lambda e: self._on_layout_change())

        self.auto_var = tk.BooleanVar(value=self.s["apply_on_start"])
        self.auto_chk = tk.Checkbutton(
            left, text="Arrange automatically when VM Desk opens", variable=self.auto_var,
            command=self._on_layout_change, bg=BG, fg=MUTED, selectcolor=PANEL, activebackground=BG,
            activeforeground=FG, font=("Segoe UI", 9), anchor="w")
        self.auto_chk.pack(fill="x", pady=(14, 4))
        self.btn(left, "🖥 Arrange windows now", self.arrange_and_step_aside, bg=ACCENT, fg="#1a1405",
                 bold=True).pack(fill="x", pady=(6, 0))
        self.layout_info = self.label(left, "", fg=MUTED, size=9, wraplength=280)
        self.layout_info.pack(fill="x", pady=(8, 0))

        self.label(right, "Preview", fg=MUTED, size=9).pack(fill="x")
        self.preview = tk.Canvas(right, bg=PANEL, highlightthickness=0)
        self.preview.pack(fill="both", expand=True, pady=(2, 0))
        self.preview.bind("<Configure>", lambda e: self._draw_preview())

        # --- taille fixe de l'image de la VM, pour un partage d'écran propre (Meet, Teams…)
        c, i = self.card(right, "📐 VM screen size (for Meet / Teams / Zoom)")
        c.pack(fill="x", pady=(10, 0))
        self.label(i, "Give the VM a fixed 16:9 screen, so the people watching see a normal wide "
                      "screen instead of a window that changes shape. Share that VMware window in "
                      "the call. The smaller the size, the BIGGER everything looks to them: pick the "
                      "monitor you want them to think they are looking at.",
                   fg=MUTED, size=9, bg=PANEL, wraplength=520).pack(fill="x", pady=(4, 6))
        row = tk.Frame(i, bg=PANEL)
        row.pack(fill="x")
        self.size_btns = []
        for gw, gh, name in lay.SHARE_SIZES:
            b = self.btn(row, f"{name} · {gw}×{gh}", lambda w=gw, h=gh: self.set_vm_size(w, h), small=True)
            b.pack(side="left", padx=(0, 6))
            self.size_btns.append((b, gw, gh, name))
        self.max_btn = self.btn(row, "Max 16:9", self.set_vm_size_max, bg=BLUE, fg="#06121f", small=True)
        self.max_btn.pack(side="left")
        self.size_state = self.label(i, "", fg=MUTED, size=9, bg=PANEL, wraplength=520)
        self.size_state.pack(fill="x", pady=(8, 0))

        # VMware empile titre, menus, outils, onglet et barre d'état autour de l'image : autant
        # de place en moins. L'onglet et la barre d'état se cachent dans preferences.ini.
        bars = tk.Frame(i, bg=PANEL)
        bars.pack(fill="x", pady=(8, 0))
        self.bars_btn = self.btn(bars, "", self.toggle_vm_bars, small=True)
        self.bars_btn.pack(side="left")
        self.btn(bars, "↥ Bars off the screen edge", self.vm_image_fills_its_half,
                 small=True).pack(side="left", padx=6)
        self.bars_state = self.label(bars, "", fg=MUTED, size=9, bg=PANEL, wraplength=380)
        self.bars_state.pack(side="left", padx=8)

        self._fill_monitors()
        self.refresh_vm_size()

    def _fill_monitors(self):
        self.mons = lay.monitors()
        labels = [m.label for m in self.mons]
        self.mon_cb["values"] = labels
        self.other_cb["values"] = labels
        if labels:
            self.mon_cb.current(min(self.s["monitor"], len(labels) - 1))
            self.other_cb.current(min(self.s["other_monitor"], len(labels) - 1))
        if len(self.mons) < 2 and self.s["preset"] == "vm_full_other":
            self.preset_var.set("responder_left")
        self._on_layout_change(save=False)

    def _on_layout_change(self, save: bool = True):
        self.s["preset"] = self.preset_var.get()
        pct = float(self.ratio_var.get())
        self.s["ratio"] = 1 / 3 if round(pct) == 33 else pct / 100  # « ⅓ » = un tiers exact
        self.s["monitor"] = max(0, self.mon_cb.current())
        self.s["other_monitor"] = max(0, self.other_cb.current())
        self.s["apply_on_start"] = bool(self.auto_var.get())
        # Pourcentage trop petit pour la largeur minimale de Responder H : il ne rétrécirait pas
        # et déborderait sur la VM. On remonte au minimum possible sur cet écran.
        mon0 = self._screen_mon()
        if mon0 and not getattr(self, "_fixing_ratio", False):
            mini = lay.RESPONDER_MIN_W / mon0.work[2]
            if self.s["ratio"] < mini:
                self._fixing_ratio = True
                self.s["ratio"] = mini
                self.ratio_var.set(round(mini * 100 + 0.5))
                self._fixing_ratio = False
                self.layout_info.configure(
                    text=f"⚠ Responder H cannot be narrower than {lay.RESPONDER_MIN_W} px: "
                         f"raised to {round(mini * 100 + 0.5)} % on this screen.", fg=ORANGE)
        two = self.s["preset"] == "vm_full_other"
        # « VM en plein écran » n'a de sens que si Responder H va sur un AUTRE écran : sinon les
        # deux fenêtres se superposent et l'arrangement a l'air de ne rien faire.
        if two and len(self.mons) > 1 and self.s["other_monitor"] == self.s["monitor"]:
            self.s["other_monitor"] = next(i for i in range(len(self.mons)) if i != self.s["monitor"])
            self.other_cb.current(self.s["other_monitor"])
        if two and not self.other_frame.winfo_manager():
            self.other_frame.pack(fill="x", before=self.auto_chk)  # choix de l'écran de Responder H
        elif not two and self.other_frame.winfo_manager():
            self.other_frame.pack_forget()
        if two and len(self.mons) < 2:
            self.layout_info.configure(text="⚠ Only one screen is connected: plug in a second screen for this "
                                            "layout.", fg=ORANGE)
        else:
            self.layout_info.configure(text="", fg=MUTED)
        if save:
            save_settings(self.s)
        self._draw_preview()

    def _layout_targets(self):
        if not self.mons:
            return None
        mon = self.mons[min(self.s["monitor"], len(self.mons) - 1)]
        other = self.mons[min(self.s["other_monitor"], len(self.mons) - 1)] if len(self.mons) > 1 else None
        if other is mon:
            other = next((m for m in self.mons if m is not mon), None)
        return mon, other

    def _draw_preview(self):
        c = self.preview
        c.delete("all")
        t = self._layout_targets()
        if not t:
            return
        mon, other = t
        cw, ch = max(50, c.winfo_width()), max(50, c.winfo_height())
        xs = [m.x for m in self.mons] + [m.x + m.w for m in self.mons]
        ys = [m.y for m in self.mons] + [m.y + m.h for m in self.mons]
        minx, miny, spanx, spany = min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
        k = min((cw - 40) / spanx, (ch - 40) / spany)
        ox, oy = (cw - spanx * k) / 2, (ch - spany * k) / 2
        tx = lambda x, y: (ox + (x - minx) * k, oy + (y - miny) * k)
        for m in self.mons:
            x0, y0 = tx(m.x, m.y)
            x1, y1 = tx(m.x + m.w, m.y + m.h)
            c.create_rectangle(x0, y0, x1, y1, fill="#101216", outline=BORDER, width=2)
            c.create_text(x0 + 8, y1 - 10, text=f"Screen {m.index + 1}", fill=MUTED, anchor="w",
                          font=("Segoe UI", 8))
        r_rect, v_rect = lay.compute(self.s["preset"], self.s["ratio"], mon, other)
        for (x, y, w, h), color, fill, txt in ((v_rect, BLUE, "#1b3149", "VM (VMware)"),
                                                (r_rect, ACCENT, "#3d3419", "Responder H")):
            x0, y0 = tx(x, y)
            x1, y1 = tx(x + w, y + h)
            c.create_rectangle(x0 + 3, y0 + 3, x1 - 3, y1 - 3, fill=fill, outline=color, width=2)
            c.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=f"{txt}\n{w} × {h}", fill=color,
                          font=("Segoe UI", 10, "bold"), justify="center")

    def arrange_and_step_aside(self):
        """Arrange, puis VM Desk se réduit : sinon sa propre fenêtre reste au milieu et cache
        justement ce qu'on vient de placer. Un clic dans la barre des tâches le ramène."""
        self.apply_layout()
        self.root.after(1200, self.root.iconify)

    def apply_layout(self):
        t = self._layout_targets()
        if not t:
            self.log("No screen found.", "bad")
            return
        mon, other = t
        if self.s["preset"] == "vm_full_other" and other is None:
            self.log("This layout needs a second screen.", "warn")
            return
        _, v_rect = lay.compute(self.s["preset"], self.s["ratio"], mon, other)
        rh, vh = lay.apply(self.s["preset"], self.s["ratio"], mon, other)
        missing = [n for n, ok in (("Responder H", rh), ("VMware", vh)) if not ok]
        if missing:
            self.log(f"Arranged · not open: {', '.join(missing)} (open it, then arrange again).", "warn")
        else:
            self.log(f"Arranged: {lay.PRESETS[self.s['preset']]} · Responder H {round(self.s['ratio'] * 100)} %.",
                     "ok")
        # Arranger ne fait que ça : poser les deux fenêtres aux rectangles calculés depuis le
        # pourcentage. Le calage de l'image de la VM (barres hors écran) reste un geste à part,
        # le bouton « ↥ Bars off the screen edge » de la carte 📐.
        self.refresh_vm_size()

    # ------------------------------------------- taille fixe de l'image de la VM
    def _screen_mon(self):
        return self.mons[min(self.s["monitor"], len(self.mons) - 1)] if self.mons else None

    def refresh_vm_size(self):
        """Taille actuelle de l'image de la VM, et ce qui tient sur l'écran choisi."""
        if not hasattr(self, "size_state"):
            return
        vm = lay.find_vmware()
        guest = lay.guest_rect(vm) if vm else None
        mon = self._screen_mon()
        self._paint_bars_btn()
        for b, gw, gh, name in self.size_btns:
            self.enable(b, bool(guest), PANEL, FG)
            fits = bool(guest) and bool(mon) and lay.fits_on(gw, gh, vm, mon)
            b.configure(text=f"{name} · {gw}×{gh}" + ("" if fits else " ⚠"))
        self.enable(self.max_btn, bool(guest), BLUE, "#06121f")
        if not guest:
            self.size_state.configure(
                text="The VM is not running: start it, its screen is what gets resized.", fg=MUTED)
            return
        txt = f"Now: {guest[2]} × {guest[3]}"
        if mon:
            best = lay.biggest_16_9(vm, mon)
            txt += f"   ·   biggest 16:9 on this screen: {best[0]} × {best[1]}"
            too_big = [f"{gw}×{gh}" for _, gw, gh, _n in self.size_btns if not lay.fits_on(gw, gh, vm, mon)]
            if too_big:
                txt += (f"\n⚠ {', '.join(too_big)} needs more room than this screen has (VMware's bars "
                        "take ~150 px): for that one use VMware > View > Full screen.")
        self.size_state.configure(text=txt, fg=MUTED)

    def vm_image_fills_its_half(self):
        """L'IMAGE de la VM occupe exactement la place où tu as mis sa fenêtre : les barres de
        VMware, qu'on ne peut pas enlever en mode fenêtré, sortent par le haut de l'écran."""
        vm = lay.find_vmware()
        if not vm or not lay.guest_rect(vm):
            self.log("Start the VM first: its image is not visible.", "warn")
            return
        rect = lay.frame_rect(vm)  # on garde la place que tu as donnée à la fenêtre
        mon0 = self._screen_mon()
        if mon0:  # jusqu'au bas de la zone utile, pas sous la barre des tâches
            wx, wy, ww, wh = mon0.work
            rect = (rect[0], wy, rect[2], wh)
        self.log("Fitting the VM image to its place…")
        self.bg_task(self._fill_place, vm, rect, self._screen_mon(), done=self._filled_place)

    @staticmethod
    def _fill_place(vm, rect, mon):
        """Un seul clic doit suffire : on cale la fenêtre sur la taille que la VM a RÉELLEMENT
        prise, pas sur celle demandée. Puis on VÉRIFIE qu'il ne reste pas une bande de bureau
        sous la VM, et on essaie de l'absorber. Retourne (image, bande restante en pixels)."""
        img = lay.place_image(vm, *rect)
        return img, (lay.bottom_gap(vm, *rect) if img else 0)

    def _filled_place(self, res):
        if isinstance(res, Exception) or not res or not res[0]:
            self.log(f"Could not fit the VM image: {res}", "warn")
            self.refresh_vm_size()
            return
        img, gap = res
        self.log(f"VM image: {img[2]} × {img[3]} at {img[0]},{img[1]} · VMware's bars pushed above "
                 "the screen edge.", "ok")
        if gap > 2:  # vérification d'après-coup : on dit la bande qui reste, et pourquoi
            self.log(f"⚠ {gap} px of desktop still show under the VM: VMware caps its window "
                     "height and keeps ~120 px of bars, so in windowed mode its image cannot "
                     "fill the whole area. Everything else is placed to the pixel.", "warn")
        self.refresh_vm_size()

    def _paint_bars_btn(self):
        hidden = vmw.bars_hidden()
        self.bars_btn.configure(text="Show VMware's tab bar" if hidden else "Hide VMware's tab bar")
        self.bars_state.configure(
            text=("✔ tab bar hidden (~30 px). The bottom strip stays: VMware ignores its own "
                  "statusBar setting and caps its window height, so in windowed mode it keeps "
                  "~120 px of bars. Everything else is placed to the pixel."
                  if hidden else
                  "VMware's tab bar eats ~30 px — hide it for a taller VM image."))

    def toggle_vm_bars(self):
        """Cache l'onglet et la barre d'état de VMware. VMware réécrit preferences.ini en
        quittant : s'il est ouvert, on attend sa fermeture au lieu d'écrire pour rien."""
        hide = not vmw.bars_hidden()
        self._bars_hide = hide
        if vmw.vmware_gui_running():
            if not messagebox.askyesno(
                    "VM Desk",
                    "VMware is open, and it rewrites its own settings when it closes — "
                    "changing them now would be lost.\n\n"
                    "Apply as soon as you close VMware?\n"
                    "(close it when you like, even later; then open it again)",
                    parent=self.root):
                return
            self.log("Waiting for VMware to close, then the bars will be hidden…")
            self.bg_task(self._write_bars_when_closed, hide, done=self._bars_written)
            return
        self.bg_task(vmw.write_ui_prefs, hide, done=self._bars_written)

    def _write_bars_when_closed(self, hide: bool):
        for _ in range(1800):  # jusqu'à 1 h d'attente, puis on abandonne proprement
            if not vmw.vmware_gui_running():
                time.sleep(1)  # laisse VMware finir d'écrire son fichier
                return vmw.write_ui_prefs(hide)
            time.sleep(2)
        raise RuntimeError("VMware stayed open for an hour: nothing was changed.")

    def _bars_written(self, res):
        if isinstance(res, Exception):
            self.log(f"Bars not changed: {res}", "warn")
        else:
            self.log(("VMware's tab and status bars hidden" if self._bars_hide
                      else "VMware's bars restored")
                     + f" (backup: {res.name}) · open VMware again to see it.", "ok")
        self._paint_bars_btn()

    def set_vm_size(self, gw: int, gh: int):
        vm = lay.find_vmware()
        if not vm or not lay.guest_rect(vm):
            self.log("Start the VM first: its screen is not visible.", "warn")
            self.refresh_vm_size()
            return
        self.size_state.configure(text=f"Setting the VM screen to {gw} × {gh}… "
                                       "(Windows inside the VM changes resolution, ~1 s)", fg=ORANGE)
        self.bg_task(lay.fit_guest, vm, gw, gh, self._screen_mon(),
                     done=lambda res: self._vm_size_done(res, gw, gh))

    def set_vm_size_max(self):
        vm, mon = lay.find_vmware(), self._screen_mon()
        if not vm or not mon or not lay.guest_rect(vm):
            self.log("Start the VM first: its screen is not visible.", "warn")
            return
        self.set_vm_size(*lay.biggest_16_9(vm, mon))

    def _vm_size_done(self, res, gw: int, gh: int):
        if isinstance(res, Exception):
            self.log(f"Could not resize the VM screen: {res}", "bad")
        elif res is None:
            self.log("The VM screen disappeared (VM stopped?).", "warn")
        elif tuple(res) == (gw, gh):
            self.log(f"VM screen set to {gw} × {gh} (16:9) · share this VMware window in the call.", "ok")
        else:
            self.log(f"VM screen is {res[0]} × {res[1]}, not {gw} × {gh}. Either it does not fit on this "
                     "screen, or VMware > View > Autofit > Autofit Guest is unticked (the VM then keeps "
                     "its own resolution).", "warn")
        self.refresh_vm_size()

    # ============================================================ Devices
    def _build_devices(self):
        f = self.tabs["devices"]
        self.label(f, "Give a USB keyboard / mouse to the VM: it then works ONLY inside the VM, and your PC "
                      "keeps its own. Internal and Bluetooth devices cannot be given to the VM.",
                   fg=MUTED, size=9, wraplength=800).pack(fill="x", padx=14, pady=(12, 6))
        box = tk.Frame(f, bg=BORDER)
        box.pack(fill="x", padx=14)
        cols = ("type", "conn", "id", "where")
        self.tree = ttk.Treeview(box, columns=cols, show="tree headings", height=7, selectmode="browse")
        self.tree.heading("#0", text="Device")
        for c, t, w in (("type", "Type", 140), ("conn", "Connection", 100), ("id", "USB id", 95),
                        ("where", "Used by", 120)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w", stretch=False)
        self.tree.column("#0", width=320, anchor="w", stretch=True)
        self.tree.pack(fill="x", padx=1, pady=1)
        self.tree.tag_configure("vm", foreground=BLUE)
        self.tree.tag_configure("pc", foreground=FG)
        self.tree.tag_configure("fixed", foreground=MUTED)
        self.tree.tag_configure("warn", foreground=ORANGE)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._paint_dev_buttons())

        row = tk.Frame(f, bg=BG)
        row.pack(fill="x", padx=14, pady=8)
        self.give_btn = self.btn(row, "→ Give to the VM", self.give_to_vm, bg=BLUE, fg="#06121f", bold=True)
        self.give_btn.pack(side="left")
        self.back_btn = self.btn(row, "← Back to the PC", self.back_to_pc)
        self.back_btn.pack(side="left", padx=8)
        self.btn(row, "⟳ Refresh", self.refresh_devices).pack(side="right")
        self.dev_hint = self.label(f, "", fg=MUTED, size=9, wraplength=800)
        self.dev_hint.pack(fill="x", padx=14)

        c, i = self.card(f, "🛡 Safety & input isolation")
        c.pack(fill="x", padx=14, pady=(10, 12))
        self.hid_state = self.label(i, "", fg=MUTED, size=9, bg=PANEL, wraplength=760)
        self.hid_state.pack(fill="x", pady=(4, 6))
        r = tk.Frame(i, bg=PANEL)
        r.pack(fill="x")
        self.lasthid_btn = self.btn(r, "Turn off 'last keyboard/mouse' option (safer)", self.disable_last_hid,
                                    small=True)
        self.lasthid_btn.pack(side="left")
        self.label(i, "Keep your PC's keyboard and mouse out of the VM: VMware > Edit > Preferences > Input, untick "
                      "“Grab keyboard and mouse input on mouse click” and “… on key press”. The button below "
                      "writes these settings for you (experimental: VMware must be closed; check the menu "
                      "afterwards).", fg=MUTED, size=9, bg=PANEL, wraplength=760).pack(fill="x", pady=(10, 6))
        r2 = tk.Frame(i, bg=PANEL)
        r2.pack(fill="x")
        self.btn(r2, "Isolate PC input from the VM", lambda: self.set_isolation(True), bg="#343946",
                 small=True).pack(side="left")
        self.btn(r2, "Restore VMware defaults", lambda: self.set_isolation(False), bg="#343946", small=True).pack(
            side="left", padx=6)
        self.iso_state = self.label(r2, "", fg=MUTED, size=9, bg=PANEL)
        self.iso_state.pack(side="left", padx=10)

    def refresh_devices(self):
        self.bg_task(dv.list_input_devices, done=self._show_devices)

    def _vmx_file(self):
        try:
            return vmw.VmxFile(self.vmx()) if self.vmx() else None
        except OSError:
            return None

    def _show_devices(self, res):
        if isinstance(res, Exception):
            self.log(f"Devices: {res}", "bad")
            return
        self.devs = res
        vf = self._vmx_file()
        in_vm = {vmw.norm_vidpid(v) for v in (vf.autoconnect().values() if vf else [])}
        # donnés à la VM mais sans le quirk « allow » : VMware annulera l'auto-connexion
        broken = {vp for vp in in_vm if vf and ":" in vp and not vf.has_quirk(*vp.split(":", 1))}
        self.tree.delete(*self.tree.get_children())
        for d in self.devs:
            if d.bus == "usb":
                vp = vmw.norm_vidpid(d.key)
                where, tag = (("VM ⚠ needs the fix", "warn") if vp in broken else
                              ("VM (at start)", "vm") if vp in in_vm else ("PC", "pc"))
            else:
                where, tag = "PC only", "fixed"
            conn = {"usb": "USB", "bluetooth": "Bluetooth", "internal": "Built-in"}[d.bus]
            self.tree.insert("", "end", iid=d.key, text=d.name, values=(d.kind_label, conn,
                             d.key if d.bus == "usb" else "—", where), tags=(tag,))
        present = {vmw.norm_vidpid(d.key) for d in self.devs if d.bus == "usb"}
        for vp in sorted(in_vm - present):
            # donné à la VM mais absent de la liste : autre type d'appareil (webcam, clé USB…),
            # ou clavier/souris débranché ou déjà passé dans la VM
            self.tree.insert("", "end", iid=f"vm:{vp}", text="Other USB device (webcam, storage…) or unplugged",
                             values=("—", "USB", vp, "VM (at start)"), tags=("vm",))
        kb = sum(1 for d in self.devs if "keyboard" in d.kinds and not (d.bus == "usb" and vmw.norm_vidpid(d.key) in in_vm))
        ms = sum(1 for d in self.devs if "mouse" in d.kinds and not (d.bus == "usb" and vmw.norm_vidpid(d.key) in in_vm))
        usb_free = [d for d in self.devs if d.can_go_to_vm and vmw.norm_vidpid(d.key) not in in_vm]
        txt = f"PC: {kb} keyboard{'s' if kb != 1 else ''}, {ms} mouse/touchpad · VM: {len(in_vm)} USB device(s) at start"
        if not any(d.bus == "usb" for d in self.devs):
            txt += "\nNo USB keyboard/mouse plugged in: plug one in to give it to the VM."
        elif usb_free:
            txt += f"\n{len(usb_free)} USB device(s) can go to the VM (Devices tab)."
        if broken & present:
            txt += (f"\n⚠ {len(broken & present)} device(s) are listed for the VM but miss the “allow” line: "
                    "VMware will keep them on the PC. Select one and click → Give to the VM again.")
        self.dev_state.configure(text=txt, fg=FG)
        self._paint_dev_buttons()
        self._paint_hid_state(vf)

    def _selected_dev(self):
        sel = self.tree.selection()
        if not sel:
            return None, None
        key = sel[0]
        if key.startswith("vm:"):
            vp = key[3:]
            return None, vp
        return next((d for d in self.devs if d.key == key), None), None

    def _paint_dev_buttons(self):
        d, orphan = self._selected_dev()
        vf = self._vmx_file()
        in_vm = {vmw.norm_vidpid(v) for v in (vf.autoconnect().values() if vf else [])}
        can_give = bool(d and d.can_go_to_vm and (vmw.norm_vidpid(d.key) not in in_vm
                                                  or (vf and not vf.has_quirk(d.vid, d.pid))))
        can_back = bool(orphan or (d and d.bus == "usb" and vmw.norm_vidpid(d.key) in in_vm))
        self.enable(self.give_btn, can_give, BLUE, "#06121f")
        self.enable(self.back_btn, can_back, "#343946", FG)
        if d and not d.can_go_to_vm:
            hint = "Built-in / Bluetooth devices always stay on the PC."
        elif self.vm_running:
            hint = ("⚠ The VM is running: changes apply at its next start. To move a device right now: "
                    "VMware > VM > Removable Devices > (device) > Connect (Disconnect from host).")
        else:
            hint = "Changes are saved in the VM settings (.vmx, backed up first) and apply when the VM starts."
        self.dev_hint.configure(text=hint, fg=ORANGE if self.vm_running else MUTED)

    def _edit_vmx(self, change, ok_msg: str):
        vf = self._vmx_file()
        if not vf:
            self.log("No VM selected.", "bad")
            return
        if self.vm_running:
            messagebox.showwarning("VM Desk", "Shut down the VM first: VMware rewrites its settings when it "
                                              "stops, so changes made while it runs are lost.", parent=self.root)
            return
        try:
            change(vf)
            backup = vf.save()
        except Exception as exc:
            self.log(f"Could not change the VM settings: {exc}", "bad")
            return
        self.log(f"{ok_msg} (backup: {backup.name})", "ok")
        self.refresh_devices()

    def give_to_vm(self):
        d, _ = self._selected_dev()
        if not d:
            return
        vf = self._vmx_file()
        in_vm = {vmw.norm_vidpid(v) for v in (vf.autoconnect().values() if vf else [])}
        err = dv.safety_check(self.devs, d, in_vm)
        if err:
            messagebox.showerror("VM Desk", err, parent=self.root)
            return

        def change(v):
            v.set("usb.generic.allowHID", "TRUE")  # sinon VMware cache claviers et souris
            v.add_autoconnect(d.vid, d.pid, hid=True)  # hid=True : ajoute le quirk « allow »
        self._edit_vmx(change, f"{d.name} → VM at its next start")

    def back_to_pc(self):
        d, orphan = self._selected_dev()
        vid, pid = (d.vid, d.pid) if d else orphan.split(":")
        self._edit_vmx(lambda v: v.remove_autoconnect(vid, pid), f"{d.name if d else orphan} → back to the PC")

    def disable_last_hid(self):
        self._edit_vmx(lambda v: v.set("usb.generic.allowLastHID", None),
                       "Option 'give the last keyboard/mouse to the VM' turned off")

    def _paint_hid_state(self, vf):
        if not vf:
            self.hid_state.configure(text="No VM selected.")
            return
        allow = (vf.get("usb.generic.allowHID") or "").upper() == "TRUE"
        last = (vf.get("usb.generic.allowLastHID") or "").upper() == "TRUE"
        parts = [("✔ Keyboards/mice can be given to the VM (usb.generic.allowHID)." if allow else
                  "Keyboards/mice are hidden from the VM until you give one (allowHID is added automatically).")]
        quirks, active = len(vf.quirks()), len(vf.effective_quirks())
        if quirks:
            parts.append(f"✔ {active} device(s) carry the “allow” line (usb.quirks). Without it VMware cancels the "
                         "auto-connection of any keyboard or mouse, whatever the other options say.")
        if quirks > active:
            parts.append(f"⚠ {quirks - active} “allow” line(s) are out of the index run and ignored by VMware: "
                         "give one device back to the PC and take it again to renumber them.")
        if last:
            parts.append("⚠ usb.generic.allowLastHID is ON: VMware could take the LAST keyboard/mouse of your PC, "
                         "leaving the PC without input. Turn it off unless you really need it.")
        self.hid_state.configure(text="\n".join(parts), fg=ORANGE if (last or quirks > active) else MUTED)
        self.enable(self.lasthid_btn, last, ORANGE, "#1a1005")
        self.lasthid_btn.configure(text="Turn off 'last keyboard/mouse' option (safer)" if last
                                   else "✔ 'last keyboard/mouse' option is off")
        prefs = vmw.read_prefs()
        iso = all(prefs.get(k, "").upper() == v for k, v in vmw.INPUT_PREFS.items())
        self.iso_state.configure(text="● isolated" if iso else "● VMware defaults", fg=GREEN if iso else MUTED)

    def set_isolation(self, on: bool):
        try:
            backup = vmw.write_input_prefs(on)
        except Exception as exc:
            messagebox.showwarning("VM Desk", str(exc), parent=self.root)
            return
        self.log(("PC input isolated from the VM" if on else "VMware input defaults restored") +
                 f" (backup: {backup.name}). Check VMware > Edit > Preferences > Input.", "ok")
        self._paint_hid_state(self._vmx_file())

    # ============================================================ Network
    def _build_network(self):
        f = self.tabs["network"]
        self.net_banner = tk.Label(f, text="Checking…", bg=PANEL, fg=MUTED, font=("Segoe UI", 11, "bold"),
                                   anchor="w", justify="left", padx=14, pady=10, wraplength=800)
        self.net_banner.pack(fill="x", padx=14, pady=(12, 6))
        self.net_lines = self.label(f, "", fg=FG, size=10, wraplength=800)
        self.net_lines.pack(fill="x", padx=14, pady=(0, 10))

        row = tk.Frame(f, bg=BG)
        row.pack(fill="x", padx=14)
        self.btn(row, "⟳ Check again", self.refresh_network).pack(side="left")
        self.btn(row, "🌍 Check my public IP", self.check_public_ip).pack(side="left", padx=8)
        self.nat_btn = self.btn(row, "Switch the VM to NAT", self.switch_to_nat, bg=BLUE, fg="#06121f", bold=True)
        self.nat_btn.pack(side="left")
        self.pub_lbl = self.label(f, "", fg=MUTED, size=10, wraplength=800)
        self.pub_lbl.pack(fill="x", padx=14, pady=(10, 0))

        c, i = self.card(f, "Compare with the VM")
        c.pack(fill="x", padx=14, pady=(14, 12))
        self.label(i, "In NAT mode the VM goes out through your PC, so websites see the same public IP by design. "
                      "To double-check from inside the VM, open its browser at  https://api.ipify.org  and compare "
                      "with “Check my public IP” here: both numbers must be identical. In the VM, the proxy must be "
                      "off (Windows Settings > Network & Internet > Proxy) unless your network requires one.",
                   fg=MUTED, size=9, bg=PANEL, wraplength=760).pack(fill="x", pady=(4, 0))

    def refresh_network(self):
        vf = self._vmx_file()
        mode = vf.network_mode() if vf else "none"
        vmx, running = self.vmx(), self.vm_running

        def job():
            guest = vmw.guest_ip(vmx, timeout=12) if running and vmx else None
            return mode, net.check(mode, guest, running)
        self.bg_task(job, done=self._show_network)

    def _show_network(self, res):
        if isinstance(res, Exception):
            self.net_banner.configure(text=f"Network check failed: {res}", fg=RED)
            return
        mode, rep = res
        color = LEVEL_COLORS[rep.level]
        self.net_banner.configure(text=rep.title, fg=color)
        self.net_lines.configure(text="\n".join(rep.lines))
        self.net_state.configure(text=rep.title, fg=color)
        self.enable(self.nat_btn, mode != "nat", BLUE, "#06121f")
        self.nat_btn.configure(text="✔ VM already in NAT" if mode == "nat" else "Switch the VM to NAT")

    def check_public_ip(self):
        self.pub_lbl.configure(text="Asking a public website (api.ipify.org)…", fg=MUTED)
        self.bg_task(net.public_ip, done=lambda ip: self.pub_lbl.configure(
            text=(f"Your PC's public IP: {ip}   ·   the VM's browser must show the same at https://api.ipify.org"
                  if ip and not isinstance(ip, Exception) else "Could not reach the internet."),
            fg=FG if ip and not isinstance(ip, Exception) else RED))

    def switch_to_nat(self):
        if not messagebox.askyesno("VM Desk", "Switch the VM network to NAT?\n\nThe VM will use your PC's "
                                              "connection (same public IP). The .vmx is backed up first.",
                                   parent=self.root):
            return
        self._edit_vmx(lambda v: v.set("ethernet0.connectionType", "nat"), "VM network switched to NAT")
        self.refresh_network()

    # ============================================================ actions VM / Responder
    def start_vm(self):
        if not self.vmx():
            return
        self.log("Starting the VM…")
        self.bg_task(vmw.start_vm, self.vmx(), done=lambda r: (
            self.log("VM started." if r[0] else f"Could not start the VM: {r[1]}", "ok" if r[0] else "bad"),
            self.refresh_all()))

    def stop_vm(self):
        if not self.vmx() or not messagebox.askyesno("VM Desk", "Shut down the VM (like Start > Shut down "
                                                                "inside it)?", parent=self.root):
            return
        self.log("Shutting down the VM…")
        self.bg_task(vmw.stop_vm, self.vmx(), done=lambda r: (
            self.log("VM shut down." if r[0] else f"Could not shut down: {r[1]}", "ok" if r[0] else "warn"),
            self.refresh_all()))

    def launch_responder(self):
        if lay.find_responder():
            self.log("Responder H is already open.")
            return
        lnk = RESPONDER_DIR / "Responder H.lnk"
        try:
            if lnk.exists():
                os.startfile(str(lnk))
            else:
                pyw = RESPONDER_DIR / ".venv" / "Scripts" / "pythonw.exe"
                import subprocess
                subprocess.Popen([str(pyw), str(RESPONDER_DIR / "app.py")], cwd=str(RESPONDER_DIR),
                                 creationflags=0x08000000)
            self.log("Opening Responder H…")
        except OSError as exc:
            self.log(f"Could not open Responder H: {exc}", "bad")

    def launch_all(self):
        """Ouvre ce qui manque (Responder H, VM), attend leurs fenêtres, puis les dispose."""
        self.launch_responder()
        if self.vmx() and not self.vm_running:
            self.start_vm()

        def wait():
            for _ in range(90):  # jusqu'à 90 s (démarrage de VMware)
                if lay.find_responder() and lay.find_vmware():
                    time.sleep(1.5)  # laisse les fenêtres finir de s'ouvrir
                    return True
                time.sleep(1)
            return False
        self.log("Waiting for the windows…")
        self.bg_task(wait, done=lambda ok: self.apply_layout() if ok else self.log(
            "Responder H or VMware did not open within 90 s.", "warn"))

    # ============================================================ rafraîchissements
    def refresh_all(self):
        vmx = self.vmx()
        self.bg_task(lambda: vmw.is_running(vmx) if vmx else False, done=self._show_vm_state)
        self.refresh_devices()

    def _show_vm_state(self, running):
        self.vm_running = bool(running) and not isinstance(running, Exception)
        name = next((n for n, p in self.vms if p == self.vmx()), "—")
        if not self.vms:
            self.vm_state.configure(text="No VM found in VMware's library.", fg=RED)
        else:
            self.vm_state.configure(text=f"{name}: {'● running' if self.vm_running else '○ off'}",
                                    fg=GREEN if self.vm_running else MUTED)
        self._paint_dev_buttons()
        self.refresh_vm_size()  # la taille fixe n'a de sens que VM allumée
        self.refresh_network()

    def _tick(self):
        """Toutes les 3 s : état de Responder H, et les écrans branchés."""
        rh = lay.find_responder()
        self.rh_state.configure(text="● open" if rh else "○ not open", fg=GREEN if rh else MUTED)
        # un écran branché ou débranché pendant que VM Desk est ouvert : la liste, l'aperçu et
        # les pourcentages doivent suivre, sinon l'arrangement viserait l'ancienne géométrie
        now = [(m.x, m.y, m.w, m.h) for m in lay.monitors()]
        if now != [(m.x, m.y, m.w, m.h) for m in self.mons]:
            self._fill_monitors()
            self.log(f"Screens changed: {len(now)} connected. Layout updated.", "info")
        self.root.after(3000, self._tick)

    def on_close(self):
        self.s["geometry"] = self.root.geometry()
        save_settings(self.s)
        self.root.destroy()


def main():
    lay.make_dpi_aware()
    try:  # identité propre : son bouton et son icône dans la barre des tâches (pas « Python »)
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ResponderH.VMDesk")
    except Exception:
        pass
    root = tk.Tk()
    try:
        root.iconbitmap(default=str(HERE.parent / "assets" / "vmdesk.ico"))
    except tk.TclError:
        pass
    Desk(root)
    root.mainloop()


if __name__ == "__main__":
    main()
