"""Tarifs Gemini API — palier payant « Standard », en dollars US par million de tokens.

Source : https://ai.google.dev/gemini-api/docs/pricing (relevé le 22/11/2026).
Le coût affiché est théorique pour les modèles utilisés sur le palier gratuit.
Gemini 4 Neon est disponible sur le palier payant uniquement.
"""

from __future__ import annotations

from datetime import date
from typing import NamedTuple


class Price(NamedTuple):
    text_in: float   # entrée texte
    audio_in: float  # entrée audio
    out: float       # sortie (réflexion comprise)
    cached: float    # entrée lue depuis le cache (cache implicite)
    audio_out: float = 0.0  # sortie audio (modèles Live) ; 0 = même prix que `out`


PRICES = {
    "gemini-3.5-flash-lite": Price(0.30, 0.30, 2.50, 0.03),
    "gemini-3.1-flash-lite": Price(0.25, 0.50, 1.50, 0.025),
    "gemini-3.8-flash": Price(0.75, 0.75, 3.75, 0.075),  # jusqu'au 31/12/2026
    "gemini-4-hydrogen": Price(1.50, 1.50, 7.50, 0.075),  # https://aistudio.google.com/docs/models/gemini-4-hydrogen#pricing
    "gemini-4-neon": Price(3.00, 3.00, 15.00, 0.15),  # https://aistudio.google.com/docs/models/gemini-4-neon#pricing
    # Live (gemini-3.8-live, 3.8 Live Extended Thinking, 3.1 Flash Live Preview) : audio en
    # entrée 3 $/M, texte en sortie 4,50 $/M, audio en sortie 12 $/M. Cache : non publié.
    "gemini-3.8-live": Price(0.75, 3.00, 4.50, 0.75, 12.00),
}
PRICES_2027 = {
    "gemini-3.8-flash": Price(1.50, 1.50, 7.50, 0.15),  # à partir du 01/01/2027
}
# Modèles dont le tarif n'est pas publié : on prend le plus proche (estimation).
ALIASES = {
    "gemini-flash-lite-latest": "gemini-3.5-flash-lite",
    "gemini-flash-latest": "gemini-3.8-flash",
    "gemini-3.8-live-extended-thinking": "gemini-3.8-live",
    "gemini-3.1-flash-live-preview": "gemini-3.8-live",
}


def price_for(model: str, today: date | None = None) -> tuple[Price, bool]:
    """Retourne (tarif, exact). `exact` = False si le tarif est une estimation."""
    today = today or date.today()
    exact = model in PRICES
    name = model if exact else ALIASES.get(model)
    if name is None:
        name = ("gemini-3.8-live" if "live" in model
                else "gemini-3.5-flash-lite" if "lite" in model else "gemini-3.8-flash")
    if today >= date(2027, 1, 1) and name in PRICES_2027:
        return PRICES_2027[name], exact
    return PRICES[name], exact


def cost_usd(model: str, text_in: int, audio_in: int, out: int, cached: int = 0,
             audio_out: int = 0) -> tuple[float, bool]:
    p, exact = price_for(model)
    cached = min(cached, text_in)
    usd = ((text_in - cached) * p.text_in + cached * p.cached + audio_in * p.audio_in + out * p.out
           + audio_out * (p.audio_out or p.out)) / 1e6
    return usd, exact


def estimate_tokens(text: str) -> int:
    """Estimation rapide (≈ 4 caractères par token en français/anglais)."""
    return round(len(text) / 4) if text else 0


def fmt_int(n: int) -> str:
    return f"{n:,}"  # format anglais : 12,345


def fmt_usd(x: float) -> str:
    if x == 0:
        return "$0"
    digits = 4 if x < 0.01 else 3 if x < 1 else 2
    return f"${x:.{digits}f}"  # format anglais : $0.0013
