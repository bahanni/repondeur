"""Répondeur H — écoute l'audio du PC et répond aux questions avec Gemini.

Lancement :  python app.py   (ou double-clic sur lancer.bat)
"""

from __future__ import annotations

import json
import os
import queue
import random
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

import numpy as np
from tkinter import filedialog, messagebox, simpledialog, ttk

import audio_capture as ac
import code_view
import documents
import image_ai
import pricing
from gemini_responder import (ANSWER_STYLES, DEFAULT_BACKUP, DEFAULT_MODELS, TRANSCRIBE_MODEL,
                              GeminiResponder)
from live_responder import LIVE_MODELS, LiveResponder, is_live

APP_DIR = Path(__file__).resolve().parent
UI_SCALE = 1.0  # échelle de l'écran (1,25 à 125 %) : à appliquer aux tailles fixes en pixels
SETTINGS_FILE = APP_DIR / "settings.json"
ENV_FILE = APP_DIR / ".env"
CONTEXT_FILE = APP_DIR / "contexte.txt"
CONTEXT_BACKUP = APP_DIR / "contexte_sauvegarde.txt"  # copie gardée quand on efface le contexte
IMAGE_CONTEXT_FILE = APP_DIR / "contexte_image.txt"   # Context image (lu seulement par l'IA image)
# Texte proposé dans « Image context » au premier lancement (modifiable, en anglais)
DEFAULT_IMAGE_CONTEXT = (
    "The screenshots show programming exercises from a coding exam or lab in a VMware virtual machine, "
    "mostly in Python or C++, sometimes in another language (Java, C, JavaScript, SQL...).\n"
    "For each exercise: identify the language, then solve it or correct it. If the code is wrong or "
    "says \"fix\" / \"debug\", find every bug and give the full corrected code. Give the complete code "
    "first, ready to paste, keeping the given function names, signatures and input/output format; "
    "then one short line per fix and the time complexity. Everything in English."
)

# Longueur des réponses, telle qu'affichée dans la barre d'état (clés : ANSWER_STYLES)
STYLE_LABELS = {
    "short": "1 to 3 sentences",
    "normal": "one short paragraph",
    "detailed": "a full, structured answer",
}

DEFAULTS = {
    "device": ac.DEFAULT_OUTPUT,
    "model": LIVE_MODELS[0],  # gemini-3.8-live : le plus rapide (≈ 0,9 s), mais plus cher
    "backup_model": DEFAULT_BACKUP,
    "topmost": False,  # coché à la demande ("Always on top") : sinon gêne pour changer de fenêtre
    "show_transcripts": False,
    "answer_style": "short",
    "answer_language": "en",  # langue des réponses (bouton FR / EN) : "en" ou "fr"
    # Ctrl+S / Ctrl+X depuis N'IMPORTE QUELLE fenêtre (pas seulement VMware). En échange,
    # Enregistrer et Couper ne marchent plus nulle part tant que Responder H est ouvert.
    "hotkeys_anywhere": False,
    # Micro de l'utilisateur : écouté EN PLUS de l'audio du PC, mais jamais répondu — ce qui est
    # dit au micro sert de contexte (« de quoi je suis en train de parler »). L'audio du PC reste
    # prioritaire : un extrait du micro qui chevauche la voix du PC est jeté.
    "mic_device": ac.DEFAULT_INPUT,
    "mic_context": False,
    "mic_keep": 10,  # nombre de phrases gardées dans le contexte
    # Touches simples : Q = Send audio, A = capture, \ = envoyer, Z = autre solution, sans Ctrl.
    # Tant qu'il est allumé, ces quatre touches ne peuvent plus être tapées (Ctrl+Alt+Q l'éteint).
    "solo_keys": False,
    "silence_ms": 700,
    "threshold_db": -45,
    "custom_instructions": "",
    "context_open": False,
    "context_height": 230,
    "fillers_enabled": True,
    "fillers": None,  # rempli avec DEFAULT_FILLERS
    "send_mode": "auto",  # "auto" : réponse à chaque pause · "manual" : seulement au Send
    "geometry": "640x760",
    # onglet Screen : captures VMware (Ctrl+S) analysées par une IA image
    "image_model": image_ai.DEFAULT_IMAGE_MODEL,
    "image_instructions": "",  # ancien champ, repris dans contexte_image.txt
    "image_keep": 5,          # analyses d'écran toujours lues par Gemini audio : les 5 dernières
    "screen_view": "split",   # onglet Screen : "split" (deux zones) ou "shared" (une seule zone)
    "tab": 0,
    "group_with_vm": True,       # Responder H + fenêtre VMware : réduire / restaurer / premier plan ensemble
    "screen_audio_open": True,   # onglet Screen : section « Audio processing » dépliée
    "screen_image_open": True,   # onglet Screen : section « Screen processing » dépliée
}

# Couleurs (thème sombre)
BG, PANEL, BORDER = "#15171c", "#1f2229", "#2c3039"
FG, MUTED = "#e8e8ea", "#8a8f99"
ACCENT, GREEN, ORANGE, BLUE, RED = "#ffcf6b", "#3ecf8e", "#f5a623", "#5aa9ff", "#ff6b6b"
FONT = ("Segoe UI", 10)
NO_BACKUP = "(none)"

# Phrases d'attente : texte fixe affiché instantanément, pendant que Gemini prépare la réponse.
DEFAULT_FILLERS = [
    "That's a good question.",
    "Let me think about that for a second…",
    "Sure. So…",
    "Great question, thank you.",
    "Hmm, to be precise…",
    "Right. So, concretely…",
    "Good question. I'd say that…",
    "Yes, so, actually…",
    "That's an interesting point.",
    "Absolutely. So…",
]
# anciennes phrases françaises par défaut : remplacées si l'utilisateur ne les a pas modifiées
_OLD_FR_FILLERS = [
    "C'est une bonne question.", "Alors, laissez-moi réfléchir une seconde…", "Oui, bien sûr. Alors…",
    "Très bonne question, merci.", "Hmm, pour être précis…", "D'accord. Alors, concrètement…",
    "Bonne question. Je dirais que…", "Oui, alors, en fait…", "C'est un point intéressant.",
    "Effectivement. Alors…",
]
FILLER_BG = "#2b2616"
SEND_KEY = "Ctrl+E"     # raccourci « Send », marche depuis n'importe quelle fenêtre pendant l'écoute
SOLO_TEXT = "⌨ Q A \\ Z"  # interrupteur des touches simples (Ctrl+Alt+Q fait la même chose)
MANUAL_MAX_S = 60       # mode manuel (modèles normaux) : on garde au plus la dernière minute entendue
MAX_BATCH = 10          # onglet Screen : captures au plus par envoi (Ctrl+S … Ctrl+X)


# ---------------------------------------------------------------- réglages
def on_screen(geometry: str) -> str:
    """Position mémorisée ramenée sur un écran branché maintenant : une fenêtre fermée sur un
    deuxième écran se rouvrirait sinon hors du bureau, invisible. Le calcul est dans
    vmdesk/layout.py ; s'il manque, on garde la position telle quelle."""
    try:
        if str(APP_DIR / "vmdesk") not in sys.path:
            sys.path.append(str(APP_DIR / "vmdesk"))
        import layout
        return layout.fit_geometry(geometry)
    except Exception:
        return geometry


def load_settings() -> dict:
    s = dict(DEFAULTS)
    try:
        s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    if not s.get("fillers") or s["fillers"] == _OLD_FR_FILLERS:
        s["fillers"] = list(DEFAULT_FILLERS)
    s["answer_style"] = {"court": "short", "détaillé": "detailed"}.get(s["answer_style"], s["answer_style"])
    if s.get("backup_model") == "(aucun)":
        s["backup_model"] = ""
    return s


def save_settings(s: dict):
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def load_env_key(*names: str) -> str | None:
    for var in names:
        if os.environ.get(var):
            return os.environ[var].strip()
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if k.strip() in names and v.strip():
                return v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return None


def save_env_key(name: str, key: str):
    lines = []
    if ENV_FILE.exists():
        lines = [
            l for l in ENV_FILE.read_text(encoding="utf-8").splitlines()
            if l.partition("=")[0].strip() != name
        ]
    lines.append(f"{name}={key}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_api_key() -> str | None:
    return load_env_key("GEMINI_API_KEY", "GOOGLE_API_KEY")


def save_api_key(key: str):
    save_env_key("GEMINI_API_KEY", key)


def load_openai_key() -> str | None:
    return load_env_key("OPENAI_API_KEY")


# --------------------------------------------------------------- application
class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.s = load_settings()
        self.ui_q: queue.Queue = queue.Queue()
        self.seg_q: queue.Queue = queue.Queue()
        self.listener: ac.AudioListener | None = None
        self.responder: GeminiResponder | None = None
        self.worker: threading.Thread | None = None
        self.busy = False
        self.speaking = False
        self.last_answer = ""
        self.current_answer = ""
        self.devices: list[ac.Device] = []
        # consommation de la session (depuis le lancement de l'application)
        self.stats = {"calls": 0, "tok_in": 0, "tok_out": 0, "usd": 0.0, "exact": True}
        self.listen_total = 0.0
        self.listen_since: float | None = None
        self._ctx_after = None
        self.live: LiveResponder | None = None  # mode Live (gemini-3.8-live) pendant l'écoute
        self._gen = 0  # incrémenté par Reset : les réponses des anciennes requêtes sont ignorées
        self._manual_buf: list = []  # mode manuel : phrases entendues depuis le dernier Send
        self._manual_lock = threading.Lock()
        self._manual_frames = 0      # mode manuel : durée de parole entendue (trames de 30 ms)
        self._api_key: str | None = None
        # onglet Screen : captures VMware analysées par l'IA image
        self.analyzer = image_ai.ImageAnalyzer()
        self.shots: list[dict] = []          # analyses terminées (contexte pour Gemini)
        self.shot_q: queue.Queue = queue.Queue()
        self.shot_worker: threading.Thread | None = None
        self.shot_pending = 0                # envois en attente ou en cours d'analyse
        self._img_gen = 0                    # ⟲ Reset : les analyses d'avant sont ignorées
        self._lang_btns: list[dict] = []     # boutons FR / EN des deux onglets
        self._solo_btns: list = []           # boutons « ⌨ Q A \ Z » des deux onglets
        # micro de l'utilisateur : écoute séparée, transcrite, qui n'alimente QUE le contexte
        self.mic_listener = None
        self._mic_capture: object | None = None
        self.mic_q: queue.Queue = queue.Queue()
        self.mic_worker: threading.Thread | None = None
        self.mic_lines: list[dict] = []      # phrases dites au micro (heure + texte)
        self._mic_btns: list = []            # boutons 🎤 des deux onglets
        self._mic_sync_after = None          # contexte renvoyé à l'IA, un peu après la phrase
        self._pc_voice_t = 0.0               # dernier instant où l'audio du PC parlait (priorité)
        self.batch: list[dict] = []          # pile : captures (Ctrl+S) pas encore envoyées (Ctrl+X)
        self._batch_imgs: list = []          # miniatures de la pile (gardées pour Tk)
        self.shot_answer = ""                # analyse en cours d'affichage
        self.img_stats = {"n": 0, "tok": 0, "usd": 0.0, "unknown": False}
        self._thumb = None                   # aperçu de la dernière capture (gardé pour Tk)
        self._ctx_sync_after = None
        # Historique des réponses de l'onglet Screen, par blocs (une réponse audio, une analyse
        # d'écran…). Sert à réafficher tout, anciennes réponses comprises, quand on passe de deux
        # zones à une zone partagée : un bloc n'est jamais coupé par un autre.
        self.answer_log: list[dict] = []
        self._entry_id = 0
        self._audio_entry: dict | None = None  # réponse audio en cours
        self._image_entry: dict | None = None  # analyse d'écran en cours
        # flèches ← → depuis n'importe quelle fenêtre (Windows uniquement)
        self.global_arrows = None
        self.capture_hotkey = None
        if sys.platform == "win32":
            try:
                from global_keys import GlobalArrows
                self.global_arrows = GlobalArrows(lambda key: self.ui_q.put(("key", key)))
            except Exception:
                self.global_arrows = None
            try:  # Ctrl+S / Ctrl+X : actifs tant que l'application est ouverte
                from screen_capture import CaptureHotkey
                self.capture_hotkey = CaptureHotkey(
                    lambda action: self.ui_q.put(("shot_key", action)),
                    anywhere=bool(self.s.get("hotkeys_anywhere")),
                    solo=bool(self.s.get("solo_keys")))
                self.capture_hotkey.start()
            except Exception:
                self.capture_hotkey = None

        root.title("Responder H")
        root.geometry(on_screen(self.s["geometry"]))
        # Largeur minimale en VRAIS pixels, sans la mettre à l'échelle : VM Desk doit pouvoir
        # donner à cette fenêtre une colonne étroite (un quart d'un écran 1920 = 480 px). Les
        # barres et les rangées de boutons s'adaptent d'elles-mêmes jusqu'à cette largeur.
        root.minsize(440, 420)
        root.configure(bg=BG)
        root.attributes("-topmost", bool(self.s["topmost"]))
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self._style()
        self._build()
        self.refresh_devices()
        self.show_filler()  # phrase d'attente prête dès l'ouverture
        self.root.bind("<Control-Return>", lambda e: self.force_send())
        self._after_id = self.root.after(30, self._drain)
        # Responder H + fenêtre de la VM = un seul groupe (réduire / restaurer / premier plan ensemble)
        self.window_group = None
        if sys.platform == "win32":
            self.root.after(300, self._start_window_group)

    def _start_window_group(self):
        try:
            import ctypes
            from window_group import WindowGroup
            self.root.update_idletasks()
            # identifiant lu ici, dans le fil de Tk (Tkinter ne doit pas être appelé depuis un autre fil)
            hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2) or self.root.winfo_id()
            self.window_group = WindowGroup(lambda: hwnd, lambda: bool(self.s.get("group_with_vm", True)))
            self.window_group.start()
        except Exception:
            self.window_group = None

    # ---------------------------------------------------------------- UI
    def _style(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure(
            "TCombobox", fieldbackground=PANEL, background=PANEL, foreground=FG,
            arrowcolor=FG, bordercolor=BORDER, lightcolor=PANEL, darkcolor=PANEL,
            selectbackground=PANEL, selectforeground=FG,
        )
        st.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", FG)])
        st.configure("Vertical.TScrollbar", background=PANEL, troughcolor=BG, bordercolor=BG,
                     arrowcolor=MUTED, lightcolor=PANEL, darkcolor=PANEL)
        self.root.option_add("*TCombobox*Listbox.background", PANEL)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", "#3a4050")
        self.root.option_add("*TCombobox*Listbox.font", FONT)
        st.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(12, 8, 12, 0))
        st.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(14, 5),
                     borderwidth=0, font=("Segoe UI", 10))
        st.map("TNotebook.Tab", background=[("selected", "#3a4050")], foreground=[("selected", FG)])

    def _btn(self, parent, text, cmd, bg=PANEL, fg=FG, bold=False):
        return tk.Button(
            parent, text=text, command=cmd, bg=bg, fg=fg, activebackground="#343946",
            activeforeground=FG, relief="flat", bd=0, padx=10, pady=5, cursor="hand2",
            font=("Segoe UI", 10, "bold" if bold else "normal"),
        )

    def _check(self, parent, text, var, cmd):
        return tk.Checkbutton(
            parent, text=text, variable=var, command=cmd, bg=BG, fg=MUTED, selectcolor=PANEL,
            activebackground=BG, activeforeground=FG, font=("Segoe UI", 9), bd=0,
            highlightthickness=0,
        )

    def _build(self):
        pad = {"padx": 12}

        # Onglets : Audio (l'interface d'origine, inchangée) et Screen (captures VMware)
        self.nb = ttk.Notebook(self.root, takefocus=0)
        self.nb.pack(fill="both", expand=True)
        tab = self.audio_tab = tk.Frame(self.nb, bg=BG)
        self.screen_tab = tk.Frame(self.nb, bg=BG)
        self.nb.add(tab, text="🎧 Audio")
        self.nb.add(self.screen_tab, text="🖥 Screen (VMware)")
        # Longueur des réponses : posée à droite, sur la barre d'onglets (place() au-dessus du
        # Notebook, qui n'accepte pas de widget dans sa barre).
        self._style_bar = self._style_switch(self.root)
        self._style_bar.place(relx=1.0, x=-12, y=12, anchor="ne")
        self._style_bar.lift()

        # Ligne 1 : source + démarrer
        top = tk.Frame(tab, bg=BG)
        top.pack(fill="x", pady=(12, 6), **pad)
        tk.Label(top, text="Source", bg=BG, fg=MUTED, font=FONT).pack(side="left")
        self.device_cb = ttk.Combobox(top, state="readonly", font=FONT)
        self.device_cb.pack(side="left", fill="x", expand=True, padx=8)
        self.device_cb.bind("<<ComboboxSelected>>", lambda e: self.on_device_change())
        self.start_btn = self._btn(top, "▶  Start", self.toggle, bg=GREEN, fg="#0b1a12", bold=True)
        self.start_btn.pack(side="left")
        self._mic_switch(top).pack(side="left", padx=(6, 0))

        # Ligne 2 : modèle + options
        row2 = tk.Frame(tab, bg=BG)
        row2.pack(fill="x", pady=(0, 6), **pad)
        tk.Label(row2, text="Model", bg=BG, fg=MUTED, font=FONT).pack(side="left")
        self.model_var = tk.StringVar(value=self.s["model"])
        self.model_cb = ttk.Combobox(row2, textvariable=self.model_var, values=LIVE_MODELS + DEFAULT_MODELS, font=FONT)
        self.model_cb.pack(side="left", fill="x", expand=True, padx=8)
        self.model_cb.bind("<<ComboboxSelected>>", lambda e: self.on_model_change())
        self.model_cb.bind("<FocusOut>", lambda e: self.on_model_change())
        self.model_cb.bind("<Return>", lambda e: self.on_model_change())
        self.ctx_btn = self._btn(row2, "📋 Context", self.open_context_window)  # fenêtre « Contexts »
        self.ctx_btn.pack(side="left", padx=(0, 6))
        self._btn(row2, "⚙", self.open_settings).pack(side="left")

        # Ligne 3 : statut + vu-mètre + infos
        row3 = tk.Frame(tab, bg=BG)
        row3.pack(fill="x", pady=(2, 8), **pad)
        self.dot = tk.Canvas(row3, width=12, height=12, bg=BG, highlightthickness=0)
        self.dot_id = self.dot.create_oval(1, 1, 11, 11, fill=MUTED, outline="")
        self.dot.pack(side="left")
        self.status_lbl = tk.Label(row3, text="Stopped", bg=BG, fg=MUTED, font=FONT, width=14, anchor="w")
        self.status_lbl.pack(side="left", padx=(6, 6))
        self.meter = tk.Canvas(row3, width=110, height=8, bg=PANEL, highlightthickness=0)
        self.meter.pack(side="left", pady=4)
        self.meter_bar = self.meter.create_rectangle(0, 0, 0, 8, fill=GREEN, outline="")
        self.meter_thr = self.meter.create_line(0, 0, 0, 8, fill=ORANGE)
        self.send_btn = self._btn(row3, f"⚡ Send  {SEND_KEY}", self.force_send)
        self.send_btn.pack(side="right")
        # mode d'envoi : Auto (réponse à chaque pause) ou Manual (seulement au Send / Ctrl+E)
        mode = tk.Frame(row3, bg=PANEL)
        mode.pack(side="right", padx=(0, 8))
        self.mode_btns = {}
        for key, label in (("manual", "Manual"), ("auto", "Auto")):  # packés à droite : Auto | Manual
            b = tk.Button(mode, text=label, command=lambda k=key: self.set_send_mode(k), relief="flat",
                          bd=0, padx=9, pady=5, cursor="hand2", takefocus=0,
                          activebackground="#343946", activeforeground=FG)
            b.pack(side="right")
            self.mode_btns[key] = b
        self._paint_mode()
        self.info_lbl = tk.Label(row3, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="e")
        self.info_lbl.pack(side="right", fill="x", expand=True, padx=8)

        # Phrase d'attente (toujours affichée ; ◀ ▶ ou les flèches du clavier pour en changer)
        self.filler_frame = tk.Frame(tab, bg=FILLER_BG)
        self._filler_btns = []
        for txt, step in (("▶", 1), ("◀", -1)):  # packés à droite en premier : toujours visibles
            b = tk.Button(
                self.filler_frame, text=txt, command=lambda st=step: self.cycle_filler(st),
                bg=FILLER_BG, fg=ACCENT, activebackground="#5a4a16", activeforeground=FG,
                relief="flat", bd=0, padx=8, cursor="hand2", font=("Segoe UI", 12), takefocus=0,
            )
            b.pack(side="right", fill="y")
            self._filler_btns.append(b)
        self.filler_lbl = tk.Label(
            self.filler_frame, text="", bg=FILLER_BG, fg=ACCENT, font=("Segoe UI", 14, "bold"),
            anchor="w", justify="left", padx=12, pady=8,
        )
        self.filler_lbl.pack(side="left", fill="x", expand=True)
        self._recent_fillers: list[str] = []
        self._filler_idx = -1
        self.root.bind(
            "<Configure>",
            lambda e: [lbl.configure(wraplength=max(200, self.root.winfo_width() - 130))
                       for lbl in (self.filler_lbl, getattr(self, "filler_lbl2", self.filler_lbl))]
            if e.widget is self.root else None,
        )
        # flèches ← → : changer de phrase d'attente (sauf quand on écrit dans un champ)
        self.root.bind_all("<Left>", lambda e: self._on_arrow(e, -1))
        self.root.bind_all("<Right>", lambda e: self._on_arrow(e, 1))
        self.root.bind_all("<Down>", lambda e: self._on_arrow(e, 0))  # ↓ = envoyer maintenant
        # Ctrl+E dans la fenêtre (pendant l'écoute, le raccourci Windows global prend le relais)
        self.root.bind_all("<Control-e>", lambda e: (self.force_send(), "break")[1])
        self.root.bind_all("<Control-E>", lambda e: (self.force_send(), "break")[1])

        # Bas (packé avant la zone de texte pour rester visible quand la fenêtre rétrécit)
        bottom = tk.Frame(tab, bg=BG)
        bottom.pack(side="bottom", fill="x", pady=10, **pad)
        self.topmost_var = tk.BooleanVar(value=self.s["topmost"])
        self.tr_var = tk.BooleanVar(value=self.s["show_transcripts"])
        self._responsive_row(bottom, [
            self._btn(bottom, "Clear", self.clear),
            self._btn(bottom, "Copy answer", self.copy_last),
            self._btn(bottom, "⟲ Reset", self.reset),
            self._solo_switch(bottom),
            self._lang_switch(bottom),
            self._check(bottom, "Transcripts", self.tr_var, self.on_transcripts),
            self._check(bottom, "Always on top", self.topmost_var, self.on_topmost),
        ], right=3)

        # Consommation (tokens + coût) juste au-dessus des boutons du bas
        self.stats_lbl = tk.Label(tab, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
        self.stats_lbl.pack(side="bottom", fill="x", pady=(6, 0), **pad)
        self._update_stats()

        # Contexte (en haut) et réponses (en bas), séparés par une barre qu'on peut faire glisser
        self.paned = tk.PanedWindow(
            tab, orient="vertical", bg="#2a2e37", sashwidth=8, bd=0, relief="flat",
            sashrelief="flat", opaqueresize=True,
        )
        self.paned.pack(fill="both", expand=True, **pad)
        self._build_context_panel()
        box = tk.Frame(self.paned, bg=BORDER)
        self.box = box
        self.paned.add(self.ctx_frame, minsize=150, height=int(self.s["context_height"]), stretch="never")
        self.paned.add(box, minsize=120, stretch="always")
        if not self.s["context_open"]:
            self.paned.paneconfigure(self.ctx_frame, hide=True)
        self.text = tk.Text(
            box, bg=PANEL, fg=FG, insertbackground=FG, wrap="word", relief="flat", bd=0,
            padx=12, pady=10, font=("Segoe UI", 11), spacing1=2, spacing3=2, height=8,
        )
        sb = ttk.Scrollbar(box, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        self.text.tag_configure("time", foreground=MUTED, font=("Segoe UI", 8))
        self.text.tag_configure("q", foreground=ACCENT, font=("Segoe UI", 11, "bold"), spacing1=6)
        self.text.tag_configure("a", foreground=FG, lmargin1=4, lmargin2=4)
        self.text.tag_configure("t", foreground=MUTED, font=("Segoe UI", 9, "italic"))
        self.text.tag_configure("lat", foreground=MUTED, font=("Segoe UI", 8))
        self.text.tag_configure("err", foreground=RED, font=("Segoe UI", 9))
        self.text.tag_configure("info", foreground=MUTED, font=("Segoe UI", 9))
        self.text.bind("<Key>", self._on_answers_key)
        self._write(
            "Click “Start”. Whenever a question is asked in the PC audio, the answer "
            "appears here. In Manual, press Send to get a title and a useful reply, "
            "even without a question.\n\n", "info"
        )

        # Onglet Screen (construit après : il reprend la source et le modèle audio ci-dessus)
        self._build_screen_tab()
        self.nb.select(1 if self.s.get("tab") == 1 else 0)
        self.nb.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    # ---------------------------------------------------------------- contexte
    def _build_context_panel(self):
        f = self.ctx_frame = tk.Frame(self.paned, bg=BG)
        head = tk.Frame(f, bg=BG)
        head.pack(fill="x")
        # boutons packés en premier : ils restent visibles si la fenêtre est étroite
        self._btn(head, "✔ Apply", self.validate_context, bg=GREEN, fg="#0b1a12", bold=True).pack(side="right")
        self._btn(head, "📄 Add a file", self.load_context_file).pack(side="right", padx=6)
        self._btn(head, "🗗 Window", self.open_context_window).pack(side="right")
        tk.Label(head, text="Context", bg=BG, fg=FG, font=("Segoe UI", 10, "bold")).pack(side="left")
        tk.Label(
            head, text="  Resume, skills, job offer, notes…", bg=BG, fg=MUTED, font=("Segoe UI", 9),
        ).pack(side="left")

        # pied : infos à gauche, effacement (loin du bouton Valider) à droite
        foot = tk.Frame(f, bg=BG)
        foot.pack(side="bottom", fill="x", pady=(0, 6))
        self.ctx_clear_btn = tk.Button(
            foot, text="", command=self.clear_or_restore_context, bg=BG, fg=RED, activebackground=BG,
            activeforeground=FG, relief="flat", bd=0, cursor="hand2", font=("Segoe UI", 8),
        )
        self.ctx_clear_btn.pack(side="right")
        self.ctx_info = tk.Label(foot, text="", bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w")
        self.ctx_info.pack(side="left", fill="x", expand=True)

        border = tk.Frame(f, bg=BORDER)
        border.pack(fill="both", expand=True, pady=(6, 4))
        self.ctx_text = tk.Text(
            border, height=4, bg=PANEL, fg=FG, insertbackground=FG, wrap="word", relief="flat",
            bd=0, padx=8, pady=6, font=("Segoe UI", 10), undo=True, autoseparators=True,
        )
        csb = ttk.Scrollbar(border, orient="vertical", command=self.ctx_text.yview)
        self.ctx_text.configure(yscrollcommand=csb.set)
        csb.pack(side="right", fill="y")
        self.ctx_text.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        self.ctx_text.bind("<<Modified>>", self._on_ctx_modified)
        try:
            self.ctx_text.insert("1.0", CONTEXT_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        self.ctx_text.edit_modified(False)
        self.ctx_text.edit_reset()  # Ctrl+Z ne doit pas effacer le contexte chargé au démarrage
        self._update_context_info()

    def context(self) -> str:
        return self.ctx_text.get("1.0", "end").strip()

    def _on_answers_key(self, e):
        """Zone des réponses en lecture seule : Ctrl+A / Ctrl+C permis, ← → changent la phrase
        d'attente, tout le reste est bloqué."""
        if e.keysym in ("Left", "Right"):
            self.cycle_filler(-1 if e.keysym == "Left" else 1)
            return "break"
        if e.keysym == "Down":
            self.force_send()
            return "break"
        if e.state & 4 and e.keysym.lower() in ("a", "c"):
            return None
        if e.state & 4 and e.keysym.lower() in ("e", "s", "x"):  # raccourcis aussi depuis les réponses
            {"e": self.force_send, "s": self.capture_screen, "x": self.send_shots}[e.keysym.lower()]()
        elif self.s.get("solo_keys") and not e.state & 0x20004:  # touches simples, sans Ctrl ni Alt
            fn = {"q": self.force_send, "a": self.capture_screen, "backslash": self.send_shots,
                  "z": self.second_solution}.get(e.keysym.lower())
            if fn:
                fn()
        return "break"

    def _context_shown(self) -> bool:
        return self.root.tk.getboolean(self.paned.panecget(self.ctx_frame, "hide")) is False

    def toggle_context(self):
        show = not self._context_shown()
        if not show and self.ctx_frame.winfo_height() > 50:
            self.s["context_height"] = self.ctx_frame.winfo_height()
        self.paned.paneconfigure(self.ctx_frame, hide=not show)
        self.s["context_open"] = show
        save_settings(self.s)
        if show:
            self.ctx_text.focus_set()
        else:
            self.root.focus_set()  # sinon les flèches iraient dans la zone de contexte cachée

    def _on_ctx_modified(self, _e=None):
        if not self.ctx_text.edit_modified():
            return
        self.ctx_text.edit_modified(False)
        # même texte dans l'onglet Screen et dans la fenêtre « Contexts » (si elle est ouverte)
        self._copy_text(self.ctx_text, getattr(self, "actx_text", None))
        self._copy_text(self.ctx_text, self._win_text("audio"))
        self._update_context_info(status="✎ editing…")
        if self._ctx_after:
            self.root.after_cancel(self._ctx_after)
        self._ctx_after = self.root.after(800, self.apply_context)  # enregistrement auto

    def _on_actx_modified(self, _e=None):
        """Audio context de l'onglet Screen modifié : recopié dans 📋 Context (qui l'enregistre)."""
        if not self.actx_text.edit_modified():
            return
        self.actx_text.edit_modified(False)
        self._copy_text(self.actx_text, self.ctx_text)

    @staticmethod
    def _copy_text(src: tk.Text, dst: tk.Text | None):
        """Recopie src dans dst s'ils diffèrent (sans boucle : une fois égaux, plus rien ne bouge)."""
        if dst is None:
            return
        text = src.get("1.0", "end-1c")
        if dst.get("1.0", "end-1c") == text:
            return
        pos, top = dst.index("insert"), dst.yview()[0]
        dst.delete("1.0", "end")
        dst.insert("1.0", text)
        dst.mark_set("insert", pos)
        dst.yview_moveto(top)

    def apply_context(self, status: str = "✔ saved"):
        if self._ctx_after:
            self.root.after_cancel(self._ctx_after)
        self._ctx_after = None
        text = self.context()
        if self.responder:
            self.responder.context = self.ai_context()  # + les captures d'écran analysées
        self._sync_live()
        try:
            if text:
                CONTEXT_FILE.write_text(text, encoding="utf-8")
            elif CONTEXT_FILE.exists():
                CONTEXT_FILE.unlink()
        except OSError as exc:
            status = f"⚠ could not save: {exc}"
        self._update_context_info(status=status)

    def validate_context(self):
        """Bouton « Valider » : applique tout de suite. Le panneau reste ouvert pour modifier."""
        self.apply_context(status=f"✔ applied at {time.strftime('%H:%M:%S')}")

    def _update_context_info(self, status: str = ""):
        text = self.context()
        tokens = pricing.estimate_tokens(text)
        prefix = f"{status} · " if status else ""
        if CONTEXT_BACKUP.exists() and not tokens:
            self.ctx_clear_btn.configure(text="↶ Restore cleared context", fg=ACCENT)
        else:
            self.ctx_clear_btn.configure(text="🗑 Clear all" if tokens else "", fg=RED)
        if not tokens:
            self.ctx_btn.configure(text="📋 Context", fg=FG)
            self.ctx_info.configure(text=prefix + "No context: Gemini answers from general knowledge.")
            return
        p, _ = pricing.price_for(self.s["model"])
        per_100 = 100 * tokens * p.text_in / 1e6
        self.ctx_btn.configure(text=f"📋 Context ({pricing.fmt_int(tokens)} tk)", fg=ACCENT)
        warn = "  ⚠ long context, sent with every sentence" if tokens > 20_000 else ""
        self.ctx_info.configure(
            text=f"{prefix}≈ {pricing.fmt_int(tokens)} tokens per sentence sent · "
                 f"+{pricing.fmt_usd(per_100)} per 100 sentences{warn}"
        )

    def load_context_file(self):
        paths = filedialog.askopenfilenames(
            parent=self.root, title="Add to context",
            filetypes=[("Documents", " ".join(f"*{e}" for e in documents.SUPPORTED)), ("All files", "*.*")],
        )
        for path in paths:
            try:
                content = documents.read_document(path)
            except Exception as exc:
                messagebox.showerror("Responder H", f"{Path(path).name} :\n{exc}", parent=self.root)
                continue
            sep = "\n\n" if self.context() else ""
            self.ctx_text.insert("end", f"{sep}--- {Path(path).name} ---\n{content}\n")
        if paths:
            self.ctx_text.see("end")
            self.apply_context()

    def clear_or_restore_context(self):
        text = self.context()
        if not text:  # contexte vide : le bouton sert à restaurer la dernière sauvegarde
            try:
                self.ctx_text.insert("1.0", CONTEXT_BACKUP.read_text(encoding="utf-8"))
                CONTEXT_BACKUP.unlink()
            except OSError:
                pass
            self.apply_context(status="↶ context restored")
            return
        if not messagebox.askyesno(
            "Responder H",
            "Clear ALL the context?\n\nA copy is kept: you can bring it back "
            "with “↶ Restore” or Ctrl+Z.",
            icon="warning", default="no", parent=self.root,
        ):
            return
        try:
            CONTEXT_BACKUP.write_text(text, encoding="utf-8")
        except OSError:
            pass
        self.ctx_text.delete("1.0", "end")
        self.apply_context(status="context cleared")

    # ------------------------------------------------------------ onglet Screen
    def _build_screen_tab(self):
        f = self.screen_tab
        pad = {"padx": 12}

        # ---- Traitement 1 : audio (mêmes réglages que l'onglet Audio, synchronisés)
        # Chaque section se replie avec son bouton Hide / Show, comme le panneau Context.
        self._sections: dict[str, tuple] = {}
        actl, abody = self._section(f, "screen_audio_open", "🎧 Audio", top_pad=8)
        self.audio_bar = actl
        # barre toujours visible : état · niveau audio · info · micro · Start/Stop · Send
        self.dot2 = tk.Canvas(actl, width=12, height=12, bg=BG, highlightthickness=0)
        self.dot2_id = self.dot2.create_oval(1, 1, 11, 11, fill=MUTED, outline="")
        self.dot2.pack(side="left")
        self.status_lbl2 = tk.Label(actl, text="Stopped", bg=BG, fg=MUTED, font=("Segoe UI", 9), width=16,
                                    anchor="w")
        self.status_lbl2.pack(side="left", padx=(5, 4))
        self.meter2 = tk.Canvas(actl, width=110, height=8, bg=PANEL, highlightthickness=0)
        self.meter2.pack(side="left", pady=4)
        self.meter2_bar = self.meter2.create_rectangle(0, 0, 0, 8, fill=GREEN, outline="")
        self.meter2_thr = self.meter2.create_line(0, 0, 0, 8, fill=ORANGE)
        self.send_btn2 = self._small_btn(actl, f"⚡ Send  {SEND_KEY}", self.force_send)
        self.send_btn2.pack(side="right", before=self.dot2)
        self.start_btn2 = self._small_btn(actl, "▶  Start", self.toggle, bg=GREEN, fg="#0b1a12", bold=True)
        self.start_btn2.pack(side="right", padx=(0, 6), before=self.dot2)
        self._mic_switch(actl).pack(side="right", padx=(0, 6), before=self.dot2)
        self.info_lbl2 = tk.Label(actl, text="", bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="e")
        self.info_lbl2.pack(side="right", fill="x", expand=True, padx=8)

        # corps (Show) : réglages seulement — Source, Model, Mode
        a1 = tk.Frame(abody, bg=BG)
        a1.pack(fill="x", pady=(2, 4), **pad)
        tk.Label(a1, text="Source", bg=BG, fg=MUTED, font=FONT, width=8, anchor="w").pack(side="left")
        self.device_cb2 = ttk.Combobox(a1, state="readonly", font=FONT)
        self.device_cb2.pack(side="left", fill="x", expand=True, padx=8)
        self.device_cb2.bind("<<ComboboxSelected>>", lambda e: self._on_device2_change())
        a2 = tk.Frame(abody, bg=BG)
        a2.pack(fill="x", pady=(0, 4), **pad)
        tk.Label(a2, text="Model", bg=BG, fg=MUTED, font=FONT, width=8, anchor="w").pack(side="left")
        # même variable que l'onglet Audio : changer l'un change l'autre
        self.model_cb2 = ttk.Combobox(a2, textvariable=self.model_var, values=self.model_cb["values"], font=FONT)
        self.model_cb2.pack(side="left", fill="x", expand=True, padx=8)
        for ev in ("<<ComboboxSelected>>", "<FocusOut>", "<Return>"):
            self.model_cb2.bind(ev, lambda e: self.on_model_change())
        # Auto / Manual : les mêmes que dans l'onglet Audio
        mode2 = tk.Frame(a2, bg=PANEL)
        mode2.pack(side="left")
        self.mode_btns2 = {}
        for key, label in (("auto", "Auto"), ("manual", "Manual")):
            b = tk.Button(mode2, text=label, command=lambda k=key: self.set_send_mode(k), relief="flat",
                          bd=0, padx=9, pady=4, cursor="hand2", takefocus=0,
                          activebackground="#343946", activeforeground=FG)
            b.pack(side="left")
            self.mode_btns2[key] = b
        self._paint_mode()

        # Audio context : le MÊME texte que 📋 Context de l'onglet Audio (contexte.txt), lu
        # seulement par Gemini audio. Modifier l'un modifie l'autre.
        actx = tk.Frame(abody, bg=BG)
        actx.pack(fill="x", pady=(2, 4), **pad)
        ahead = tk.Frame(actx, bg=BG)
        ahead.pack(fill="x")
        self._btn(ahead, "📄 Add a file", self.load_context_file).pack(side="right")
        self._btn(ahead, "🗗 Edit", self.open_context_window).pack(side="right", padx=(0, 6))
        tk.Label(ahead, text="Audio context", bg=BG, fg=FG, font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Label(ahead, text="  read only by Gemini audio: resume, job offer, topic… (same as 📋 Context)",
                 bg=BG, fg=MUTED, font=("Segoe UI", 8)).pack(side="left")
        aborder = self.actx_box = tk.Frame(actx, bg=BORDER)
        aborder.pack(fill="x", pady=(3, 0))
        self.actx_text = tk.Text(
            aborder, height=3, bg=PANEL, fg=FG, insertbackground=FG, wrap="word", relief="flat",
            bd=0, padx=8, pady=4, font=("Segoe UI", 9), undo=True,
        )
        acsb = ttk.Scrollbar(aborder, orient="vertical", command=self.actx_text.yview)
        self.actx_text.configure(yscrollcommand=acsb.set)
        acsb.pack(side="right", fill="y")
        self.actx_text.pack(side="left", fill="x", expand=True, padx=1, pady=1)
        self.actx_text.insert("1.0", self.context())
        self.actx_text.edit_modified(False)
        self.actx_text.edit_reset()
        self.actx_text.bind("<<Modified>>", self._on_actx_modified)
        self.actx_info = tk.Label(actx, text="", bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w")
        self.actx_info.pack(fill="x")
        tk.Frame(f, bg=BORDER, height=1).pack(fill="x", pady=(4, 0), **pad)

        # ---- Traitement 2 : image (captures VMware)
        sctl, sbody = self._section(f, "screen_image_open", "🖥 Screen", top_pad=4)
        self.screen_bar = sctl
        # barre toujours visible : état de l'analyse (retour : en attente / en cours / fini / erreur)
        # · Capture (Ctrl+S : ajoute à la pile) · Send (Ctrl+X : envoie la pile en une requête)
        self.send_shots_btn = self._small_btn(sctl, "📤 Send  Ctrl+X", self.send_shots,
                                              bg=ACCENT, fg="#1a1405", bold=True)
        self.send_shots_btn.configure(font=("Segoe UI", 9, "bold"))
        self.send_shots_btn.pack(side="right")
        self.shot_btn = self._small_btn(sctl, "📸 Capture  Ctrl+S", self.capture_screen)
        self.shot_btn.configure(font=("Segoe UI", 9))
        self.shot_btn.pack(side="right", padx=(0, 6))
        self.img_status_lbl = tk.Label(sctl, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
        self.img_status_lbl.pack(side="left", fill="x", expand=True)

        # corps (Show) : réglages seulement — modèle de l'IA image, Image context
        top = tk.Frame(sbody, bg=BG)
        top.pack(fill="x", pady=(2, 6), **pad)
        tk.Label(top, text="Image AI", bg=BG, fg=MUTED, font=FONT, width=8, anchor="w").pack(side="left")
        self.img_model_var = tk.StringVar(value=self.s["image_model"])
        self.img_model_cb = ttk.Combobox(
            top, textvariable=self.img_model_var, font=FONT,
            values=image_ai.GEMINI_IMAGE_MODELS + image_ai.OPENAI_IMAGE_MODELS,
        )
        self.img_model_cb.pack(side="left", fill="x", expand=True, padx=8)
        for ev in ("<<ComboboxSelected>>", "<FocusOut>", "<Return>"):
            self.img_model_cb.bind(ev, lambda e: self.on_image_model_change())

        # Pile : captures en attente d'envoi. Affichée EN BAS de l'onglet (visible même quand
        # « Screen processing » est replié), seulement quand elle n'est pas vide.
        brow = self.batch_row = tk.Frame(f, bg=BG)
        bhead = tk.Frame(brow, bg=BG)  # ligne de titre au-dessus : les aperçus ont toute la largeur
        bhead.pack(fill="x", pady=(0, 4))
        self.batch_clear_btn = self._btn(bhead, "✖ Clear", self.clear_batch)
        self.batch_clear_btn.configure(font=("Segoe UI", 8), padx=8, pady=2, takefocus=0)
        self.batch_clear_btn.pack(side="right")
        self.batch_lbl = tk.Label(bhead, text="", bg=BG, fg=ACCENT, font=("Segoe UI", 10, "bold"), anchor="w")
        self.batch_lbl.pack(side="left")
        tk.Label(bhead, text="   Ctrl+X sends · click = full size", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8)).pack(side="left")
        self.batch_thumbs = tk.Frame(brow, bg=BG)
        self.batch_thumbs.pack(fill="x")

        # (fournisseur / VMware trouvé : plus affiché, le libellé garde l'info pour le résumé)
        self.img_provider_lbl = tk.Label(sbody, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")

        # Context image : lu SEULEMENT par l'IA image (le 📋 Context de l'onglet Audio reste pour l'audio)
        ins = tk.Frame(sbody, bg=BG)
        ins.pack(fill="x", pady=(0, 6), **pad)
        ihead = tk.Frame(ins, bg=BG)
        ihead.pack(fill="x")
        self._btn(ihead, "📄 Add a file", self.load_image_context_file).pack(side="right")
        self._btn(ihead, "🗗 Edit", self.open_context_window).pack(side="right", padx=(0, 6))
        tk.Label(ihead, text="Image context", bg=BG, fg=FG, font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Label(ihead, text="  read only by the image AI: exercises, languages, how to answer…", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8)).pack(side="left")
        border = self.ictx_box = tk.Frame(ins, bg=BORDER)
        border.pack(fill="x", pady=(3, 0))
        self.img_ctx_text = tk.Text(
            border, height=3, bg=PANEL, fg=FG, insertbackground=FG, wrap="word", relief="flat",
            bd=0, padx=8, pady=4, font=("Segoe UI", 9), undo=True,
        )
        icsb = ttk.Scrollbar(border, orient="vertical", command=self.img_ctx_text.yview)
        self.img_ctx_text.configure(yscrollcommand=icsb.set)
        icsb.pack(side="right", fill="y")
        self.img_ctx_text.pack(side="left", fill="x", expand=True, padx=1, pady=1)
        try:
            self.img_ctx_text.insert("1.0", IMAGE_CONTEXT_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # ancien réglage « Instructions for the image AI », sinon le texte proposé (exercices de
            # code) — une seule fois : si tu vides le champ ensuite, il reste vide
            old = self.s.get("image_instructions", "")
            if old or not self.s.get("image_context_seeded"):
                self.img_ctx_text.insert("1.0", old or DEFAULT_IMAGE_CONTEXT)
                try:  # enregistré tout de suite (sinon il disparaîtrait au lancement suivant)
                    IMAGE_CONTEXT_FILE.write_text(old or DEFAULT_IMAGE_CONTEXT, encoding="utf-8")
                except OSError:
                    pass
            if not self.s.get("image_context_seeded"):
                self.s["image_context_seeded"] = True
                save_settings(self.s)
        self.img_ctx_text.edit_modified(False)
        self.img_ctx_text.edit_reset()
        self._img_ctx_after = None
        self.img_ctx_text.bind("<<Modified>>", self._on_image_ctx_modified)

        # Bas : boutons, puis infos (packés avant la zone de texte pour rester visibles)
        bottom = tk.Frame(f, bg=BG)
        bottom.pack(side="bottom", fill="x", pady=(6, 8), **pad)
        self._responsive_row(bottom, [
            self._btn(bottom, "🗑 Clear captures", self.clear_shots),
            self._btn(bottom, "⟲ Reset", self.reset_all),
            self._solo_switch(bottom),
        ])
        # lignes d'info (taille du contexte image, cumul des coûts) : plus affichées, pour laisser la
        # place aux réponses — l'état de chaque analyse (durée, tokens, coût) est dans la barre 🖥 Screen
        self.img_stats_lbl = tk.Label(f, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
        self.img_ctx_info = tk.Label(f, text="", bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w")

        # Phrase d'attente, version compacte (même phrase que l'onglet Audio, ◀ ▶ ou ← → pour changer)
        self.filler_frame2 = tk.Frame(f, bg=FILLER_BG)
        self._filler_btns2 = []
        for txt, step in (("▶", 1), ("◀", -1)):  # packés à droite en premier : toujours visibles
            b = tk.Button(
                self.filler_frame2, text=txt, command=lambda st=step: self.cycle_filler(st),
                bg=FILLER_BG, fg=ACCENT, activebackground="#5a4a16", activeforeground=FG,
                relief="flat", bd=0, padx=6, pady=0, cursor="hand2", font=("Segoe UI", 9), takefocus=0,
            )
            b.pack(side="right", fill="y")
            self._filler_btns2.append(b)
        self.filler_lbl2 = tk.Label(
            self.filler_frame2, text=self.filler_lbl.cget("text"), bg=FILLER_BG, fg=ACCENT,
            font=("Segoe UI", 11, "bold"), anchor="w", padx=10, pady=2,
        )
        self.filler_lbl2.pack(side="left", fill="x", expand=True)

        # Deux zones de réponses, séparées par une barre qu'on peut faire glisser :
        # en haut les réponses audio de Gemini, en bas les analyses d'écran
        self.spaned = tk.PanedWindow(
            f, orient="vertical", bg="#2a2e37", sashwidth=8, bd=0, relief="flat",
            sashrelief="flat", opaqueresize=True,
        )
        self.spaned.pack(fill="both", expand=True, **pad)
        apane = self.apane = tk.Frame(self.spaned, bg=BG)
        ahead = tk.Frame(apane, bg=BG)
        ahead.pack(fill="x", pady=(0, 3))
        # zones séparées (audio en haut, écran en bas) ou une seule zone partagée
        self.view_btn = self._btn(ahead, "", self.toggle_answers_view)
        self.view_btn.configure(font=("Segoe UI", 8), padx=8, pady=2, takefocus=0)
        self.view_btn.pack(side="right")
        # langue des réponses, toujours visible (le même réglage que dans l'onglet Audio)
        self._lang_switch(ahead).pack(side="right", padx=(0, 8))
        self.apane_title = tk.Label(ahead, text="", bg=BG, fg=FG, font=("Segoe UI", 9, "bold"), anchor="w")
        self.apane_title.pack(side="left")
        self.atext = self._answer_box(apane)
        spane = self.spane = tk.Frame(self.spaned, bg=BG)
        shead = tk.Frame(spane, bg=BG)
        shead.pack(fill="x", pady=(4, 3))
        tk.Label(shead, text="🖥 Screen analyses (image AI)", bg=BG, fg=FG, font=("Segoe UI", 9, "bold"),
                 anchor="sw").pack(side="left", fill="y")
        # petit aperçu de la dernière capture, sur la ligne du titre (ne prend pas la place du texte)
        self.thumb_lbl = tk.Label(shead, bg=BG, bd=0)
        self.stext = self._answer_box(spane)
        self.spaned.add(apane, minsize=90, height=int(self.s.get("screen_audio_height", 170)), stretch="always")
        self.spaned.add(spane, minsize=140, stretch="always")
        # pas de message d'accueil ici : la zone reste vide jusqu'à la première réponse
        self._welcome_ids = {"audio": None, "image": None}  # (rien à garder lors des Clear)
        self._paint_answers_view()
        # Ctrl+S / Ctrl+X / Ctrl+Z dans Responder H (ailleurs, c'est le raccourci global)
        for seq, fn in (("<Control-s>", self.capture_screen), ("<Control-S>", self.capture_screen),
                        ("<Control-x>", self.send_shots), ("<Control-X>", self.send_shots),
                        ("<Control-z>", self.second_solution), ("<Control-Z>", self.second_solution)):
            self.root.bind_all(seq, lambda e, fn=fn: self._app_shortcut(e, fn))
        # mode « touches simples » : les mêmes actions sur une touche seule, DANS la fenêtre aussi
        # (hors de la fenêtre, c'est le crochet clavier de screen_capture qui s'en charge)
        for seq, fn in (("<KeyPress-q>", self.force_send), ("<KeyPress-Q>", self.force_send),
                        ("<KeyPress-a>", self.capture_screen), ("<KeyPress-A>", self.capture_screen),
                        ("<KeyPress-backslash>", self.send_shots),
                        ("<KeyPress-z>", self.second_solution), ("<KeyPress-Z>", self.second_solution)):
            self.root.bind_all(seq, lambda e, fn=fn: self._solo_shortcut(e, fn))
        # les deux barres s'adaptent à la largeur de la fenêtre (libellés, vu-mètre)
        for bar in (self.audio_bar, self.screen_bar):
            bar.bind("<Configure>", self._fit_screen_bars)
        self.root.after(80, self._measure_screen_bars)
        self._img_models_loaded = False
        self._paint_batch()
        self._update_image_info()
        self._hide_inline_contexts()  # les contextes se modifient dans la fenêtre « Contexts »

    def _editable_texts(self) -> tuple:
        """Champs où l'on écrit : flèches et Ctrl+X y gardent leur rôle normal."""
        return tuple(w for w in (self.ctx_text, getattr(self, "actx_text", None),
                                 getattr(self, "img_ctx_text", None), self._win_text("audio"),
                                 self._win_text("image")) if w is not None)

    def _app_shortcut(self, e, fn):
        """Ctrl+S / Ctrl+X / Ctrl+Z dans Responder H. Dans un champ où l'on écrit (contextes,
        modèles), Ctrl+X garde son rôle « Couper » et Ctrl+Z son rôle « Annuler »."""
        w = e.widget
        editable = isinstance(w, (tk.Entry, ttk.Entry, ttk.Combobox)) or w in self._editable_texts()
        if editable and e.keysym.lower() in ("x", "z"):
            return None
        fn()
        return "break"

    def _solo_shortcut(self, e, fn):
        """Q / A / \\ / Z seules, à l'intérieur de la fenêtre. Ne font rien si le mode est éteint,
        si un modificateur est enfoncé, ou si l'on est en train d'écrire dans un champ."""
        if not self.s.get("solo_keys") or e.state & 0x20004:  # Ctrl ou Alt enfoncé
            return None
        w = e.widget
        if isinstance(w, (tk.Entry, ttk.Entry, ttk.Combobox, tk.Spinbox)) or w in self._editable_texts():
            return None  # contexte, modèle, réglages : la touche s'écrit normalement
        if isinstance(w, tk.Text) and str(w.cget("state")) == "normal":
            return None
        fn()
        return "break"

    def _section(self, parent, key: str, title: str, top_pad: int = 4) -> tuple[tk.Frame, tk.Frame]:
        """Section repliable : barre TOUJOURS visible (titre + contrôles essentiels + Show/Hide) et
        corps repliable (réglages). Retourne (zone des contrôles de la barre, corps)."""
        head = tk.Frame(parent, bg=BG)
        head.pack(fill="x", padx=12, pady=(top_pad, 2))
        title_btn = tk.Button(
            head, text="", command=lambda: self._toggle_section(key), bg=BG, fg=FG,
            activebackground=BG, activeforeground=ACCENT, relief="flat", bd=0, cursor="hand2",
            font=("Segoe UI", 9, "bold"), anchor="w", takefocus=0, padx=0, width=11,
        )
        title_btn.pack(side="left")
        toggle_btn = self._btn(head, "", lambda: self._toggle_section(key))
        toggle_btn.configure(font=("Segoe UI", 8), padx=6, pady=2, takefocus=0)
        toggle_btn.pack(side="right", padx=(6, 0))
        ctl = tk.Frame(head, bg=BG)  # contrôles essentiels (état, niveau, Start, Send…)
        ctl.pack(side="left", fill="x", expand=True, padx=(4, 0))
        body = tk.Frame(parent, bg=BG)
        self._sections[key] = (head, title_btn, toggle_btn, body, title)
        self._paint_section(key)
        return ctl, body

    def _small_btn(self, parent, text, cmd, **kw):
        """Bouton compact pour les barres de section."""
        b = self._btn(parent, text, cmd, **kw)
        b.configure(padx=8, pady=2, takefocus=0)
        return b

    # ------------------------------------------- rangées de boutons et barres adaptatives
    def _responsive_row(self, row: tk.Frame, widgets: list, right: int | None = None):
        """Rangée de boutons qui tient toujours entière : sur une ligne tant qu'il y a la place,
        sinon sur deux colonnes. `right` = indice à partir duquel les boutons sont collés à
        droite sur une ligne (les cases à cocher d'un coin, par exemple)."""
        row._widgets, row._right = widgets, right
        row._need = row._rows = None
        row.bind("<Configure>", lambda e, r=row: self._fit_row(r))
        self.root.after(80, lambda r=row: self._fit_row(r, measure=True))

    def _fit_row(self, row: tk.Frame, measure: bool = False):
        if measure or row._need is None:  # largeur voulue, mesurée une fois, libellés entiers
            row._need = sum(w.winfo_reqwidth() for w in row._widgets) + 8 * (len(row._widgets) - 1)
        width = row.winfo_width()
        if width <= 1:
            return
        rows = 1 if width >= row._need else 2
        if rows == row._rows:
            return
        row._rows = rows
        for w in row._widgets:
            w.pack_forget()
            w.grid_forget()
        if rows == 1:
            cut = len(row._widgets) if row._right is None else row._right
            for i, w in enumerate(row._widgets[:cut]):
                w.pack(side="left", padx=(0 if i == 0 else 8, 0))
            for w in reversed(row._widgets[cut:]):  # à l'envers : l'ordre de la liste reste lu
                w.pack(side="right", padx=(6, 0))   # de gauche à droite
            for col in (0, 1):
                row.columnconfigure(col, weight=0)
        else:
            for i, w in enumerate(row._widgets):
                w.grid(row=i // 2, column=i % 2, sticky="ew",
                       padx=(0, 0) if i % 2 == 0 else (6, 0), pady=(0 if i < 2 else 6, 0))
            for col in (0, 1):
                row.columnconfigure(col, weight=1, uniform="btn")

    # trois états des barres : tout en entier, libellés courts, puis sans le vu-mètre
    BAR_LEVELS = ("wide", "compact", "tiny")

    def _apply_bar_level(self, level: str):
        self._bars_level = level
        compact = level != "wide"
        self.status_lbl2.configure(width={"wide": 16, "compact": 11, "tiny": 8}[level])
        for key in ("screen_audio_open", "screen_image_open"):  # titre et Show/Hide plus courts
            if key in self._sections:
                self._sections[key][1].configure(width=8 if level == "tiny" else 11)
                self._paint_section(key)
        self.send_btn2.configure(text="⚡ Send" if compact else f"⚡ Send  {SEND_KEY}")
        self.shot_btn.configure(text="📸 Capture" if compact else "📸 Capture  Ctrl+S")
        self.send_shots_btn.configure(text="📤 Send" if compact else "📤 Send  Ctrl+X")
        if level == "tiny":  # le point coloré suffit à montrer l'état, ▶ Start passe avant
            self.meter2.pack_forget()
        else:
            self.meter2.configure(width=56 if compact else 110)
            if not self.meter2.winfo_manager():
                self.meter2.pack(side="left", pady=4, after=self.status_lbl2)

    # titre + contrôles + Show/Hide de chaque section : (barre des contrôles, clé de section)
    def _bars(self):
        return ((self.audio_bar, "screen_audio_open"), (self.screen_bar, "screen_image_open"))

    def _fit_screen_bars(self, _event=None):
        """Barres 🎧 Audio et 🖥 Screen : quand la fenêtre est étroite, on raccourcit les libellés
        puis on retire le vu-mètre, pour que ▶ Start, ⚡ Send et 📸 Capture restent entiers.

        La largeur comparée est celle de la LIGNE ENTIÈRE (titre compris), qui ne change pas avec
        le niveau : mesurer la seule zone des contrôles ferait osciller les niveaux sans fin,
        puisque passer au niveau suivant lui rend de la place.
        """
        needs = getattr(self, "_bars_need", None)
        if not needs:
            return
        width = min(self._sections[key][0].winfo_width() for _, key in self._bars())
        if width <= 1:
            return
        level = next((lv for lv in self.BAR_LEVELS if width >= needs[lv]), "tiny")
        if level != getattr(self, "_bars_level", None):
            self._apply_bar_level(level)

    def _measure_screen_bars(self):
        """Largeur voulue par les lignes dans chaque état, mesurée une fois pour toutes."""
        self._bars_need = None  # ne pas réappliquer un ancien niveau pendant les mesures Tk
        needs, elastic = {}, (self.info_lbl2, self.img_status_lbl)  # l'état a le droit de rétrécir
        for level in self.BAR_LEVELS:
            self._apply_bar_level(level)
            self.root.update_idletasks()
            needs[level] = max(
                self._sections[key][1].winfo_reqwidth() + self._sections[key][2].winfo_reqwidth()
                + sum(w.winfo_reqwidth() for w in bar.pack_slaves() if w not in elastic) + 8
                for bar, key in self._bars())
        self._bars_need, self._bars_level = needs, None
        self._fit_screen_bars()

    def _toggle_section(self, key: str):
        self.s[key] = not self.s.get(key, True)
        save_settings(self.s)
        self._paint_section(key)
        self.root.focus_set()  # les flèches restent pour la phrase d'attente

    def _paint_section(self, key: str):
        head, title_btn, toggle_btn, body, title = self._sections[key]
        # fenêtre au plus étroit : titre sans son emoji et flèche seule, la place va aux boutons
        tiny = getattr(self, "_bars_level", None) == "tiny"
        name = title.split(" ", 1)[-1] if tiny else title
        if self.s.get(key, True):
            if not body.winfo_manager():
                body.pack(fill="x", after=head)
            title_btn.configure(text=f"▾ {name}")
            toggle_btn.configure(text="▲" if tiny else "▲ Hide")
        else:
            if body.winfo_manager():
                body.pack_forget()
            title_btn.configure(text=f"▸ {name}")
            toggle_btn.configure(text="▼" if tiny else "▼ Show")

    def _answer_box(self, parent) -> tk.Text:
        """Zone de réponses en lecture seule (mêmes styles que l'onglet Audio)."""
        box = tk.Frame(parent, bg=BORDER)
        box.pack(fill="both", expand=True)
        t = tk.Text(
            box, bg=PANEL, fg=FG, insertbackground=FG, wrap="word", relief="flat", bd=0,
            padx=12, pady=10, font=("Segoe UI", 11), spacing1=2, spacing3=2, height=4,
        )
        sb = ttk.Scrollbar(box, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        t.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        t.tag_configure("time", foreground=MUTED, font=("Segoe UI", 8))
        t.tag_configure("q", foreground=ACCENT, font=("Segoe UI", 11, "bold"), spacing1=6)
        t.tag_configure("a", foreground=FG, lmargin1=4, lmargin2=4)
        t.tag_configure("t", foreground=MUTED, font=("Segoe UI", 9, "italic"))
        t.tag_configure("lat", foreground=MUTED, font=("Segoe UI", 8))
        t.tag_configure("err", foreground=RED, font=("Segoe UI", 9))
        t.tag_configure("info", foreground=MUTED, font=("Segoe UI", 9))
        t.bind("<Key>", self._on_answers_key)  # lecture seule ; ← → ↓ comme dans l'onglet Audio
        code_view.configure_tags(t)  # blocs de code : thème VS Code Dark+
        return t

    # ------------------------------------------- réponses de l'onglet Screen (par blocs)
    def _new_entry(self, src: str) -> dict:
        """Nouveau bloc ("audio" ou "image"), ajouté à la fin de l'historique."""
        self._entry_id += 1
        e = {"id": self._entry_id, "src": src, "segs": []}
        self.answer_log.append(e)
        if len(self.answer_log) > 400:  # l'historique garde les 400 derniers blocs
            del self.answer_log[:-400]
        return e

    def _entry_write(self, e: dict, txt: str, tag: str):
        e["segs"].append((txt, tag))
        w = self._answer_widget(e["src"])
        if w is not None:
            self._insert_in_entry(w, e, txt, tag)

    def _answer_widget(self, src: str):
        """Zone où s'affiche un bloc : une seule zone partagée, ou audio en haut / écran en bas."""
        if not hasattr(self, "stext"):
            return None
        if self.s.get("screen_view") == "shared":
            return self.atext
        return self.atext if src == "audio" else self.stext

    @staticmethod
    def _insert_in_entry(w: tk.Text, e: dict, txt: str, tag: str):
        """Ajoute du texte À LA FIN DE SON BLOC (pas forcément à la fin de la zone) : une réponse
        audio et une analyse d'écran qui arrivent en même temps ne se mélangent jamais."""
        name = f"entry{e['id']}"
        at_bottom = w.yview()[1] > 0.97
        idx = name if name in w.mark_names() else "end-1c"  # nouveau bloc : à la fin de la zone
        if name not in w.mark_names():  # marque le DÉBUT du bloc, pour pouvoir y revenir
            w.mark_set(f"entrystart{e['id']}", idx)
            w.mark_gravity(f"entrystart{e['id']}", "left")
        w.mark_set("ins_tmp", idx)
        w.mark_gravity("ins_tmp", "right")   # avance avec le texte inséré
        w.insert(idx, txt, tag)
        w.mark_set(name, "ins_tmp")          # fin du bloc = juste après ce texte
        w.mark_gravity(name, "left")         # un bloc suivant inséré ici reste après lui
        if at_bottom:
            w.see("end")

    def _scroll_to_entry(self, e: dict):
        """Amène le DÉBUT d'un bloc en haut de sa zone : on lit la réponse depuis sa première
        ligne, sans avoir à remonter à la main."""
        w = self._answer_widget(e["src"])
        mark = f"entrystart{e['id']}"
        if w is None or mark not in w.mark_names():
            return
        w.see(mark)
        try:
            w.yview(mark)       # la première ligne du bloc se place en haut de la vue
        except tk.TclError:
            pass
        self.nb.select(self.screen_tab)  # et on est bien sur l'onglet qui l'affiche

    def _render_answers(self):
        """Réaffiche tout l'historique dans la ou les zones (après un changement de vue ou un Clear)."""
        for w in (self.atext, self.stext):
            w.delete("1.0", "end")
            old = [m for m in w.mark_names() if m.startswith("entry")]
            if old:
                w.mark_unset(*old)
        for e in self.answer_log:
            w = self._answer_widget(e["src"])
            for txt, tag in e["segs"]:
                self._insert_in_entry(w, e, txt, tag)
        for w in (self.atext, self.stext):
            w.see("end")

    def toggle_answers_view(self):
        self.s["screen_view"] = "split" if self.s.get("screen_view") == "shared" else "shared"
        save_settings(self.s)
        self._paint_answers_view()
        self._render_answers()
        self.root.focus_set()

    def _paint_answers_view(self):
        shared = self.s.get("screen_view") == "shared"
        self.spaned.paneconfigure(self.spane, hide=shared)
        self.apane_title.configure(text="💬 Answers: audio + screen (shared zone)" if shared
                                   else "🎧 Gemini answers (audio)")
        self.view_btn.configure(text="⇅ Split zones" if shared else "▭ Shared zone")

    def _swrite(self, txt: str, tag: str, entry: dict | None = None):
        """Texte de l'onglet Screen côté image. Sans `entry` : petit bloc à part (info, erreur…)."""
        self._entry_write(entry or self._new_entry("image"), txt, tag)

    # ---------------------------------------------------------------- Context image
    def image_context(self) -> str:
        return self.img_ctx_text.get("1.0", "end").strip()

    def _on_image_ctx_modified(self, _e=None):
        if not self.img_ctx_text.edit_modified():
            return
        self.img_ctx_text.edit_modified(False)
        self._copy_text(self.img_ctx_text, self._win_text("image"))  # fenêtre « Contexts »
        if self._img_ctx_after:
            self.root.after_cancel(self._img_ctx_after)
        self._img_ctx_after = self.root.after(800, self._save_image_context)  # enregistrement auto
        self._update_image_info(ctx_status="✎ editing…")

    # ------------------------------------------------- fenêtre séparée des contextes
    def _win_text(self, which: str):
        """Éditeur "audio" / "image" de la fenêtre « Contexts », ou None si elle est fermée."""
        win = getattr(self, "ctx_win", None)
        return win.texts.get(which) if win is not None else None

    def open_context_window(self):
        """📋 Context / 🗗 Edit : les contextes se modifient UNIQUEMENT dans la fenêtre « Contexts »
        (déplaçable, sur un autre écran…) ; la fenêtre principale garde toute la place pour les réponses."""
        if getattr(self, "ctx_win", None) is not None:
            self.ctx_win.deiconify()
            self.ctx_win.lift()
            self.ctx_win.focus_force()
            return
        self.ctx_win = ContextWindow(self)

    def _context_window_closed(self):
        self.ctx_win = None

    def _hide_inline_contexts(self):
        """Fenêtre principale : aucune zone de texte de contexte (seulement une ligne avec ses
        boutons). Les champs restent en mémoire : ils portent le texte, l'enregistrent et l'envoient."""
        for box in (self.actx_box, self.ictx_box):
            if box.winfo_manager():
                box.pack_forget()
        self.paned.paneconfigure(self.ctx_frame, hide=True)  # onglet Audio : panneau Context

    def _save_image_context(self):
        if self._img_ctx_after:
            self.root.after_cancel(self._img_ctx_after)
        self._img_ctx_after = None
        text = self.image_context()
        status = "✔ saved"
        try:
            if text:
                IMAGE_CONTEXT_FILE.write_text(text, encoding="utf-8")
            elif IMAGE_CONTEXT_FILE.exists():
                IMAGE_CONTEXT_FILE.unlink()
        except OSError as exc:
            status = f"⚠ could not save: {exc}"
        self._update_image_info(ctx_status=status)

    def load_image_context_file(self):
        paths = filedialog.askopenfilenames(
            parent=self.root, title="Add to image context",
            filetypes=[("Documents", " ".join(f"*{e}" for e in documents.SUPPORTED)), ("All files", "*.*")],
        )
        for path in paths:
            try:
                content = documents.read_document(path)
            except Exception as exc:
                messagebox.showerror("Responder H", f"{Path(path).name} :\n{exc}", parent=self.root)
                continue
            sep = "\n\n" if self.image_context() else ""
            self.img_ctx_text.insert("end", f"{sep}--- {Path(path).name} ---\n{content}\n")
        if paths:
            self.img_ctx_text.see("end")
            self._save_image_context()

    def _on_tab_changed(self, _e=None):
        idx = self.nb.index(self.nb.select())
        if idx != self.s.get("tab"):
            self.s["tab"] = idx
            save_settings(self.s)
        self.root.focus_set()  # sinon ← → changeraient d'onglet au lieu de la phrase d'attente
        if idx == 1:
            self._update_image_info()
            self._load_image_models()

    def image_model(self) -> str:
        return self.img_model_var.get().strip() or image_ai.DEFAULT_IMAGE_MODEL

    def on_image_model_change(self):
        m = self.image_model()
        if m != self.s["image_model"]:
            self.s["image_model"] = m
            save_settings(self.s)
        self._update_image_info()

    def _load_image_models(self):
        """Complète la liste avec les modèles du compte (une fois, en arrière-plan)."""
        if self._img_models_loaded:
            return
        self._img_models_loaded = True
        gk, ok = load_api_key(), load_openai_key()
        threading.Thread(target=lambda: self.ui_q.put(("img_models", self.analyzer.list_models(gk, ok))),
                         daemon=True).start()

    def _update_image_info(self, ctx_status: str = ""):
        m = self.image_model()
        if image_ai.is_openai(m):
            key = "key ✔" if load_openai_key() else "no key yet: asked at the first capture"
            prov = f"ChatGPT (OpenAI) · {key}"
        else:
            prov = "Gemini · same API key as the Audio tab"
        vm = ""
        if sys.platform == "win32":
            try:
                from screen_capture import find_vmware, window_title
                hwnd = find_vmware()
                vm = f"  ·  VMware: {window_title(hwnd)[:40] or 'found'}" if hwnd else "  ·  VMware: not found (full screen)"
            except Exception:
                vm = ""
        busy = f"  ·  ⏳ {self.shot_pending} analyzing" if self.shot_pending else ""
        self.img_provider_lbl.configure(text=prov + vm + busy)

        # ligne d'info : Context image (pour l'IA image) + captures toujours lues par Gemini audio
        prefix = f"{ctx_status} · " if ctx_status else ""
        img_tk = pricing.estimate_tokens(self.image_context()) if hasattr(self, "img_ctx_text") else 0
        ctx = f"Image context ≈ {pricing.fmt_int(img_tk)} tk" if img_tk else "No image context"
        n = len(self.shots[-int(self.s["image_keep"]):])
        if not n:
            audio = "no capture yet: Gemini audio answers as before"
        else:
            tk_n = pricing.estimate_tokens(self.screen_context())
            audio = (f"Gemini audio always reads the last {n} analys{'es' if n > 1 else 'is'} "
                     f"(≈ {pricing.fmt_int(tk_n)} tk per question)")
        self.img_ctx_info.configure(text=f"{prefix}{ctx} · {audio}")
        st = self.img_stats
        if st["n"]:
            if not st["unknown"]:
                usd = pricing.fmt_usd(st["usd"])
            elif st["usd"]:
                usd = f"{pricing.fmt_usd(st['usd'])} + some models with unpublished price"
            else:
                usd = "price not published for this model"
            self.img_stats_lbl.configure(
                text=f"Image AI: {st['n']} {'analyses' if st['n'] > 1 else 'analysis'} · "
                     f"{pricing.fmt_int(st['tok'])} tokens · {usd}")

    def capture_screen(self):
        """Ctrl+S : ajoute une capture à la pile (rien n'est envoyé avant Ctrl+X)."""
        if sys.platform != "win32":
            self._swrite("⚠ Screen capture only works on Windows.\n\n", "err")
            return
        if len(self.batch) >= MAX_BATCH:
            self.info_lbl.configure(text=f"📸 {MAX_BATCH} screenshots max: press Send (Ctrl+X)")
            return
        try:
            from screen_capture import capture, to_png
            img, label = capture()
            png = to_png(img)
        except Exception as exc:
            self._swrite(f"⚠ Capture failed: {type(exc).__name__}: {exc}\n\n", "err")
            self._img_status(f"⚠ Capture failed: {type(exc).__name__}", RED)
            return
        self.batch.append({"png": png, "label": label, "size": img.size, "img": img})
        self._paint_batch()
        self.info_lbl.configure(text=f"📸 {len(self.batch)} screenshot{'s' if len(self.batch) > 1 else ''} "
                                     "ready · Ctrl+X to send")

    def second_solution(self):
        """Ctrl+Z : la DEUXIÈME solution. Elle est préparée en silence dès que la première est
        affichée, donc le plus souvent elle apparaît tout de suite, sans nouvel appel."""
        ready = getattr(self, "_second_ready", None)
        if ready and ready.get("text"):
            self._second_ready = None
            self._show_second(ready)
            return
        if not getattr(self, "_last_pngs", None):
            # visible même quand tu es dans la VM : la barre 🖥 Screen reste à l'écran
            self._img_status("⚠ Ctrl+Z needs an answer first: send a screenshot with Ctrl+X", ORANGE)
            self._swrite("⚠ Nothing to rework yet: send a screenshot first (Ctrl+X).\n\n", "err")
            return
        if getattr(self, "_second_busy", False):  # elle arrive : on l'affichera dès qu'elle est là
            self._second_wanted = True
            self._img_status("⏳ Second solution on its way…", BLUE)
            return
        self.send_shots(alternative=True)  # pas de version prête : on la demande maintenant

    def _prefetch_second(self, first_answer: str):
        """Prépare la deuxième solution en arrière-plan, juste après l'affichage de la première.
        Elle n'est ni affichée ni mise dans le contexte tant que Ctrl+Z n'est pas pressé."""
        if not getattr(self, "_last_pngs", None) or getattr(self, "_second_busy", False):
            return
        gk, ok = load_api_key(), load_openai_key()
        model = self.image_model()
        if (image_ai.is_openai(model) and not ok) or (not image_ai.is_openai(model) and not gk):
            return
        self._second_busy = True
        self._second_ready = None
        self.shot_q.put({
            "prefetch": True, "pngs": self._last_pngs, "model": model,
            "gemini_key": gk, "openai_key": ok, "context": self.image_context(),
            "previous": [first_answer], "language": self.s["answer_language"],
            "gen": self._img_gen,
        })
        if not self.shot_worker or not self.shot_worker.is_alive():
            self.shot_worker = threading.Thread(target=self._shot_work, daemon=True, name="ImageAI")
            self.shot_worker.start()

    def _show_second(self, data: dict):
        """Affiche la deuxième solution (préparée ou reçue) et l'ajoute AU CONTEXTE à ce
        moment-là seulement : tant qu'elle n'est pas affichée, Gemini audio ne la voit pas."""
        txt = data.get("text", "")
        e = self._new_entry("image")
        self._swrite(f"{time.strftime('%H:%M:%S')}  ", "time", e)
        self._swrite(f"📸 {getattr(self, '_last_label', 'screen')} · second solution\n", "q", e)
        e["segs"] = [s for s in e["segs"] if s[1] != "a"] + code_view.format_answer(txt.rstrip() + "\n")
        secs, toks = data.get("secs", 0.0), data.get("tok_in", 0) + data.get("tok_out", 0)
        self._swrite(f"⏱ ready in {secs:.1f} s · {pricing.fmt_int(toks)} tokens · "
                     f"{data.get('model', '')}\n\n", "lat", e)
        self._render_answers()
        self._scroll_to_entry(e)  # Ctrl+Z : la vue saute directement sur la deuxième solution
        self.shots.append({"time": time.strftime("%H:%M:%S"), "model": data.get("model", ""), "text": txt})
        self.shots = self.shots[-50:]
        self._img_status("✔ Second solution shown · Gemini now sees it too", GREEN)
        self._apply_ai_context()  # elle entre dans le contexte maintenant, pas avant

    def send_shots(self, alternative: bool = False):
        """Ctrl+X : envoie toute la pile à l'IA image, en UNE requête (sans capture : capture
        d'abord). `alternative` (Ctrl+Z) : on renvoie la DERNIÈRE capture pour une autre approche."""
        if alternative:
            batch_pngs, label_src = self._last_pngs, self._last_label
        elif not self.batch:
            self.capture_screen()  # Ctrl+X sans capture : on prend l'écran actuel et on l'envoie
            if not self.batch:
                return
        model = self.image_model()
        gk, ok = load_api_key(), load_openai_key()
        if image_ai.is_openai(model) and not ok:
            ok = ask_openai_key(self.root)
            if not ok:
                self._swrite("⚠ No OpenAI key: choose a Gemini model (the key is asked again at the "
                             "next send, and lives in the .env file).\n\n", "err")
                return
            save_env_key("OPENAI_API_KEY", ok)
            self._img_models_loaded = False  # la liste peut maintenant inclure les modèles GPT
        if not image_ai.is_openai(model) and not gk:
            gk = ask_api_key(self.root)
            if not gk:
                return
            save_api_key(gk)
        if alternative:
            pngs, label, size = batch_pngs, f"{label_src} · another solution", self._last_size
        else:
            batch, self.batch = self.batch, []
            self._show_thumb(batch[-1]["img"])
            self._paint_batch()
            n = len(batch)
            pngs = [b["png"] for b in batch]
            size = batch[0]["size"]
            label = batch[0]["label"] if n == 1 else f"{n} screenshots · {batch[0]['label']}"
            # gardé pour Ctrl+Z : redemander une autre approche sans reprendre de capture
            self._last_pngs, self._last_label, self._last_size = pngs, label, size
        self._save_image_context()
        n = len(pngs)
        job = {
            "pngs": pngs, "label": label, "size": size, "model": model, "alternative": alternative,
            "time": time.strftime("%H:%M:%S"), "gemini_key": gk, "openai_key": ok,
            "context": self.image_context(),  # l'IA image lit SON contexte (pas le 📋 Context audio)
            "previous": [s["text"] for s in self.shots[-2:]],  # la question peut continuer d'un envoi à l'autre
            "language": self.s["answer_language"],  # FR / EN, comme les réponses audio
            "gen": self._img_gen,                   # ⟲ Reset : cette analyse sera ignorée
        }
        self.shot_pending += 1
        self.shot_q.put(job)
        if not self.shot_worker or not self.shot_worker.is_alive():
            self.shot_worker = threading.Thread(target=self._shot_work, daemon=True, name="ImageAI")
            self.shot_worker.start()
        if self.shot_pending > 1:
            self._swrite(f"{job['time']}  📤 {label}: queued ({self.shot_pending - 1} before it)\n", "info")
            self._img_status(f"⏳ Analyzing… (+{self.shot_pending - 1} queued)", BLUE)
        else:
            self._img_status(f"⏳ Sending {n} screenshot{'s' if n > 1 else ''} to {model}…", BLUE)
        self.info_lbl.configure(text=f"📤 {n} screenshot{'s' if n > 1 else ''} sent, analyzing…")
        self._update_image_info()

    def clear_batch(self):
        self.batch = []
        self._paint_batch()

    def _img_status(self, text: str | None = None, color: str | None = None):
        """Barre 🖥 Screen : où en est l'analyse (retour visible même section repliée).
        Sans argument : réaffiche le dernier état + les captures en attente."""
        if text is not None:
            self._img_state = (text, color or MUTED)
        text, color = getattr(self, "_img_state", ("Ready · Ctrl+S capture · Ctrl+X send", MUTED))
        n = len(self.batch)
        if n:
            waiting = f"📸 {n} waiting · Ctrl+X to send"
            text, color = (waiting, ACCENT) if color in (MUTED, GREEN) and not self.shot_pending else (
                f"{text}   ·   {waiting}", color)
        self.img_status_lbl.configure(text=text, fg=color)

    def _paint_batch(self):
        """Ligne de la pile (nombre de captures en attente + miniatures) : cachée quand la pile est vide."""
        for w in self.batch_thumbs.winfo_children():
            w.destroy()
        self._batch_imgs = []
        n = len(self.batch)
        self._img_status()  # « 📸 N waiting » dans la barre 🖥 Screen
        if not n:
            if self.batch_row.winfo_manager():
                self.batch_row.pack_forget()
            return
        if not self.batch_row.winfo_manager():
            # en bas, juste au-dessus des infos et des boutons (packés en bas avant la zone des réponses)
            self.batch_row.pack(side="bottom", fill="x", padx=12, pady=(8, 0), before=self.spaned)
        self.batch_lbl.configure(text=f"📸 {n} screenshot{'s' if n > 1 else ''} waiting")
        # aperçus BAS (120 px) pour laisser la place aux réponses, côte à côte sur une ligne tant que
        # la largeur le permet (≈ 200 px chacun) ; clic = taille réelle pour lire les détails
        max_h = 120
        avail = max(300, self.root.winfo_width() - 30)
        per_row = min(n, max(1, avail // 210))
        size = (avail // per_row - 8, max_h)
        try:
            from PIL import Image, ImageTk
            for i, b in enumerate(self.batch):
                t = b["img"].copy()
                t.thumbnail(size, Image.LANCZOS)
                ph = ImageTk.PhotoImage(t)
                self._batch_imgs.append(ph)  # gardée en mémoire (sinon Tk l'efface)
                cell = tk.Frame(self.batch_thumbs, bg=BG)
                cell.grid(row=i // per_row, column=i % per_row, padx=3, pady=3, sticky="n")
                lbl = tk.Label(cell, image=ph, bg=BORDER, bd=1, cursor="hand2")
                lbl.pack()  # (ordre d'envoi : de gauche à droite)
                lbl.bind("<Button-1>", lambda e, img=b["img"], i=i: self._zoom_shot(img, f"Screenshot {i + 1}"))
        except Exception:
            pass

    def _zoom_shot(self, img, title: str):
        """Clic sur une miniature : la capture en grand (fermer : clic, Échap ou ✕)."""
        from PIL import ImageTk

        top = tk.Toplevel(self.root)
        top.title(f"Responder H — {title}")
        top.configure(bg=BG)
        top.attributes("-topmost", True)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        view = img.copy()
        view.thumbnail((int(sw * 0.85), int(sh * 0.85)))
        top._ph = ImageTk.PhotoImage(view)  # gardée avec la fenêtre
        lbl = tk.Label(top, image=top._ph, bg=BG, bd=0, cursor="hand2")
        lbl.pack()
        top.geometry(f"+{max(0, (sw - view.width) // 2)}+{max(0, (sh - view.height) // 2 - 20)}")
        for w in (top, lbl):
            w.bind("<Button-1>", lambda e: top.destroy())
        top.bind("<Escape>", lambda e: top.destroy())
        top.focus_force()

    def _show_thumb(self, img):
        try:
            from PIL import ImageTk
            t = img.copy()
            t.thumbnail((180, 56))
            self._thumb = ImageTk.PhotoImage(t)
            self.thumb_lbl.configure(image=self._thumb)
            if not self.thumb_lbl.winfo_manager():
                self.thumb_lbl.pack(side="right")
        except Exception:
            pass

    def _shot_work(self):
        while True:
            job = self.shot_q.get()
            if job is None:
                return
            gen = job.get("gen", 0)
            if gen != self._img_gen:  # envoi oublié par un ⟲ Reset pendant qu'il attendait
                continue
            if job.get("prefetch"):
                # Deuxième solution préparée en silence pendant que tu lis la première : rien ne
                # s'affiche et rien n'entre dans le contexte tant que tu n'as pas fait Ctrl+Z.
                morceaux: list[str] = []

                def quiet(kind, **data):
                    if kind == "img_delta":
                        morceaux.append(data["text"])
                    elif kind == "img_done" and gen == self._img_gen:
                        self.ui_q.put(("img_second", dict(data, text=data.get("text") or "".join(morceaux))))
                    elif kind == "img_error" and gen == self._img_gen:
                        self.ui_q.put(("img_second", {"error": data.get("msg", "")}))

                self.analyzer.analyze(
                    job["pngs"], job["model"], quiet, gemini_key=job["gemini_key"],
                    openai_key=job["openai_key"], context=job["context"], previous=job["previous"],
                    language=job.get("language", "en"), alternative=True)
                continue
            self.ui_q.put(("img_start", dict(
                {k: job[k] for k in ("label", "size", "model", "time")},
                alternative=job.get("alternative", False))))
            self.analyzer.analyze(
                job["pngs"], job["model"],
                # après un Reset, la réponse qui finit par arriver est ignorée
                lambda _k, **d: self.ui_q.put((_k, d)) if gen == self._img_gen else None,
                gemini_key=job["gemini_key"], openai_key=job["openai_key"], context=job["context"],
                previous=job["previous"], language=job.get("language", "en"),
                alternative=job.get("alternative", False),
            )

    def screen_context(self) -> str:
        """Les dernières analyses d'écran : TOUJOURS lues par Gemini audio (vide sans capture)."""
        if not self.shots:
            return ""
        keep = self.shots[-int(self.s["image_keep"]):]
        body = "\n\n".join(f"--- screenshot at {s['time']} ---\n{s['text']}" for s in keep)
        return ("SCREENSHOTS of the user's VMware screen, read by an image AI (oldest to newest). "
                "When a question is about what is on the screen (exam question, exercise, code, error…), "
                "use them; the latest screenshot is the most relevant:\n" + body)

    def ai_context(self) -> str:
        """Contexte envoyé à Gemini : le panneau Context, les captures d'écran analysées et
        ce que l'utilisateur a dit à son micro."""
        return "\n\n".join(p for p in (self.context(), self.screen_context(),
                                       self.mic_context()) if p)

    def _apply_ai_context(self):
        if self._ctx_sync_after:
            self.root.after_cancel(self._ctx_sync_after)
            self._ctx_sync_after = None
        if self.live and self.busy:  # Live : pas de nouvelle session pendant une réponse
            self._ctx_sync_after = self.root.after(700, self._apply_ai_context)
            return
        if self.responder:
            self.responder.context = self.ai_context()
        self._sync_live()
        self._update_image_info()

    def clear_shots(self):
        if self.shots and not messagebox.askyesno(
            "Responder H", "Clear all the captures?\n\nGemini will no longer see them.",
            icon="warning", default="no", parent=self.root,
        ):
            return
        self.shots = []
        self.shot_answer = ""
        # on garde le bloc d'aide et une analyse encore en cours ; le reste côté image disparaît
        keep = {self._welcome_ids["image"], id(self._image_entry)}
        self.answer_log = [e for e in self.answer_log
                           if e["src"] != "image" or e["id"] in keep or id(e) in keep]
        self._render_answers()
        if self.thumb_lbl.winfo_manager():
            self.thumb_lbl.pack_forget()
        self._apply_ai_context()

    def _handle_image(self, kind: str, d) -> bool:
        """Événements de l'onglet Screen. True si l'événement a été traité."""
        if kind == "shot_key":  # Ctrl+S capture · Ctrl+X envoie la pile · Ctrl+Z autre solution
            {"send": self.send_shots, "second": self.second_solution, "audio": self.force_send,
             "solo_toggle": self.toggle_solo_keys}.get(d, self.capture_screen)()
        elif kind == "img_start":  # un bloc par analyse : ses morceaux restent ensemble
            self.shot_answer = ""
            self._entry_is_alt = d.get("alternative", False)  # une 2e solution n'en prépare pas une 3e
            e = self._image_entry = self._new_entry("image")
            self._img_streaming = False
            more = f" (+{self.shot_pending - 1} queued)" if self.shot_pending > 1 else ""
            self._img_status(f"⏳ Analyzing with {d['model']}…{more}", BLUE)
            w, h = d["size"]
            self._swrite(f"{d['time']}  ", "time", e)
            self._swrite(f"📸 {d['label']}\n", "q", e)
            self._swrite(f"{w}×{h} · {d['model']}\n", "lat", e)
        elif kind == "img_delta":
            if not getattr(self, "_img_streaming", False):  # premier morceau : la réponse arrive
                self._img_streaming = True
                self._img_status("⏳ Receiving the answer…", BLUE)
            self.shot_answer += d["text"]
            self._swrite(d["text"], "a", self._image_entry)
        elif kind == "img_done":
            self.shot_pending = max(0, self.shot_pending - 1)
            self.shots.append({"time": time.strftime("%H:%M:%S"), "model": d["model"], "text": d["text"]})
            self.shots = self.shots[-50:]
            st = self.img_stats
            st["n"] += 1
            st["tok"] += d["tok_in"] + d["tok_out"]
            if d["usd"] is None:
                st["unknown"] = True
                cost = "price not published"
            else:
                st["usd"] += d["usd"]
                cost = pricing.fmt_usd(d["usd"])
            e = self._image_entry
            if e is not None:
                # réponse complète : le texte brut reçu au fil de l'eau est remplacé par la version mise
                # en forme (titres + blocs de code au thème VS Code), puis réaffiché à sa place
                head = [s for s in e["segs"] if s[1] != "a"]
                e["segs"] = head + code_view.format_answer(d["text"].rstrip() + "\n")
            self._swrite(
                f"⏱ {d['secs']:.1f} s · {pricing.fmt_int(d['tok_in'] + d['tok_out'])} tokens · {cost} · "
                f"{d['model']}\n\n", "lat", e)
            self._image_entry = None
            self._render_answers()
            self._img_status(
                f"✔ Analyzed in {d['secs']:.1f} s · {pricing.fmt_int(d['tok_in'] + d['tok_out'])} tokens · "
                f"{cost} · {d['model']}" + (f"   ·   ⏳ {self.shot_pending} more" if self.shot_pending else ""),
                GREEN)
            self.info_lbl.configure(text=f"📸 Screen analyzed in {d['secs']:.1f} s")
            self._apply_ai_context()  # Gemini voit maintenant cette capture
            if not getattr(self, "_entry_is_alt", False):
                # pendant que tu lis, la deuxième solution se prépare : Ctrl+Z l'affichera sans attendre
                self._prefetch_second(d["text"])
        elif kind == "img_second":  # deuxième solution préparée en silence
            self._second_busy = False
            if d.get("error"):
                self._second_ready = None
                self._img_status(f"⚠ second solution: {d['error'][:80]}", ORANGE)
            elif getattr(self, "_second_wanted", False):  # tu l'as demandée pendant sa préparation
                self._second_wanted = False
                self._show_second(d)
            else:
                self._second_ready = d
                self._img_status("✔ Second solution ready · Ctrl+Z to show it", GREEN)
        elif kind == "img_error":
            self.shot_pending = max(0, self.shot_pending - 1)
            self._swrite(f"\n⚠ Image AI ({d.get('model', '')}): {d['msg']}\n\n", "err", self._image_entry)
            self._image_entry = None
            self._img_status(f"⚠ {d.get('model', '')}: {d['msg'][:110]}", RED)
            self._update_image_info()
        elif kind == "img_models":
            values = list(dict.fromkeys(
                image_ai.GEMINI_IMAGE_MODELS + image_ai.OPENAI_IMAGE_MODELS + d))
            self.img_model_cb["values"] = values
        else:
            return False
        return True

    # ------------------------------------------------------------ consommation
    def _listen_seconds(self) -> float:
        extra = time.perf_counter() - self.listen_since if self.listen_since else 0.0
        return self.listen_total + extra

    def _add_usage(self, items):
        for model, u in items:
            usd, exact = pricing.cost_usd(model, u["text_in"], u["audio_in"], u["out"], u["cached"],
                                          u.get("audio_out", 0))
            self.stats["calls"] += 1
            self.stats["tok_in"] += u["text_in"] + u["audio_in"]
            self.stats["tok_out"] += u["out"] + u.get("audio_out", 0)
            self.stats["usd"] += usd
            self.stats["exact"] &= exact
        self._update_stats()

    def _update_stats(self):
        st = self.stats
        approx = "" if st["exact"] else "≈ "
        txt = (
            f"Session: {st['calls']} request{'s' if st['calls'] != 1 else ''} ·{pricing.fmt_int(st['tok_in'] + st['tok_out'])} tokens · "
            f"{approx}{pricing.fmt_usd(st['usd'])}"
        )
        secs = self._listen_seconds()
        if secs >= 60 and st["usd"] > 0:
            txt += f"  →  ≈ {pricing.fmt_usd(st['usd'] / secs * 1800)} per 30 min at this rate"
        self.stats_lbl.configure(text=txt)

    # -------------------------------------------------------- phrase d'attente
    def show_filler(self, new_phrase: bool = False):
        """La phrase d'attente reste TOUJOURS affichée : elle est prête avant même la question.
        On en change seulement quand une nouvelle question arrive (celle-ci vient de servir)."""
        if not self.s["fillers_enabled"]:
            self.hide_filler()
            return
        current = self.filler_lbl.cget("text").removeprefix("🗣  ")
        if new_phrase or current not in self.s["fillers"]:
            pool = [f for f in self.s["fillers"] if f not in self._recent_fillers and f != current]
            self._set_filler(random.choice(pool or self.s["fillers"]), flash=bool(current))
        # winfo_manager() est à jour tout de suite (winfo_ismapped seulement après l'affichage)
        if not self.filler_frame.winfo_manager():
            self.filler_frame.pack(fill="x", padx=12, pady=(0, 8), before=self.paned)
        if not self.filler_frame2.winfo_manager():  # onglet Screen : juste au-dessus des réponses
            self.filler_frame2.pack(fill="x", padx=12, pady=(4, 2), before=self.spaned)

    def _set_filler(self, phrase: str, flash: bool = True):
        self._filler_idx = self.s["fillers"].index(phrase)
        self._recent_fillers = (self._recent_fillers + [phrase])[-3:]  # pas de répétition rapprochée
        self.filler_lbl.configure(text=f"🗣  {phrase}")
        if hasattr(self, "filler_lbl2"):
            self.filler_lbl2.configure(text=f"🗣  {phrase}")  # même phrase dans l'onglet Screen
        if flash:  # petit flash pour voir que la phrase a changé
            self._flash_filler()

    def cycle_filler(self, step: int):
        """◀ / ▶ (boutons ou flèches du clavier) : phrase précédente / suivante de la liste."""
        if not self.s["fillers_enabled"] or not self.s["fillers"]:
            return
        n = len(self.s["fillers"])
        idx = (self._filler_idx + step) % n if self._filler_idx >= 0 else 0
        self._set_filler(self.s["fillers"][idx])

    def _on_arrow(self, e, step: int):
        w = e.widget
        # flèche dans un champ où l'on écrit (contexte, modèle, réglages) : comportement normal
        if not isinstance(w, tk.Misc) or w.winfo_toplevel() is not self.root:
            return None
        if isinstance(w, (tk.Entry, ttk.Entry, tk.Scale, ttk.Scale)) or w in self._editable_texts():
            return None
        if step == 0:
            self.force_send()
        else:
            self.cycle_filler(step)
        return "break"

    def _flash_filler(self):
        widgets = (self.filler_frame, self.filler_lbl, *self._filler_btns)
        if hasattr(self, "filler_frame2"):
            widgets += (self.filler_frame2, self.filler_lbl2, *self._filler_btns2)
        for w in widgets:
            w.configure(bg="#5a4a16")
        self.root.after(500, lambda: [w.configure(bg=FILLER_BG) for w in widgets])

    def hide_filler(self):
        for frame in (self.filler_frame, getattr(self, "filler_frame2", None)):
            if frame is not None and frame.winfo_manager():
                frame.pack_forget()

    def _write(self, txt: str, tag: str, entry: dict | None = None):
        """Réponses audio : onglet Audio + onglet Screen. Sans `entry` : petit bloc à part."""
        at_bottom = self.text.yview()[1] > 0.97
        self.text.insert("end", txt, tag)
        if at_bottom:
            self.text.see("end")
        if hasattr(self, "atext"):  # (le message d'accueil de l'onglet Audio reste dans l'onglet Audio)
            self._entry_write(entry or self._new_entry("audio"), txt, tag)

    def _set_status(self):
        if self.listener is None:
            color, label = MUTED, "Stopped"
        elif self.busy:
            color, label = BLUE, "Analyzing…"
        elif self.speaking:
            color, label = ORANGE, "Speech detected"
        else:
            color, label = GREEN, "Listening"
        self.dot.itemconfigure(self.dot_id, fill=color)
        self.status_lbl.configure(text=label, fg=color if color != MUTED else MUTED)
        self.dot2.itemconfigure(self.dot2_id, fill=color)  # même état dans l'onglet Screen
        self.status_lbl2.configure(text=label, fg=color)

    def _meter(self, db: float):
        thr = self.listener.segmenter.threshold() if self.listener else self.s["threshold_db"]
        # même vu-mètre dans l'onglet Audio et dans la barre 🎧 Audio de l'onglet Screen
        for cv, bar, line in ((self.meter, self.meter_bar, self.meter_thr),
                              (self.meter2, self.meter2_bar, self.meter2_thr)):
            w = cv.winfo_width()
            to_x = lambda v, w=w: max(0, min(w, (v + 70) / 70 * w))
            cv.coords(bar, 0, 0, to_x(db), 8)
            x = to_x(thr)
            cv.coords(line, x, 0, x, 8)
            cv.itemconfigure(bar, fill=ORANGE if self.speaking else GREEN)

    # ----------------------------------------------------------- périphériques
    def refresh_devices(self):
        self.devices = ac.list_devices()
        self.device_cb["values"] = [d.label for d in self.devices]
        idx = next((i for i, d in enumerate(self.devices) if d.id == self.s["device"]), 0)
        self.device_cb.current(idx)
        self.device_cb2["values"] = self.device_cb["values"]  # même source dans l'onglet Screen
        self.device_cb2.current(idx)

    def _on_device2_change(self):
        self.device_cb.current(self.device_cb2.current())
        self.on_device_change()

    def selected_device(self) -> str:
        i = self.device_cb.current()
        return self.devices[i].id if 0 <= i < len(self.devices) else ac.DEFAULT_OUTPUT

    def on_device_change(self):
        self.device_cb2.current(self.device_cb.current())
        self.s["device"] = self.selected_device()
        save_settings(self.s)
        if self.listener:  # redémarre la capture sur la nouvelle source
            self._stop_listener()
            self._start_listener()

    # ----------------------------------------------------------------- options
    def on_model_change(self):
        m = self.model_var.get().strip()
        if not m or m == self.s["model"] and (not self.responder or self.responder.model == m):
            return
        was_live = is_live(self.s["model"])
        self.s["model"] = m
        save_settings(self.s)
        if self.responder:
            self.responder.set_model(m)
            self._check_responder()
        if self.listener and (was_live or is_live(m)):  # moteur différent : on relance l'écoute
            self._stop_listener()
            self._start_listener()
            self._set_status()
        self._update_context_info()  # le coût du contexte dépend du modèle

    def on_topmost(self):
        self.s["topmost"] = self.topmost_var.get()
        self.root.attributes("-topmost", self.s["topmost"])
        save_settings(self.s)

    def on_transcripts(self):
        self.s["show_transcripts"] = self.tr_var.get()
        save_settings(self.s)

    def open_settings(self):
        SettingsDialog(self)

    def apply_settings(self):
        if self.capture_hotkey:  # Ctrl+S / Ctrl+X partout, ou seulement dans VMware
            self.capture_hotkey.anywhere = bool(self.s.get("hotkeys_anywhere"))
            self.capture_hotkey.solo = bool(self.s.get("solo_keys"))
        self._paint_solo()  # « Q A \ Z » a pu changer dans ⚙ Settings
        self._paint_mic()
        if self.listener and self.s.get("mic_context"):
            self._start_mic()   # ne fait rien s'il écoute déjà
        elif not self.s.get("mic_context"):
            self._stop_mic()
        self._paint_style()  # « Answer length » a pu changer dans ⚙ Settings
        if self.responder:
            self.responder.answer_style = self.s["answer_style"]
            self.responder.answer_language = self.s["answer_language"]
            self.responder.custom_instructions = self.s["custom_instructions"]
            self.responder.backup_model = self.s["backup_model"]
            self.responder.manual = self.s["send_mode"] == "manual"  # Send -> toujours titre + corps
            self.responder.context = self.ai_context()
        self._sync_live()
        self.show_filler()  # (ou la cache si désactivée ; nouvelle phrase si la liste a changé)
        if self.listener:
            seg = self.listener.segmenter
            seg.threshold_db = float(self.s["threshold_db"])
            seg.silence_frames = max(1, int(self.s["silence_ms"]) // ac.FRAME_MS)
        save_settings(self.s)

    def _sync_live(self):
        """Copie réglages + contexte dans la session Live ; nouvelle session s'ils ont changé
        (la consigne d'une session Live est fixée à la connexion)."""
        if not self.live:
            return
        wanted = (self.s["answer_style"], self.s["answer_language"], self.s["custom_instructions"],
                  self.ai_context())
        if wanted != (self.live.answer_style, self.live.answer_language, self.live.custom_instructions,
                      self.live.context):
            (self.live.answer_style, self.live.answer_language, self.live.custom_instructions,
             self.live.context) = wanted
            self.live.reconfigure()

    # -------------------------------------------------------------- démarrage
    def ensure_responder(self) -> bool:
        if self.responder:
            return True
        key = load_api_key()
        if not key:
            key = ask_api_key(self.root)
            if not key:
                return False
            save_api_key(key)
        self._api_key = key
        try:
            self.responder = GeminiResponder(key, self.s["model"], self.s["backup_model"])
        except Exception as exc:
            messagebox.showerror("Responder H", f"Could not start Gemini:\n{exc}")
            return False
        self.apply_settings()
        self._check_responder(load_models=True)
        return True

    def _check_responder(self, load_models: bool = False):
        r = self.responder

        def job():
            try:
                name = r.check()
                self.ui_q.put(("info", f"Model: {name}"))
            except Exception as exc:
                fallback = r.pick_fallback_model() if getattr(exc, "code", None) == 404 else None
                if fallback:
                    r.set_model(fallback)
                    self.ui_q.put(("model", {"name": fallback}))
                    self.ui_q.put(("info", f"Model: {fallback}"))
                else:
                    from gemini_responder import _short_error
                    self.ui_q.put(("error", {"msg": _short_error(exc)}))
            if load_models:
                try:
                    self.ui_q.put(("models", r.list_models()))
                except Exception:
                    pass

        threading.Thread(target=job, daemon=True).start()

    def _paint_start(self, running: bool):
        """Bouton Start/Stop, dans l'onglet Audio et dans l'onglet Screen."""
        cfg = ({"text": "■  Stop", "bg": RED, "fg": "#1a0b0b"} if running
               else {"text": "▶  Start", "bg": GREEN, "fg": "#0b1a12"})
        for b in (self.start_btn, getattr(self, "start_btn2", None)):
            if b:
                b.configure(**cfg)
        if getattr(self, "start_btn2", None):
            self.start_btn2.configure(font=("Segoe UI", 9, "bold"))  # barre compacte de l'onglet Screen

    def toggle(self):
        if self.listener:
            self._stop_listener()
            self._paint_start(False)
        else:
            if not self.ensure_responder():
                return
            self._start_listener()
            self._paint_start(True)
            if self._context_shown():  # on cache le contexte : plus de place pour les réponses
                self.toggle_context()
            if not self.worker or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._work, args=(self.seg_q, self._gen),
                                               daemon=True, name="Gemini")
                self.worker.start()
        self._set_status()

    def _start_listener(self):
        if is_live(self.s["model"]):
            self.live = LiveResponder(self._api_key or load_api_key(), self.s["model"],
                                      lambda _k, **d: self.ui_q.put((_k, d)))
            self.live.answer_style = self.s["answer_style"]
            self.live.answer_language = self.s["answer_language"]
            self.live.custom_instructions = self.s["custom_instructions"]
            self.live.context = self.ai_context()
            self.live.manual = self.s["send_mode"] == "manual"
            self.live.start()
        self.listener = ac.AudioListener(
            self.selected_device(),
            on_segment=self._on_segment,
            on_stream=self._on_stream,
            on_flush=self._on_flush,
            on_level=lambda db, active: self.ui_q.put(("level", (db, active))),
            on_error=lambda msg: self.ui_q.put(("capture_error", msg)),
            threshold_db=float(self.s["threshold_db"]),
            silence_ms=int(self.s["silence_ms"]),
            min_speech_ms=60 if self.s["send_mode"] == "manual" else 400,
        )
        self.listener.start()
        self._start_mic()
        self.listen_since = time.perf_counter()
        # ← → marchent aussi depuis les autres fenêtres (appli d'appel) pendant l'écoute
        if self.global_arrows:
            self.global_arrows.start()
            if not self.global_arrows.ok:
                self._write("⚠ Arrow keys only work while this window is active (keyboard hook refused).\n\n", "err")
            if not self.global_arrows.hotkey_ok:
                self._write(f"{SEND_KEY} is already used by another app: it still works here, "
                            "but that app will also receive it.\n\n", "info")

    def _on_segment(self, seg):
        """Thread de capture : une phrase vient de finir."""
        if self.live:  # en mode Live, l'audio est déjà parti au fil de l'eau
            return
        if self.s["send_mode"] == "manual":  # manuel : on garde, l'envoi se fera au Send
            with self._manual_lock:
                self._manual_buf.append(seg)
                total = sum(len(x) for x in self._manual_buf)
                while total > MANUAL_MAX_S * ac.SAMPLE_RATE and len(self._manual_buf) > 1:
                    total -= len(self._manual_buf.pop(0))
            return
        self.seg_q.put((seg, time.perf_counter(), False))

    def _on_flush(self):
        """Thread de capture, après un Send : en mode manuel, c'est ici que la question part."""
        if self.s["send_mode"] != "manual":
            return  # auto : la phrase en cours vient déjà d'être envoyée
        heard = self._manual_frames * ac.FRAME_MS / 1000
        self._manual_frames = 0
        if self.live:
            sent = self.live.send_now()
        else:
            with self._manual_lock:
                buf, self._manual_buf = self._manual_buf, []
            sent = bool(buf)
            if sent:  # toutes les phrases depuis le dernier Send, en une seule question
                gap = np.zeros(int(0.3 * ac.SAMPLE_RATE), np.float32)
                parts = []
                for x in buf:
                    parts += [x, gap]
                self.seg_q.put((np.concatenate(parts[:-1]), time.perf_counter(), True))
        self.ui_q.put(("manual_sent", heard if sent else 0.0))

    def _on_stream(self, kind, data):
        """Thread de capture : début / trames / fin de la parole (Live + compteur du mode manuel)."""
        if kind in ("start", "frame"):
            # l'audio du PC est prioritaire : on retient quand il parle pour écarter le micro
            self._pc_voice_t = time.perf_counter()
        if kind == "frame" and self.s["send_mode"] == "manual":
            self._manual_frames += 1
            if self._manual_frames % 33 == 1:  # ≈ une fois par seconde
                self.ui_q.put(("manual_heard", self._manual_frames * ac.FRAME_MS / 1000))
        live = self.live
        if not live:
            return
        if kind == "start":
            live.speech_start(data)
        elif kind == "frame":
            live.speech_frame(data)
        else:
            live.speech_end()

    # ------------------------------------------- micro de l'utilisateur = CONTEXTE
    # L'audio du PC pose les questions et reçoit les réponses. Le micro, lui, n'est jamais
    # répondu : il est transcrit et ajouté au contexte, pour que l'IA sache de quoi on parle.
    # Quand les deux parlent en même temps, l'audio du PC gagne : l'extrait du micro est jeté
    # (le micro entend de toute façon les haut-parleurs, ce serait la même phrase en double).
    MIC_OVERLAP_S = 0.4  # marge autour de l'extrait pour juger du chevauchement

    def _start_mic(self):
        if self.mic_listener or not self.s.get("mic_context"):
            return
        capture = self._mic_capture = object()
        try:
            self.mic_listener = ac.AudioListener(
                self.s.get("mic_device") or ac.DEFAULT_INPUT,
                on_segment=lambda seg: self._on_mic_segment(seg, capture),
                on_error=lambda msg: self.ui_q.put(("mic_error", (capture, msg))),
                threshold_db=float(self.s["threshold_db"]),
                silence_ms=600,
                min_speech_ms=500,  # plus exigeant que l'audio PC : pas de « hmm » isolé
            )
            self.mic_listener.start()
        except Exception as exc:
            self.mic_listener = None
            self.ui_q.put(("mic_error", (capture, str(exc))))
            return
        if not self.mic_worker or not self.mic_worker.is_alive():
            self.mic_worker = threading.Thread(target=self._mic_work, daemon=True, name="MicContext")
            self.mic_worker.start()

    def _stop_mic(self):
        self._mic_capture = None
        if self.mic_listener:
            self.mic_listener.stop()
            self.mic_listener = None

    def _on_mic_segment(self, seg, capture):
        """Thread de capture du micro : une phrase vient d'être dite."""
        if capture is not self._mic_capture:
            return
        now = time.perf_counter()
        debut = now - len(seg) / ac.SAMPLE_RATE - self.MIC_OVERLAP_S
        if self._pc_voice_t >= debut:  # l'audio du PC parlait pendant cette phrase : il est prioritaire
            return
        self.mic_q.put((capture, seg, time.strftime("%H:%M:%S")))

    def _mic_work(self):
        """Transcrit les phrases du micro, une par une, sans jamais gêner les réponses."""
        while True:
            job = self.mic_q.get()
            if job is None:
                return
            capture, seg, heure = job
            if capture is not self._mic_capture or not self.s.get("mic_context") or not self.responder:
                continue
            try:
                audio, mime = ac.encode(seg)
                if capture is not self._mic_capture:
                    continue
                texte, usage = self.responder.transcribe(audio, mime)
            except Exception as exc:
                self.ui_q.put(("mic_error", (capture, str(exc))))
                continue
            if usage:
                self.ui_q.put(("usage", {"items": [(TRANSCRIBE_MODEL, usage)]}))
            if texte:
                self.ui_q.put(("mic_line", (capture, {"time": heure, "text": texte})))

    def _add_mic_line(self, d: dict):
        """La phrase n'est PAS affichée : c'est toi qui l'as dite, tu la connais déjà. Elle part
        seulement dans le contexte lu par l'IA. Seul le compteur bouge, pour montrer que ça marche."""
        self.mic_lines.append(d)
        del self.mic_lines[:-40]
        n = len(self.mic_lines)
        self.info_lbl.configure(text=f"🎤 context: {n} line{'s' if n > 1 else ''} of what you said")
        # le contexte part un peu après : en mode Live, chaque envoi relance la session
        if self._mic_sync_after:
            self.root.after_cancel(self._mic_sync_after)
        self._mic_sync_after = self.root.after(2500, self._apply_ai_context)

    def mic_context(self) -> str:
        """Ce que l'utilisateur a dit au micro : contexte seulement, jamais une question."""
        if not self.mic_lines:
            return ""
        keep = self.mic_lines[-int(self.s.get("mic_keep", 10)):]
        body = "\n".join(f"[{l['time']}] {l['text']}" for l in keep)
        return ("WHAT I SAID OUT LOUD myself, heard through my own microphone (oldest to newest). "
                "These lines are NOT questions and you must never answer them: they tell you what "
                "is being discussed, what I have already said and what I am working on. Use them "
                "so that your next answer fits the conversation and does not repeat me:\n" + body)

    def set_mic_context(self, on: bool | None = None):
        on = (not self.s.get("mic_context")) if on is None else bool(on)
        if on == bool(self.s.get("mic_context")):
            return
        self.s["mic_context"] = on
        save_settings(self.s)
        self._paint_mic()
        if on:
            if self.listener:
                self._start_mic()
            self._write("🎤 Mic ON as CONTEXT: what you say is transcribed and given to the AI, "
                        "never answered. PC audio keeps the priority when both talk.\n\n", "info")
        else:
            self._stop_mic()
            self._write("🎤 Mic context off. The selected audio source keeps listening.\n\n", "info")
        self._apply_ai_context()

    def _paint_mic(self):
        on = bool(self.s.get("mic_context"))
        for b in getattr(self, "_mic_btns", []):
            b.configure(text="🎤 Mic on" if on else "🎤 Mic off",
                        bg="#3a4050" if on else PANEL, fg=FG if on else MUTED,
                        font=("Segoe UI", 9, "bold" if on else "normal"))

    def _mic_switch(self, parent) -> tk.Button:
        """Interrupteur « mon micro sert de contexte » (le même réglage dans les deux onglets)."""
        b = self._small_btn(parent, "", self.set_mic_context)
        self._mic_btns.append(b)
        self._paint_mic()
        return b

    def _stop_listener(self):
        self._stop_mic()
        if self.listener:
            self.listener.stop()
            self.listener = None
        if self.listen_since:
            self.listen_total += time.perf_counter() - self.listen_since
            self.listen_since = None
        if self.global_arrows:
            self.global_arrows.stop()
        if self.live:
            self.live.stop()
            self.live = None
        self.busy = False
        self.speaking = False

    def force_send(self):
        """Send (bouton, ↓ ou Ctrl+E) : auto -> envoie la phrase en cours sans attendre la pause ;
        manuel -> envoie tout ce qui a été entendu depuis le dernier Send."""
        if not self.listener:
            self.info_lbl.configure(text="Press ▶ Start first")
            return
        self.listener.force_flush()

    def set_send_mode(self, mode: str):
        if mode == self.s["send_mode"]:
            return
        self.s["send_mode"] = mode
        save_settings(self.s)
        with self._manual_lock:
            self._manual_buf = []
        self._manual_frames = 0
        if self.listener:
            self.listener.segmenter.min_speech_frames = (2 if mode == "manual"
                                                         else 400 // ac.FRAME_MS)
        if self.responder:
            self.responder.manual = mode == "manual"
        if self.live:
            self.live.manual = mode == "manual"
            if mode == "auto":
                self.live.send_now()  # question manuelle en cours : on l'envoie maintenant
            self.live.reconfigure()  # consigne + fonctions propres au mode : nouvelle session
        self._paint_mode()
        self.info_lbl.configure(text="Auto: answers after each pause" if mode == "auto"
                                else f"Manual: Send ({SEND_KEY}) → title and useful reply")

    # ------------------------------------------------- langue des réponses (FR / EN)
    def _lang_switch(self, parent) -> tk.Frame:
        """Deux boutons FR | EN : la langue de TOUTES les réponses (audio et analyses d'écran).
        Le même réglage est partagé par les deux onglets."""
        box = tk.Frame(parent, bg=PANEL)
        btns = {}
        for key, label in (("fr", "FR"), ("en", "EN")):
            b = tk.Button(box, text=label, command=lambda k=key: self.set_answer_language(k), relief="flat",
                          bd=0, padx=9, pady=2, cursor="hand2", takefocus=0,
                          activebackground="#343946", activeforeground=FG, font=("Segoe UI", 9))
            b.pack(side="left")
            btns[key] = b
        self._lang_btns.append(btns)
        self._paint_lang()
        return box

    def set_answer_language(self, lang: str):
        if lang == self.s["answer_language"]:
            return
        self.s["answer_language"] = lang
        save_settings(self.s)
        self._paint_lang()
        if self.responder:
            self.responder.answer_language = lang
        self._sync_live()  # mode Live : la consigne est fixée à la connexion -> nouvelle session
        name = {"fr": "French", "en": "English"}[lang]
        self._write(f"Answers in {name}.\n\n", "info")
        self.info_lbl.configure(text=f"Answers in {name}")

    def _paint_lang(self):
        for btns in getattr(self, "_lang_btns", []):
            for key, b in btns.items():
                on = key == self.s["answer_language"]
                b.configure(bg="#3a4050" if on else PANEL, fg=FG if on else MUTED,
                            font=("Segoe UI", 9, "bold" if on else "normal"))

    # ------------------- touches simples : Q = Send · A = capture · \ = envoyer · Z = autre solution
    def _solo_switch(self, parent) -> tk.Button:
        """Interrupteur du mode « touches simples ». Allumé, les quatre touches déclenchent
        directement l'action, sans Ctrl — et ne peuvent plus être tapées ailleurs."""
        b = tk.Button(parent, text=SOLO_TEXT, command=self.toggle_solo_keys, relief="flat", bd=0,
                      padx=9, pady=5, cursor="hand2", takefocus=0, activebackground="#343946",
                      activeforeground=FG, font=("Segoe UI", 9))
        self._solo_btns.append(b)
        self._paint_solo()
        return b

    def toggle_solo_keys(self):
        """Clic sur le bouton, case des réglages ou Ctrl+Alt+Q (même depuis la VM)."""
        on = not bool(self.s.get("solo_keys"))
        self.s["solo_keys"] = on
        save_settings(self.s)
        if self.capture_hotkey:
            self.capture_hotkey.solo = on
        self._paint_solo()
        if on:
            self._write("⌨ Single keys ON — Q = Send · A = Capture · \\ = Send captures · "
                        "Z = other solution. These four keys can no longer be typed: press "
                        "Ctrl+Alt+Q (or click the button) to type again.\n\n", "info")
        else:
            self._write("⌨ Single keys OFF — Q, A, \\ and Z type normally again. "
                        "Ctrl+E / Ctrl+S / Ctrl+X / Ctrl+Z keep working.\n\n", "info")
        self.info_lbl.configure(text="⌨ Q A \\ Z active" if on else "⌨ Single keys off")

    def _paint_solo(self):
        on = bool(self.s.get("solo_keys"))
        for b in getattr(self, "_solo_btns", []):
            b.configure(bg=ACCENT if on else PANEL, fg="#1a1405" if on else MUTED,
                        font=("Segoe UI", 9, "bold" if on else "normal"))

    # ------------------------------------- longueur des réponses (Short / Normal / Detailed)
    def _style_switch(self, parent) -> tk.Frame:
        """Trois boutons sur la barre d'onglets : la longueur des réponses audio.
        C'est le même réglage que « Answer length » dans ⚙ Settings."""
        box = tk.Frame(parent, bg=PANEL)
        self._style_btns = {}
        for key in ANSWER_STYLES:
            b = tk.Button(box, text=key.capitalize(), command=lambda k=key: self.set_answer_style(k),
                          relief="flat", bd=0, padx=7, pady=2, cursor="hand2", takefocus=0,
                          activebackground="#343946", activeforeground=FG, font=("Segoe UI", 9))
            b.pack(side="left")
            self._style_btns[key] = b
        self._paint_style()
        return box

    def set_answer_style(self, style: str):
        if style == self.s["answer_style"]:
            return
        self.s["answer_style"] = style
        save_settings(self.s)
        self._paint_style()
        if self.responder:
            self.responder.answer_style = style
        self._sync_live()  # mode Live : la consigne est fixée à la connexion -> nouvelle session
        desc = STYLE_LABELS[style]
        self._write(f"Answers: {desc}.\n\n", "info")
        self.info_lbl.configure(text=f"Answers: {desc}")

    def _paint_style(self):
        for key, b in getattr(self, "_style_btns", {}).items():
            on = key == self.s["answer_style"]
            b.configure(bg="#3a4050" if on else PANEL, fg=FG if on else MUTED,
                        font=("Segoe UI", 9, "bold" if on else "normal"))

    def _paint_mode(self):
        manual = self.s["send_mode"] == "manual"
        # onglet Audio + onglet Screen (ce dernier n'existe pas encore au premier appel)
        btns = list(self.mode_btns.items()) + list(getattr(self, "mode_btns2", {}).items())
        for key, b in btns:
            on = key == self.s["send_mode"]
            b.configure(bg="#3a4050" if on else PANEL, fg=FG if on else MUTED,
                        font=("Segoe UI", 9, "bold" if on else "normal"))
        # en manuel, Send devient le bouton principal
        for sb, size in ((self.send_btn, 10), (getattr(self, "send_btn2", None), 9)):  # 9 : barre compacte
            if sb:
                sb.configure(bg=ACCENT if manual else PANEL, fg="#1a1405" if manual else FG,
                             font=("Segoe UI", size, "bold" if manual else "normal"))

    def reset_all(self):
        """⟲ Reset de l'onglet Screen : débloque les DEUX traitements, l'audio et l'image.
        À utiliser quand un modèle ne répond plus (« ⏳ Analyzing… » qui ne finit jamais)."""
        self._reset_image()
        self.reset()

    def _reset_image(self):
        """Oublie les envois à l'IA image en attente ou en cours : une analyse qui ne revient
        jamais ne bloque plus les suivantes (sa réponse tardive sera ignorée)."""
        while True:
            try:
                self.shot_q.get_nowait()
            except queue.Empty:
                break
        self._img_gen += 1
        stuck, self.shot_pending = self.shot_pending, 0
        self._image_entry = None
        if stuck:
            self._swrite(f"⟲ Reset: {stuck} screen analysis dropped.\n\n", "info")
        self._img_status("Ready · Ctrl+S capture · Ctrl+X send", MUTED)
        self._update_image_info()

    def reset(self):
        """⟲ Reset : débloque tout. Oublie les phrases en attente et la conversation récente,
        relance l'écoute (session Live neuve). Garde les réponses affichées, le contexte, les réglages."""
        was_listening = self.listener is not None
        self._stop_listener()
        self._gen += 1                       # les réponses des anciennes requêtes seront ignorées
        old_q, self.seg_q = self.seg_q, queue.Queue()
        old_q.put((None, 0, False))          # l'ancien thread s'arrête après sa requête en cours
        self.worker = None
        with self._manual_lock:
            self._manual_buf = []
        self._manual_frames = 0
        if self.responder:
            self.responder.history.clear()
        self.busy = self.speaking = False
        self.current_answer = ""
        self._write("⟲ Reset: pending sentences dropped, conversation memory cleared.\n\n", "info")
        if was_listening:
            self.toggle()
        else:
            self._set_status()
        self.info_lbl.configure(text="Reset done")

    # ---------------------------------------------------------- thread Gemini
    def _work(self, q: queue.Queue, gen: int):
        def emit(_k, **d):  # (nom « _k » : « kind » peut être un argument des événements)
            if gen == self._gen:  # après un Reset, les réponses tardives sont ignorées
                self.ui_q.put((_k, d))

        while True:
            seg, t_end, manual = q.get()
            if seg is None or gen != self._gen:
                return
            r = self.responder
            if r is None:
                continue
            self.ui_q.put(("busy", q.qsize()))
            audio, mime = ac.encode(seg)
            r.process(audio, emit, t_ref=t_end, mime=mime, manual=manual)
            if gen != self._gen:
                return
            self.ui_q.put(("idle", q.qsize()))

    # ------------------------------------------------------ boucle d'affichage
    def _drain(self):
        try:
            while True:
                kind, data = self.ui_q.get_nowait()
                self._handle(kind, data)
        except queue.Empty:
            pass
        info = self.info_lbl.cget("text")  # même ligne d'info (✋ 6 s heard…) dans la barre 🎧 Audio
        if info.startswith(("📸", "📤", "Screen", "Code copied", "No code")):
            info = ""  # infos de l'image : déjà dans la barre 🖥 Screen
        if self.info_lbl2.cget("text") != info:
            self.info_lbl2.configure(text=info)
        cinfo = self.ctx_info.cget("text")  # taille / coût du contexte audio, sous l'Audio context
        if self.actx_info.cget("text") != cinfo:
            self.actx_info.configure(text=cinfo)
        self._after_id = self.root.after(30, self._drain)

    def _handle(self, kind: str, d):
        now = time.strftime("%H:%M:%S")
        if kind.startswith(("img_", "shot_")) and self._handle_image(kind, d):
            return
        if kind == "level":
            db, active = d
            if active != self.speaking:
                self.speaking = active
                self._set_status()
                if active and self.responder and not self.live:  # on ouvre la connexion maintenant
                    self.responder.warmup()
            self._meter(db)
        elif kind == "busy":
            self.busy = True
            self.info_lbl.configure(text=f"{d} queued" if d else "")
            self._set_status()
        elif kind == "idle":
            self.busy = False
            self.info_lbl.configure(text=f"{d} queued" if d else self.info_lbl.cget("text"))
            self._set_status()
        elif kind == "transcript":
            if self.s["show_transcripts"] and d["text"] and d["text"] != "(rien)":
                e = self._new_entry("audio")
                self._write(f"{now}  ", "time", e)
                self._write(f"“{d['text']}”\n", "t", e)
        elif kind == "question":
            self.current_answer = ""
            # un bloc par réponse audio (question -> réponse -> ⏱) : jamais coupé par une analyse d'écran
            e = self._audio_entry = self._new_entry("audio")
            self._write(f"{now}\n", "time", e)
            # ❓ question posée · 📝 pas de question (mode Manual : titre résumant ce qui a été dit)
            self._write(f"{'📝' if d.get('qtype') == 'note' else '❓'} {d['text']}\n", "q", e)
            if d.get("qtype") != "note":
                self.show_filler(new_phrase=True)  # nouvelle question : phrase suivante
        elif kind == "delta":
            self.current_answer += d["text"]
            if self._audio_entry is None:
                self._audio_entry = self._new_entry("audio")
            self._write(d["text"], "a", self._audio_entry)
        elif kind == "done":
            self.last_answer = self.current_answer.strip()
            reason = d.get("fallback_reason")
            fallback = f" · Fallback: {reason}" if reason else ""
            self._write(
                f"\n⏱ answer in {d['first_s']:.1f} s · complete in {d['total_s']:.1f} s"
                f" · {d['model']}{fallback}\n\n",
                "lat", self._audio_entry,
            )
            self._audio_entry = None
            self.info_lbl.configure(text=f"Last answer: {d['first_s']:.1f} s")
        elif kind == "none":
            self.info_lbl.configure(text=f"{now} · no question")
        elif kind == "error":
            self._write(f"⚠ {d['msg']}\n\n", "err")
        elif kind == "capture_error":
            self._write(f"⚠ {d}\n\n", "err")
            self._stop_listener()
            self._paint_start(False)
            self._set_status()
        elif kind == "mic_line":  # phrase dite au micro : contexte, jamais une question
            capture, line = d
            if capture is self._mic_capture:
                self._add_mic_line(line)
        elif kind == "mic_error":
            capture, message = d
            if capture is not self._mic_capture:
                return
            self._write(f"⚠ Mic context: {message}\n\n", "err")
            self._stop_mic()
            self.s["mic_context"] = False
            save_settings(self.s)
            self._paint_mic()
        elif kind == "key":  # flèche pressée dans une autre fenêtre (appli d'appel)
            if d in ("down", "send"):
                self.force_send()
            else:
                self.cycle_filler(-1 if d == "left" else 1)
        elif kind == "usage":
            self._add_usage(d["items"])
        elif kind == "info":
            self.info_lbl.configure(text=d["text"] if isinstance(d, dict) else d)
        elif kind == "manual_heard":
            if self.s["send_mode"] == "manual":
                self.info_lbl.configure(text=f"✋ {d:.0f} s heard · press Send ({SEND_KEY})")
        elif kind == "manual_sent":
            self.info_lbl.configure(text=f"Sent ({d:.0f} s of speech)" if d else "Nothing heard yet")
        elif kind == "busy_live":  # Live : la fin de la question est partie, on attend la réponse
            self.busy = d["active"]
            self._set_status()
        elif kind == "models":
            values = list(dict.fromkeys(LIVE_MODELS + DEFAULT_MODELS + d))
            self.model_cb["values"] = values
            self.model_cb2["values"] = values
        elif kind == "model":  # bascule automatique vers un modèle disponible
            self.model_var.set(d["name"])
            self.s["model"] = d["name"]
            save_settings(self.s)

    # ------------------------------------------------------------------ divers
    def clear(self):
        self.text.delete("1.0", "end")
        # onglet Screen : on efface aussi les réponses audio (sauf l'aide et une réponse en cours)
        keep = {self._welcome_ids["audio"], id(self._audio_entry)}
        self.answer_log = [e for e in self.answer_log
                           if e["src"] != "audio" or e["id"] in keep or id(e) in keep]
        self._render_answers()

    def copy_last(self):
        if self.last_answer:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.last_answer)
            self.info_lbl.configure(text="Answer copied ✔")

    def on_close(self):
        if self._ctx_after:  # enregistre le contexte en cours de frappe
            self.root.after_cancel(self._ctx_after)
            self.apply_context()
        self._stop_listener()
        self.seg_q.put((None, 0, False))
        self.shot_q.put(None)
        if self.capture_hotkey:
            self.capture_hotkey.stop()
        if self.window_group:
            self.window_group.stop()
        if self._img_ctx_after:  # enregistre le Context image en cours de frappe
            self._save_image_context()
        if getattr(self, "ctx_win", None) is not None:  # garde la taille / place de la fenêtre Contexts
            if self.ctx_win._after_id:
                self.ctx_win.after_cancel(self.ctx_win._after_id)
            self.s["ctx_window_geometry"] = self.ctx_win.geometry()
        h = self.apane.winfo_height()  # hauteur du panneau des réponses audio (onglet Screen)
        # 1 px si l'onglet Screen n'a jamais été affiché ; zone partagée = toute la hauteur
        if h > 50 and self.s.get("screen_view") != "shared":
            self.s["screen_audio_height"] = h
        # (1 px si l'onglet Audio n'est pas affiché à la fermeture : on garde l'ancienne hauteur)
        if self._context_shown() and self.ctx_frame.winfo_height() > 50:
            self.s["context_height"] = self.ctx_frame.winfo_height()
        self.s["geometry"] = self.root.geometry()
        save_settings(self.s)
        self.root.after_cancel(self._after_id)
        self.root.destroy()


def ask_api_key(root) -> str | None:
    key = simpledialog.askstring(
        "Gemini API key",
        "Paste your Gemini API key (free at https://aistudio.google.com/apikey).\n"
        "It will be saved in the .env file in the app folder.",
        parent=root, show="•",
    )
    return key.strip() if key and key.strip() else None


def ask_openai_key(root) -> str | None:
    key = simpledialog.askstring(
        "OpenAI API key",
        "Paste your OpenAI API key (https://platform.openai.com/api-keys) to use ChatGPT\n"
        "models on screenshots. It will be saved in the .env file in the app folder.",
        parent=root, show="•",
    )
    return key.strip() if key and key.strip() else None


class ContextWindow(tk.Toplevel):
    """Fenêtre « Contexts » : Audio context (📋 Context, lu par Gemini audio) et Image context (lu
    par l'IA image), en grand. Mêmes textes que dans l'app : modifier ici modifie là-bas."""

    def __init__(self, app: App):
        super().__init__(app.root)
        self.app = app
        self.title("Responder H — Contexts")
        self.configure(bg=BG)
        self.geometry(on_screen(app.s.get("ctx_window_geometry") or "720x820"))
        self.minsize(420, 360)
        self.attributes("-topmost", bool(app.s["topmost"]))  # comme la fenêtre principale
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.texts: dict[str, tk.Text] = {}
        self.infos: dict[str, tk.Label] = {}
        self._after_id = None

        foot = tk.Frame(self, bg=BG)
        foot.pack(side="bottom", fill="x", padx=12, pady=10)
        app._btn(foot, "✖ Close", self.close).pack(side="right")
        tk.Label(foot, text="Saved automatically. Reopen with 📋 Context or 🗗 Edit.", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8)).pack(side="left")

        paned = tk.PanedWindow(self, orient="vertical", bg="#2a2e37", sashwidth=8, bd=0, relief="flat",
                               sashrelief="flat", opaqueresize=True)
        paned.pack(fill="both", expand=True, padx=12, pady=(12, 0))
        for which, title, hint, add, src in (
            ("audio", "🎧 Audio context", "read only by Gemini audio: resume, job offer, topic…",
             app.load_context_file, app.ctx_text),
            ("image", "🖥 Image context", "read only by the image AI: exercises, languages, how to answer…",
             app.load_image_context_file, app.img_ctx_text),
        ):
            pane = tk.Frame(paned, bg=BG)
            head = tk.Frame(pane, bg=BG)
            head.pack(fill="x", pady=(0, 4))
            app._btn(head, "📄 Add a file", add).pack(side="right")
            tk.Label(head, text=title, bg=BG, fg=FG, font=("Segoe UI", 10, "bold")).pack(side="left")
            tk.Label(head, text=f"  {hint}", bg=BG, fg=MUTED, font=("Segoe UI", 8)).pack(side="left")
            info = tk.Label(pane, text="", bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w")
            info.pack(side="bottom", fill="x", pady=(3, 6))
            border = tk.Frame(pane, bg=BORDER)
            border.pack(fill="both", expand=True)
            t = tk.Text(border, bg=PANEL, fg=FG, insertbackground=FG, wrap="word", relief="flat", bd=0,
                        padx=10, pady=8, font=("Segoe UI", 10), undo=True, autoseparators=True)
            sb = ttk.Scrollbar(border, orient="vertical", command=t.yview)
            t.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            t.pack(side="left", fill="both", expand=True, padx=1, pady=1)
            t.insert("1.0", src.get("1.0", "end-1c"))
            t.edit_modified(False)
            t.edit_reset()
            # ici -> champ de l'app (qui enregistre et recopie partout ailleurs)
            t.bind("<<Modified>>", lambda e, t=t, src=src: self._on_modified(t, src))
            self.texts[which], self.infos[which] = t, info
            paned.add(pane, minsize=120, stretch="always")
        self._refresh_infos()
        self.texts["audio"].focus_set()

    def _on_modified(self, t: tk.Text, src: tk.Text):
        if not t.edit_modified():
            return
        t.edit_modified(False)
        self.app._copy_text(t, src)

    def _refresh_infos(self):
        """Taille / coût de chaque contexte, recopiés depuis l'app."""
        a = self.app
        tok = pricing.estimate_tokens(a.image_context())
        img = (f"≈ {pricing.fmt_int(tok)} tokens sent with each screenshot analysis" if tok
               else "No image context: the image AI only gets the screenshots.")
        for which, text in (("audio", a.ctx_info.cget("text")), ("image", img)):
            if self.infos[which].cget("text") != text:
                self.infos[which].configure(text=text)
        self._after_id = self.after(400, self._refresh_infos)

    def close(self):
        if getattr(self, "_after_id", None):
            self.after_cancel(self._after_id)  # sinon Tk appellerait une fenêtre détruite
            self._after_id = None
        if self.winfo_exists():
            self.app.s["ctx_window_geometry"] = self.geometry()
            save_settings(self.app.s)
            self.destroy()
        self.app._context_window_closed()


class SettingsDialog(tk.Toplevel):
    def __init__(self, app: App):
        super().__init__(app.root)
        self.app = app
        s = app.s
        self.title("Settings")
        self.configure(bg=BG, padx=16, pady=14)
        self.attributes("-topmost", bool(app.s["topmost"]))  # comme la fenêtre principale
        self.transient(app.root)
        self.resizable(False, False)

        cols = tk.Frame(self, bg=BG)
        cols.pack(fill="both", expand=True)
        left = tk.Frame(cols, bg=BG)
        left.pack(side="left", fill="both", expand=True, padx=(0, 18))
        right = tk.Frame(cols, bg=BG)
        right.pack(side="left", fill="both", expand=True)

        def label(parent, text, sub=None):
            tk.Label(parent, text=text, bg=BG, fg=FG, font=("Segoe UI", 10, "bold"), anchor="w").pack(fill="x", pady=(8, 0))
            if sub:
                tk.Label(parent, text=sub, bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w", justify="left").pack(fill="x")

        def textbox(parent, content, height):
            t = tk.Text(parent, height=height, width=46, bg=PANEL, fg=FG, insertbackground=FG,
                        relief="flat", font=FONT, wrap="word", padx=6, pady=4)
            t.insert("1.0", content)
            t.pack(fill="both", expand=True, pady=(4, 0))
            return t

        # ---- colonne gauche : réponses et détection
        label(left, "Answer length")
        self.style_var = tk.StringVar(value=s["answer_style"])
        f = tk.Frame(left, bg=BG)
        f.pack(fill="x")
        for k in ANSWER_STYLES:
            tk.Radiobutton(f, text=k.capitalize(), value=k, variable=self.style_var, bg=BG, fg=FG,
                           selectcolor=PANEL, activebackground=BG, activeforeground=FG,
                           font=FONT).pack(side="left", padx=(0, 10))

        label(left, "Microphone — context only, never answered",
              "What you say into it is transcribed and handed to the AI as context\n"
              "(what you are talking about). It is NEVER treated as a question.\n"
              "If the PC audio speaks at the same time, the PC audio wins and your\n"
              "clip is dropped — your mic also hears the speakers.")
        self.mic_var = tk.BooleanVar(value=bool(s.get("mic_context")))
        tk.Checkbutton(left, text="Listen to my mic and use it as context", variable=self.mic_var,
                       bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG, activeforeground=FG,
                       font=FONT, bd=0, highlightthickness=0, anchor="w").pack(fill="x")
        self._mic_devices = ac.list_inputs()
        noms = [d.label for d in self._mic_devices]
        courant = next((d.label for d in self._mic_devices if d.id == s.get("mic_device")),
                       noms[0] if noms else "")
        self.mic_dev_var = tk.StringVar(value=courant)
        ttk.Combobox(left, textvariable=self.mic_dev_var, values=noms, state="readonly",
                     font=FONT).pack(fill="x", pady=(4, 0))

        label(left, "Backup model (normal models only)",
              "If the answer hasn't arrived after 2.5 s (or on a 503 error), the sentence\n"
              "is sent again to this model and the fastest answer is shown. The same\n"
              "model as the main one works well: a slow request is usually a one-off.")
        self.backup_var = tk.StringVar(value=s["backup_model"] or NO_BACKUP)
        models = [NO_BACKUP] + [m for m in app.model_cb["values"]]
        ttk.Combobox(left, textvariable=self.backup_var, values=models, font=FONT).pack(fill="x", pady=(4, 0))

        label(left, "Silence before sending (ms)", "Shorter = faster, but a question may get cut in two.")
        self.sil_var = tk.IntVar(value=int(s["silence_ms"]))
        tk.Scale(left, from_=300, to=2000, resolution=50, orient="horizontal", variable=self.sil_var,
                 bg=BG, fg=FG, troughcolor=PANEL, highlightthickness=0, length=360).pack(fill="x")

        label(left, "Voice detection threshold (dB)", "Lower = more sensitive. The orange mark on the level meter shows it.")
        self.thr_var = tk.IntVar(value=int(s["threshold_db"]))
        tk.Scale(left, from_=-70, to=-20, resolution=1, orient="horizontal", variable=self.thr_var,
                 bg=BG, fg=FG, troughcolor=PANEL, highlightthickness=0, length=360).pack(fill="x")

        # ---- colonne droite : textes
        label(right, "Custom instructions",
              "E.g.: “I'm in a job interview for a Python developer role,\n"
              "answer in the first person as if you were me.”")
        self.instr = textbox(right, s["custom_instructions"], 4)

        label(right, "Filler phrases",
              "Always shown, ready to say before the answer (fixed text, nothing\n"
              "is generated). Changes with each new question; ← → to pick another.")
        self.fill_var = tk.BooleanVar(value=bool(s["fillers_enabled"]))
        tk.Checkbutton(right, text="Show a filler phrase", variable=self.fill_var, bg=BG, fg=FG,
                       selectcolor=PANEL, activebackground=BG, activeforeground=FG, font=FONT,
                       bd=0, highlightthickness=0, anchor="w").pack(fill="x")
        self.fillers = textbox(right, "\n".join(s["fillers"]), 6)

        label(right, "Window group")
        self.group_var = tk.BooleanVar(value=bool(s.get("group_with_vm", True)))
        tk.Checkbutton(right, text="Responder H + VM window act as one group:\nminimize, restore and "
                                   "bring to front together", variable=self.group_var, bg=BG, fg=FG,
                       selectcolor=PANEL, activebackground=BG, activeforeground=FG, font=FONT, bd=0,
                       highlightthickness=0, anchor="w", justify="left").pack(fill="x")

        label(right, "Ctrl+S / Ctrl+X")
        self.anywhere_var = tk.BooleanVar(value=bool(s.get("hotkeys_anywhere")))
        tk.Checkbutton(right, text="Capture and send from ANY window, not just VMware\n"
                                   "(while Responder H is open, Save and Cut stop working\n"
                                   "everywhere else)", variable=self.anywhere_var, bg=BG, fg=FG,
                       selectcolor=PANEL, activebackground=BG, activeforeground=FG, font=FONT, bd=0,
                       highlightthickness=0, anchor="w", justify="left").pack(fill="x")

        label(right, "Single keys (no Ctrl)",
              "Ctrl+Alt+Q switches it on and off at any time, even from inside the VM.")
        self.solo_var = tk.BooleanVar(value=bool(s.get("solo_keys")))
        tk.Checkbutton(right, text="Q = Send · A = Capture · \\ = Send captures · Z = other\n"
                                   "solution. While this is on, those four keys can no longer\n"
                                   "be typed anywhere (the Ctrl shortcuts keep working)",
                       variable=self.solo_var, bg=BG, fg=FG,
                       selectcolor=PANEL, activebackground=BG, activeforeground=FG, font=FONT, bd=0,
                       highlightthickness=0, anchor="w", justify="left").pack(fill="x")

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", pady=(14, 0))
        app._btn(btns, "Change API key", self.change_key).pack(side="left")
        app._btn(btns, "Save", self.save, bg=GREEN, fg="#0b1a12", bold=True).pack(side="right")
        app._btn(btns, "Cancel", self.destroy).pack(side="right", padx=8)

    def save(self):
        s = self.app.s
        s["answer_style"] = self.style_var.get()
        s["silence_ms"] = int(self.sil_var.get())
        s["threshold_db"] = int(self.thr_var.get())
        s["custom_instructions"] = self.instr.get("1.0", "end").strip()
        s["fillers_enabled"] = bool(self.fill_var.get())
        s["group_with_vm"] = bool(self.group_var.get())
        s["hotkeys_anywhere"] = bool(self.anywhere_var.get())
        s["solo_keys"] = bool(self.solo_var.get())
        mic_avant = (s.get("mic_context"), s.get("mic_device"))
        s["mic_context"] = bool(self.mic_var.get())
        s["mic_device"] = next((d.id for d in self._mic_devices
                                if d.label == self.mic_dev_var.get()), ac.DEFAULT_INPUT)
        if (s["mic_context"], s["mic_device"]) != mic_avant:
            self.app._stop_mic()  # relancé par apply_settings avec le nouveau réglage
        lines = [l.strip() for l in self.fillers.get("1.0", "end").splitlines() if l.strip()]
        s["fillers"] = lines or list(DEFAULT_FILLERS)
        backup = self.backup_var.get().strip()
        s["backup_model"] = "" if backup == NO_BACKUP else backup
        self.app.apply_settings()
        self.destroy()

    def change_key(self):
        key = ask_api_key(self)
        if key:
            save_api_key(key)
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GOOGLE_API_KEY", None)
            self.app.responder = None
            if self.app.listener:
                self.app.ensure_responder()
            messagebox.showinfo("Responder H", "API key saved.", parent=self)


def _console_is_ours() -> bool:
    """True si l'app a une console créée JUSTE pour elle (lancée avec python.exe par un double-clic,
    un raccourci…) ; False sans console (pythonw) ou dans un terminal ouvert par toi (cmd, PowerShell)."""
    import ctypes
    from ctypes import wintypes as W

    k32 = ctypes.windll.kernel32
    k32.GetConsoleWindow.restype = W.HWND
    if not k32.GetConsoleWindow():
        return False
    pids = (W.DWORD * 16)()
    n = k32.GetConsoleProcessList(pids, 16)
    if not 0 < n <= 16:
        return False
    k32.OpenProcess.restype = W.HANDLE
    for pid in pids[:n]:
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            buf, size = ctypes.create_unicode_buffer(1024), W.DWORD(1024)
            if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return False
            exe = buf.value.rsplit("\\", 1)[-1].lower()
        finally:
            k32.CloseHandle(h)
        if exe not in ("python.exe", "py.exe"):
            return False  # cmd, PowerShell… : ta console, on n'y touche pas
    return True


def _relaunch_without_console() -> bool:
    """Lancée avec python.exe, l'app aurait une fenêtre noire (console ou Windows Terminal) à côté.
    On se relance alors avec pythonw.exe (sans console) et on quitte : la fenêtre noire se ferme."""
    import subprocess

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if os.environ.get("RH_NO_RELAUNCH") or not pythonw.exists() or not _console_is_ours():
        return False
    env = dict(os.environ, RH_NO_RELAUNCH="1")  # jamais de boucle
    subprocess.Popen([str(pythonw), str(Path(__file__).resolve()), *sys.argv[1:]], cwd=os.getcwd(), env=env,
                     creationflags=0x00000008 | 0x00000200, close_fds=True)  # DETACHED + NEW_GROUP
    return True


def _dpi_aware():
    """« Per-monitor DPI aware » : Windows ne redimensionne plus la fenêtre quand elle passe sur
    un écran d'une autre échelle (125 % → 100 %…). C'est ce qui permet à VM Desk de la placer au
    pixel près sur deux écrans. En échange, c'est à nous de mettre l'interface à l'échelle, voir
    `scale_ui` : sans ça, tout serait petit sur un écran à 125 %."""
    import ctypes
    for call in (lambda: ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)),
                 lambda: ctypes.windll.shcore.SetProcessDpiAwareness(2),   # per-monitor v1
                 lambda: ctypes.windll.shcore.SetProcessDpiAwareness(1)):  # au pire : comme avant
        try:
            if call() in (0, 1, True):  # 0 = OK, 1 = BOOL vrai selon l'API appelée
                return
        except Exception:
            continue


def scale_ui(root) -> float:
    """Dit à Tk l'échelle de l'écran (il la croit toujours à 100 %). Retourne le facteur."""
    global UI_SCALE
    dpi = 96
    try:
        import ctypes
        dpi = ctypes.windll.user32.GetDpiForWindow(root.winfo_id()) or 96
    except Exception:
        pass
    k = dpi / 96
    try:
        root.tk.call("tk", "scaling", dpi / 72)  # points -> pixels : les polices suivent
    except tk.TclError:
        k = 1.0
    UI_SCALE = k
    return k


def main():
    if sys.platform == "win32":
        _dpi_aware()
        try:
            if _relaunch_without_console():
                return  # la copie sans console a pris le relais
        except Exception:
            pass
        try:  # identité propre : son bouton et son icône dans la barre des tâches (pas « Python »)
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ResponderH.App")
        except Exception:
            pass
    root = tk.Tk()
    scale_ui(root)  # polices à l'échelle de l'écran (Tk croit toujours être à 100 %)
    try:  # icône de Responder H (barre de titre, barre des tâches, fenêtres Contexts / zoom)
        root.iconbitmap(default=str(APP_DIR / "assets" / "responder.ico"))
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
