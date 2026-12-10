"""Analyse des captures d'écran par une IA « image » puissante : Gemini (même clé que l'app)
ou ChatGPT (clé OpenAI à part). Le fournisseur est déduit du nom du modèle.

Résultat en streaming, au format :
TITLE: …   SCREEN: (texte lu à l'écran)   ANSWER: (réponse / solution)
Le résultat complet sert ensuite de contexte à Gemini (onglet Audio).
"""

from __future__ import annotations

import base64
import time
from datetime import date
from typing import Callable

from google import genai
from google.genai import types

# Modèles proposés (la liste se complète avec ceux de ton compte).
# Mesuré le 28/11/2026 sur des exercices de code en images (Python à écrire, Python et C++ à corriger,
# code exécuté) : 16/16 pour tous sauf gemini-4-hydrogen (8/16). gemini-4-argon (modèle phare de
# raisonnement / code de Google) est le plus rapide des sans-faute : ≈ 10 s, contre 13-20 s pour
# gemini-3.8-flash et 19-35 s pour gemini-pro-latest. OpenAI : https://developers.openai.com/api/docs/models
GEMINI_IMAGE_MODELS = ["gemini-4-argon", "gemini-3.8-flash", "gemini-pro-latest", "gemini-3.1-pro-preview",
                       "gemini-3.5-flash"]
OPENAI_IMAGE_MODELS = ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra"]
DEFAULT_IMAGE_MODEL = GEMINI_IMAGE_MODELS[0]
# Modèle Gemini pris automatiquement si le modèle choisi n'existe pas / n'est pas ouvert sur la clé
FALLBACK_IMAGE_MODEL = "gemini-3.8-flash"

# Tarifs OpenAI en $ par million de tokens (entrée, sortie), relevés le 27/11/2026
OPENAI_PRICES = {
    "gpt-6.2-astra": (8.0, 40.0),
    "gpt-6.2-sol": (2.0, 10.0),
    "gpt-6.1-terra": (1.0, 5.0),
    "gpt-6-luna": (0.1, 0.5),
}
# Gemini 4 Argon : 2 $ / 10 $ jusqu'au 30/11/2026, puis 4 $ / 20 $ (relevé le 28/11/2026)
ARGON_PRICES = ((date(2026, 12, 1), (4.0, 20.0)), (date.min, (2.0, 10.0)))

SYSTEM = """You are the "Screen" assistant of Responder H: an expert programmer who solves and \
corrects CODING EXERCISES. You receive ONE OR MORE screenshots of a VMware virtual machine window, in \
the order they were taken. They usually show a coding exercise (Python, C++, C, Java, C#, JavaScript, \
TypeScript, SQL, Bash…) in a code editor, a browser or a terminal; sometimes a quiz, a question or an \
error message.

0. Several screenshots usually show the SAME page scrolled down (a long statement, a long piece of \
code): merge them into one continuous content, in order, WITHOUT repeating the lines that overlap \
between two screenshots.
1. Identify the task and the programming language (from the code, the file name, the statement). \
Read carefully: the exact statement, the given code, the function names and signatures, the input / \
output format, the examples and constraints. Ignore the VMware / Windows interface itself (toolbars, \
menus, tabs, taskbar, clock).
2. Solve it. Keep the given names, signatures, includes / imports and input / output format. \
Find EVERY bug when the code is wrong (logic, off-by-one, integer division, wrong condition, \
uninitialized variable, missing return, memory…). Handle edge cases (empty input, single element, \
duplicates, negative numbers, overflow), and check your code against the examples on screen before \
answering. C++: standard C++17 with every needed #include. Python: Python 3. For a "what is the \
output?" question give the exact output; for a multiple choice, the correct letter(s) and why.
Use the user's context and the previous analyses when relevant (an exercise may continue from the \
previous screens).

3. NEVER repeat the exercise: no copy of the statement, no "SCREEN" section, no summary of what \
is on the image. Go straight to the answer — the user already has the screen in front of them.

4. ANSWER is written in THREE parts, in this order:

   PROBLEM — comment lines only (# in Python, // in C++/Java/JS…): one line saying what is asked, \
then the procedure, ONE NUMBERED STEP PER LINE. No code in this part.

   SOLUTION — ONE solution only, the best one here: the complete code, ready to paste, with a \
SHORT COMMENT ON EVERY INSTRUCTION. Then, under the code block, the line-by-line explanation \
("line 3: …", "line 4: …").

   INTERVIEW — the questions a technical jury is likely to ask about this code, each followed by \
my answer: 3 to 6 of them, and always the time and memory cost (Big-O) among them. Typical ones: \
why this approach rather than another, what happens on an empty / huge / malformed input, what I \
would change at scale, the traps of the language used here.

   The three section names are written in @LANG@ as well (in French: PROBLÈME, SOLUTION, \
ENTRETIEN), each alone on its line.

5. VOICE: every explanation is written in the FIRST PERSON SINGULAR — "I create…", "I check…", \
"I chose a dictionary because…" (in French: « je crée… », « je vérifie… »). I am the candidate \
explaining my own code out loud; never address the reader as "you".

6. Explanations are for a learner, level A2–B1: short sentences, everyday words, no jargon without \
a three-word gloss. The code itself stays professional.

LANGUAGE: write EVERYTHING in @LANG@: TITLE, SCREEN, every comment and every explanation. If the \
statement on screen is in another language, translate it into @LANG@ in SCREEN. The names YOU \
create (variables, helper functions) are also in @LANG@ — but a name imposed by the statement, by \
a given signature or by the language itself is copied exactly and never translated, and so is code \
already on screen (names, strings, comments as they are).

MANDATORY format, nothing before or after:
TITLE: <short @LANG@ title: language + task, e.g. "C++: fix the average function">
ANSWER:
<PROBLEM, SOLUTION, INTERVIEW — as described above, in @LANG@, first person>

CODE: every piece of code (in SCREEN or ANSWER) goes in a fenced block with its language, e.g.
```cpp
int main() { return 0; }
```
Keep exact indentation inside code blocks. Apart from code blocks: no markdown (no **, no #)."""

PREVIOUS_MAX_CHARS = 3000  # par capture précédente envoyée en contexte


# Ctrl+Z : on redemande la MÊME capture avec une autre approche. L'analyse précédente est déjà
# envoyée en contexte, d'où la consigne de ne pas la répéter.
ALTERNATIVE = """

SECOND SOLUTION REQUESTED: I already gave a first answer (it is in the context). Give ANOTHER \
approach to the same exercise — a different algorithm, data structure or language feature, not a \
cosmetic variant of the same code.

Open with ONE sentence that names the difference out loud, in this shape: "We can also solve it \
with <the idea>: this solution uses <what it uses>, where the first one used <what it used>." \
Then the same three parts (PROBLEM, SOLUTION, INTERVIEW), same first person.

End the INTERVIEW part with one question comparing the two approaches: speed, memory, readability, \
and which one I would defend in front of the jury, and why."""


def system_prompt(language: str = "en", alternative: bool = False) -> str:
    """La consigne, dans la langue de réponse choisie dans l'application (bouton FR / EN).
    `alternative` : Ctrl+Z, on redemande une autre solution pour la même capture.
    Le code, lui, n'est jamais traduit : la consigne le dit explicitement."""
    from gemini_responder import language_name
    text = SYSTEM + (ALTERNATIVE if alternative else "")
    return text.replace("@LANG@", language_name(language))

Emit = Callable[..., None]


def is_openai(model: str) -> bool:
    m = model.strip().lower()
    return m.startswith(("gpt", "chatgpt", "o1", "o3", "o4"))


def cost_usd(model: str, tok_in: int, tok_out: int) -> float | None:
    """Coût d'une analyse, ou None si le tarif du modèle n'est pas connu."""
    if model in OPENAI_PRICES:
        p_in, p_out = OPENAI_PRICES[model]
        return (tok_in * p_in + tok_out * p_out) / 1e6
    if model == "gemini-4-argon":
        p_in, p_out = next(p for since, p in ARGON_PRICES if date.today() >= since)
        return (tok_in * p_in + tok_out * p_out) / 1e6
    import pricing

    if model in pricing.PRICES:
        p = pricing.PRICES[model]
        return (tok_in * p.text_in + tok_out * p.out) / 1e6
    return None


def _user_text(context: str, instructions: str, previous: list[str], n_images: int = 1) -> str:
    parts = ["Analyze this screenshot." if n_images == 1 else
             f"Analyze these {n_images} screenshots, taken in this order (merge them if they show "
             "the same page scrolled)."]
    if instructions.strip():
        parts.append("User instructions (follow them):\n" + instructions.strip())
    if context.strip():
        parts.append("User context for the screenshots (follow it):\n<<<\n" + context.strip() + "\n>>>")
    if previous:
        prev = "\n\n".join(p[:PREVIOUS_MAX_CHARS] for p in previous)
        parts.append("Previous screenshots (oldest to newest):\n<<<\n" + prev + "\n>>>")
    return "\n\n".join(parts)


class ImageAnalyzer:
    def __init__(self):
        self._gemini: dict[str, genai.Client] = {}
        self._openai: dict[str, object] = {}

    # ------------------------------------------------------------ clients
    def _gemini_client(self, key: str) -> genai.Client:
        if key not in self._gemini:
            self._gemini[key] = genai.Client(
                api_key=key, http_options=types.HttpOptions(api_version="v1beta", timeout=180_000))
        return self._gemini[key]

    def _openai_client(self, key: str):
        if key not in self._openai:
            from openai import OpenAI  # importé seulement si ChatGPT est utilisé

            self._openai[key] = OpenAI(api_key=key, timeout=180)
        return self._openai[key]

    # ------------------------------------------------------------ analyse
    def analyze(self, pngs: bytes | list[bytes], model: str, emit: Emit, *, gemini_key: str | None,
                openai_key: str | None, context: str = "", instructions: str = "",
                previous: list[str] | None = None, language: str = "en",
                alternative: bool = False):
        """Envoie la ou les captures (une seule requête) et appelle emit("img_delta", text=…) au fil
        de la réponse, puis emit("img_done", …) ou emit("img_error", msg=…)."""
        if isinstance(pngs, bytes):
            pngs = [pngs]
        t0 = time.perf_counter()
        text = _user_text(context, instructions, previous or [], len(pngs))
        system = system_prompt(language, alternative)  # dans la langue choisie, 1re personne
        try:
            if is_openai(model):
                if not openai_key:
                    raise RuntimeError("no OpenAI API key")
                full, tin, tout = self._run_openai(pngs, model, text, openai_key, emit, system)
            else:
                if not gemini_key:
                    raise RuntimeError("no Gemini API key")
                try:
                    full, tin, tout = self._run_gemini(pngs, model, text, gemini_key, emit, system)
                except Exception as exc:
                    # modèle introuvable / pas ouvert sur cette clé : on bascule sur le secours
                    code = getattr(exc, "code", None)
                    if code not in (403, 404) or model == FALLBACK_IMAGE_MODEL:
                        raise
                    emit("img_delta", text=f"({model} unavailable: using {FALLBACK_IMAGE_MODEL})\n")
                    model = FALLBACK_IMAGE_MODEL
                    full, tin, tout = self._run_gemini(pngs, model, text, gemini_key, emit, system)
        except Exception as exc:
            emit("img_error", msg=_short(exc), model=model)
            return
        if not full.strip():
            emit("img_error", msg="empty answer from the image AI", model=model)
            return
        emit("img_done", text=full.strip(), model=model, secs=time.perf_counter() - t0,
             tok_in=tin, tok_out=tout, usd=cost_usd(model, tin, tout))

    def _run_gemini(self, pngs, model, text, key, emit, system: str | None = None):
        system = system or system_prompt()
        client = self._gemini_client(key)
        contents = [types.Content(role="user", parts=[
            *(types.Part.from_bytes(data=png, mime_type="image/png") for png in pngs),
            types.Part.from_text(text=text),
        ])]
        configs = [
            # haute résolution : petit texte (code, QCM) lisible
            types.GenerateContentConfig(system_instruction=system,
                                        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH),
            types.GenerateContentConfig(system_instruction=system),
        ]
        last_exc = None
        for cfg in configs:
            full, tin, tout = "", 0, 0
            try:
                for chunk in client.models.generate_content_stream(model=model, contents=contents, config=cfg):
                    piece = chunk.text or ""
                    if piece:
                        full += piece
                        emit("img_delta", text=piece)
                    um = chunk.usage_metadata
                    if um:
                        tin = um.prompt_token_count or tin
                        tout = (um.candidates_token_count or 0) + (um.thoughts_token_count or 0) or tout
                return full, tin, tout
            except Exception as exc:
                # modèle qui refuse media_resolution : on réessaie sans (seulement si rien n'est parti)
                if full or "resolution" not in str(exc).lower():
                    raise
                last_exc = exc
        raise last_exc

    def _run_openai(self, pngs, model, text, key, emit, system: str | None = None):
        system = system or system_prompt()
        client = self._openai_client(key)
        images = [{"type": "input_image", "detail": "high",
                   "image_url": "data:image/png;base64," + base64.b64encode(png).decode("ascii")}
                  for png in pngs]
        stream = client.responses.create(
            model=model,
            instructions=system,
            input=[{"role": "user", "content": [{"type": "input_text", "text": text}, *images]}],
            stream=True,
        )
        full, tin, tout = "", 0, 0
        for ev in stream:
            kind = getattr(ev, "type", "")
            if kind == "response.output_text.delta":
                full += ev.delta
                emit("img_delta", text=ev.delta)
            elif kind == "response.completed":
                u = getattr(ev.response, "usage", None)
                if u:
                    tin, tout = u.input_tokens or 0, u.output_tokens or 0
            elif kind == "response.failed":
                err = getattr(ev.response, "error", None)
                raise RuntimeError(getattr(err, "message", None) or "request failed")
            elif kind == "error":
                raise RuntimeError(getattr(ev, "message", None) or "request failed")
        return full, tin, tout

    # ------------------------------------------------------------ modèles
    def list_models(self, gemini_key: str | None, openai_key: str | None) -> list[str]:
        """Modèles du compte capables de lire une image (Gemini Pro/Flash, GPT)."""
        names: list[str] = []
        if gemini_key:
            try:
                from gemini_responder import _version_key

                g = []
                for m in self._gemini_client(gemini_key).models.list():
                    name = (m.name or "").removeprefix("models/")
                    bad = ("image", "live", "tts", "audio", "embedding", "robotics", "omni", "transcribe",
                           "computer-use", "customtools", "lite", "banana")
                    if (name.startswith("gemini") and ("pro" in name or "flash" in name)
                            and "generateContent" in (m.supported_actions or [])
                            and not any(b in name for b in bad)):
                        g.append(name)
                names += sorted(set(g), key=_version_key, reverse=True)
            except Exception:
                pass
        if openai_key:
            try:
                bad = ("image", "audio", "realtime", "tts", "transcribe", "search", "embedding", "codex")
                o = [m.id for m in self._openai_client(openai_key).models.list()
                     if m.id.startswith("gpt-") and not any(b in m.id for b in bad)]
                names += sorted(set(o), reverse=True)
            except Exception:
                pass
        return names


def _short(exc: Exception) -> str:
    msg = str(exc).replace("\n", " ")
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 401 or "invalid api key" in msg.lower() or "incorrect api key" in msg.lower():
        return "invalid API key (⚙ Settings → change it)"
    if code == 404:
        return "model not found on your account: choose another one"
    if code == 429:
        return "quota or rate limit reached (429): wait a bit or choose another model"
    return f"{type(exc).__name__}: {msg[:200]}"
