"""Envoi des extraits audio à Gemini : transcription + détection de question + réponse.

Un seul appel par extrait (pas de speech-to-text séparé) et réponse en streaming,
pour que la réponse commence à s'afficher le plus tôt possible. Si l'extrait ne
contient pas de question, le flux est coupé dès que le modèle l'indique.

Anti-lenteur : si le modèle principal ne répond pas en HEDGE_AFTER_S secondes
(ou renvoie une erreur de surcharge), le même extrait part aussi vers le modèle
de secours, et c'est le premier qui répond qui est affiché.
"""

from __future__ import annotations

import json
import queue
import re
import threading
import time
from collections import deque
from typing import Callable, Iterator

from google import genai
from google.genai import errors, types

# Mesuré le 14/11/2026 : les « Lite » répondent en 0,5–2 s, les Flash complets
# sont souvent surchargés (503 / > 10 s). Ordre = préférence par défaut.
GEMINI_4_AUDIO_MODELS = ("gemini-4-hydrogen", "gemini-4-neon")
DEFAULT_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-lite-latest",
                  "gemini-flash-latest", *GEMINI_4_AUDIO_MODELS]
# Mesuré le 22/11/2026 : quand Gemini est lent, c'est une requête isolée qui traîne
# (6 s au lieu de 1,1 s) ; relancer le MÊME modèle répond en général tout de suite.
DEFAULT_BACKUP = DEFAULT_MODELS[0]
HEDGE_AFTER_S = 2.5  # délai avant de relancer la phrase en parallèle (secours)
# Dernier recours si le principal et le secours sont tous deux surchargés.
ALTERNATE_MODELS = ["gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-flash-lite-latest"]

ANSWER_STYLES = {
    "short": "Answer in 1 to 3 sentences maximum, straight to the point.",
    "normal": "Answer in one short paragraph (5 sentences maximum); a few bullet points if useful.",
    "detailed": "Give a complete, well-structured answer, with bullet points if useful.",
}
# anciens réglages enregistrés en français -> nouvelles clés
_OLD_STYLES = {"court": "short", "détaillé": "detailed"}

# Langue des réponses, choisie dans l'application (bouton FR / EN)
LANGUAGES = {"en": "English", "fr": "French"}

# Micro de l'utilisateur : on ne demande qu'une transcription, donc le modèle le moins cher.
TRANSCRIBE_MODEL = "gemini-3.5-flash-lite"
TRANSCRIBE_PROMPT = (
    "Transcribe this audio clip faithfully, in the language that is spoken. It comes from the "
    "user's own microphone: it is NOT a question for you and you must not answer it. Write ONLY "
    "the transcription: no quotes, no comment, no translation, no speaker label. If there is no "
    "intelligible speech, answer exactly: (nothing)"
)


def language_name(code: str) -> str:
    return LANGUAGES.get((code or "en").lower(), LANGUAGES["en"])

QUESTION_FOCUS = """Identify the subject, comparison terms, and requested steps in the current
audio before consulting earlier turns or supplied notes. Keep both terms of a comparison in the
title and body. Use earlier turns only to resolve a reference in the current audio. When the
speaker changes subjects, answer the new subject and leave the previous one out.
Use nearby words and the stated scenario in the current audio to disambiguate similar-sounding
technical terms. If a key term is still unclear, say which part is unclear and answer the parts
you can hear. If the audio is unintelligible, say so without substituting a topic from the notes.
For multipart requests and related follow-ups, answer each audible part in order, including the
last subquestion. Use extra short sentences when needed. Leave out words from a cut-off question
that you cannot hear clearly.
For general technical questions (define, explain, compare), answer from technical knowledge even
if the topic is absent from the supplied context. Use a general example unless the speaker asks
about the user's own projects or experience.
For questions about the user's work, use only relevant confirmed facts from the supplied context.
Say explicitly when a requested project detail is unconfirmed. If asked for both theory and
experience, answer the theory and then state what is confirmed about the user's work. For
hypothetical scenarios, describe what the user would check or do without claiming past results.
Give the answer directly instead of saying you are ready to explain or offering other topics."""

SYSTEM_PROMPT = """You are "Responder H", an assistant listening live to a computer's audio \
(meeting, call, video, class, job interview…). For each audio clip you receive:

1. Transcribe faithfully what is said, in its original language.
2. Decide whether the clip contains a REAL question that expects an answer:
   - a direct question ("What is…?", "How…?", "Why…?")
   - or an indirect request ("Explain…", "I'd like to know…", "Tell me about…").
   NOT a question: a plain statement, a greeting, a rhetorical question, song lyrics, music, \
noise, an ad, a cut-off sentence without a clear request.
3. ONLY if there is a question, answer it directly, accurately and clearly. Use the recent \
context if the question refers to it.
{style}

LANGUAGE: the question line and the answer must ALWAYS be in {lang}, even if the question \
was asked in another language. Never answer in another language.

MANDATORY output format, plain text, nothing before or after:
T: <transcription>
Q: <the question rephrased in one {lang} sentence>   (or exactly "Q: NONE" if there is no question)
R: <your answer in {lang}>   (only if there is a question)

No markdown (no **, no #). If nobody speaks: "T: (nothing)" then "Q: NONE"."""

# Mode Manual : l'utilisateur a appuyé sur Send -> on répond TOUJOURS (titre + corps),
# même s'il n'y a pas de question.
SYSTEM_PROMPT_MANUAL = """You are "Responder H", an assistant listening to a computer's audio \
(meeting, call, video, class, job interview…). The user pressed "Send": they want your help with \
what was just said, EVEN IF there is no question.

1. Transcribe faithfully what is said, in its original language.
2. If a REAL question was asked (direct, or a request like "tell me about…"): answer it directly, \
accurately and clearly.
3. Otherwise, still help: give a short title summarizing what was actually said, then the most useful \
text for the listener: a reply they could say, or the key points to remember.
Never invent or anticipate a question, and never ask your own question in the body.
Use the recent context when relevant.
{style}

LANGUAGE: the title/question line and the answer must ALWAYS be in {lang}, even if the audio is \
in another language.

Return a JSON object with these required fields:
- transcript: what was actually said, in its original language.
- is_question: true only for an actual question or request; false for statements and greetings.
- title: the question rephrased in one {lang} sentence if is_question is true; otherwise a short \
{lang} title (3 to 8 words) summarizing what was said.
- body: a nonempty answer or useful text for the listener, in {lang}.
Never return NONE or omit the title/body. If speech is unintelligible, say so briefly without \
inventing its content. No markdown in the field values (no **, no #)."""

MANUAL_RESPONSE_SCHEMA = types.Schema(
    type="OBJECT",
    properties={
        "transcript": types.Schema(type="STRING"),
        "is_question": types.Schema(type="BOOLEAN"),
        "title": types.Schema(type="STRING"),
        "body": types.Schema(type="STRING"),
    },
    required=["transcript", "is_question", "title", "body"],
)


class _ResponseFormatError(ValueError):
    """Réponse Manual inexploitable : un seul nouvel essai, puis erreur explicite."""

# Réflexion la plus courte possible ; certains modèles refusent MINIMAL -> LOW -> défaut.
THINKING = [
    types.ThinkingConfig(thinking_level="MINIMAL"),
    types.ThinkingConfig(thinking_level="LOW"),
    None,
]
# Ces modèles Gemini 4 commencent à LOW ; MINIMAL est refusé par l'API.
FIRST_THINKING_INDEX = dict.fromkeys(GEMINI_4_AUDIO_MODELS, 1)

_HEAD_RE = re.compile(r"T\s*:\s*(.*?)\n\s*([QN])\s*:", re.S)  # Q = question, N = note (Manual)
_NONE_RE = re.compile(r"\s*(AUCUNE|NONE)\b", re.I)
_R_RE = re.compile(r"\s*R\s*:\s*")
_RETRIABLE = (429, 500, 502, 503, 504)

Emit = Callable[..., None]


def _client_args() -> dict | None:
    """Garde la connexion HTTPS ouverte 5 min (au lieu de 5 s par défaut) : chaque nouvelle
    connexion coûte ~0,5 s (TCP + TLS) avant que Gemini commence à répondre."""
    try:
        import httpx2 as httpx_mod
    except ImportError:
        try:
            import httpx as httpx_mod
        except ImportError:
            return None
    return {"limits": httpx_mod.Limits(max_keepalive_connections=10, keepalive_expiry=300)}


class GeminiResponder:
    def __init__(self, api_key: str, model: str = DEFAULT_MODELS[0], backup_model: str = DEFAULT_BACKUP):
        # v1beta : seule version où existent les alias « -latest » (le SDK utilise v1 par défaut)
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(api_version="v1beta", timeout=20_000, client_args=_client_args()),
        )
        self._last_net = 0.0  # dernier échange réseau (pour le préchauffage)
        self.model = model
        self.backup_model = backup_model
        self.answer_style = "court"
        self.answer_language = "en"  # langue des réponses : "en" ou "fr" (bouton FR / EN)
        self.custom_instructions = ""
        self.context = ""  # documents / infos fournis par l'utilisateur (panneau « Contexte »)
        self.manual = False  # mode Manual : Send -> toujours un titre + un corps
        self.history: deque[str] = deque(maxlen=6)
        self._thinking_idx: dict[str, int] = {}  # réglage de réflexion accepté, par modèle

    # ------------------------------------------------------------------ outils
    def set_model(self, model: str):
        if model:
            self.model = model

    def check(self) -> str:
        """Valide la clé et le modèle (et ouvre la connexion HTTPS à l'avance)."""
        m = self.client.models.get(model=self.model)
        self._last_net = time.monotonic()
        return m.display_name or m.name or self.model

    def warmup(self, min_interval: float = 20.0):
        """Préchauffe la connexion (requête gratuite) dès que quelqu'un commence à parler :
        quand la phrase est finie, la connexion est déjà ouverte."""
        if time.monotonic() - self._last_net < min_interval:
            return
        self._last_net = time.monotonic()

        def job():
            try:
                self.client.models.get(model=self.model)
            except Exception:
                pass

        threading.Thread(target=job, daemon=True).start()

    def list_models(self) -> list[str]:
        names = []
        for m in self.client.models.list():
            name = (m.name or "").removeprefix("models/")
            actions = m.supported_actions or []
            if ("flash" in name or name in GEMINI_4_AUDIO_MODELS) and "generateContent" in actions and not any(
                bad in name for bad in ("image", "tts", "live", "audio", "embedding", "robotics", "omni")
            ):
                names.append(name)
        return sorted(set(names), key=_version_key, reverse=True)

    def pick_fallback_model(self) -> str | None:
        """Choisit un modèle Flash disponible si celui configuré n'existe pas."""
        try:
            available = [name for name in self.list_models() if name not in GEMINI_4_AUDIO_MODELS]
        except Exception:
            return None
        for name in DEFAULT_MODELS:
            if name in available:
                return name
        return (available or [None])[0]

    def _config(self, model: str, manual: bool | None = None) -> types.GenerateContentConfig:
        manual = self.manual if manual is None else manual
        system = (SYSTEM_PROMPT_MANUAL if manual else SYSTEM_PROMPT).format(
            style=ANSWER_STYLES.get(_OLD_STYLES.get(self.answer_style, self.answer_style), ""),
            lang=language_name(self.answer_language))
        if self.custom_instructions.strip():
            system += "\n\nUser instructions (follow them):\n" + self.custom_instructions.strip()
        if self.context.strip():
            system += (
                "\n\nCONTEXT provided by the user (documents, resume, meeting topic…). "
                "Use it to answer whenever the question relates to it:\n<<<\n"
                + self.context.strip() + "\n>>>"
            )
        system += "\n\n" + QUESTION_FOCUS
        return types.GenerateContentConfig(
            system_instruction=system,
            thinking_config=THINKING[self._thinking_idx.get(model, FIRST_THINKING_INDEX.get(model, 0))],
            max_output_tokens=2048,
            response_mime_type="application/json" if manual else None,
            response_schema=MANUAL_RESPONSE_SCHEMA if manual else None,
        )

    def _contents(self, audio: bytes, mime: str = "audio/wav") -> list[types.Content]:
        if self.history:
            ctx = "Earlier turns, for resolving references in the current audio only:\n" + "\n".join(
                f"- {h}" for h in self.history
            )
        else:
            ctx = "No previous context."
        ctx += "\n\nCurrent audio clip: identify and answer the request heard here."
        return [
            types.Content(
                role="user",
                parts=[
                    types.Part.from_text(text=ctx),
                    types.Part.from_bytes(data=audio, mime_type=mime),
                ],
            )
        ]

    # ------------------------------------------- micro de l'utilisateur -> contexte
    def transcribe(self, audio: bytes, mime: str = "audio/wav",
                   model: str = TRANSCRIBE_MODEL) -> tuple[str, dict]:
        """Transcrit un extrait du MICRO. Ce n'est pas une question : on ne veut que le texte,
        pour le donner comme contexte. Modèle léger : rapide et quelques centimes par heure.
        Retourne (texte, consommation) ; texte vide si rien d'intelligible."""
        contenus = [types.Content(role="user", parts=[
            types.Part.from_text(text=TRANSCRIBE_PROMPT),
            types.Part.from_bytes(data=audio, mime_type=mime),
        ])]
        rep = None
        for thinking in (THINKING[0], None):  # certains modèles refusent le réglage de réflexion
            try:
                rep = self.client.models.generate_content(
                    model=model, contents=contenus,
                    config=types.GenerateContentConfig(
                        temperature=0.0, max_output_tokens=512, thinking_config=thinking),
                )
                break
            except Exception:
                if thinking is None:
                    raise
        self._last_net = time.monotonic()
        text = (rep.text or "").strip().strip('"')
        if text.lower().startswith(("(nothing", "(rien", "(inaudible")):
            text = ""
        u = rep.usage_metadata
        usage = {"text_in": 0, "audio_in": 0, "out": 0, "cached": 0}
        if u:
            for d in (u.prompt_tokens_details or []):
                if str(getattr(d, "modality", "")).upper().endswith("AUDIO"):
                    usage["audio_in"] += d.token_count or 0
                else:
                    usage["text_in"] += d.token_count or 0
            if not usage["text_in"] and not usage["audio_in"]:
                usage["text_in"] = u.prompt_token_count or 0
            usage["out"] = u.candidates_token_count or 0
            usage["cached"] = u.cached_content_token_count or 0
        return text, usage

    # ------------------------------------------------------- course de modèles
    def _worker(self, src: str, model: str, contents, out: queue.Queue, cancel: threading.Event,
                manual: bool):
        """Diffuse les morceaux de texte d'un modèle dans `out` : (src, kind, data)."""
        got_chunk = False
        while True:
            stream = None
            try:
                self._last_net = time.monotonic()
                stream = self.client.models.generate_content_stream(
                    model=model, contents=contents, config=self._config(model, manual=manual)
                )
                for chunk in stream:
                    if cancel.is_set():
                        return
                    got_chunk = True
                    out.put((src, "text", (chunk.text or "", chunk.usage_metadata)))
                out.put((src, "end", None))
                return
            except errors.ClientError as exc:
                idx = self._thinking_idx.get(model, FIRST_THINKING_INDEX.get(model, 0))
                if (not got_chunk and exc.code == 400 and "think" in str(exc).lower()
                        and idx < len(THINKING) - 1):
                    self._thinking_idx[model] = idx + 1  # réglage refusé : on essaie le suivant
                    continue
                out.put((src, "exc", exc))
                return
            except Exception as exc:
                out.put((src, "exc", exc))
                return
            finally:
                close = getattr(stream, "close", None)
                if close:
                    try:
                        close()
                    except Exception:
                        pass

    def _race(self, contents, info: dict) -> Iterator[str]:
        """Renvoie le texte du premier modèle qui répond (principal, puis secours si lent)."""
        out: queue.Queue = queue.Queue()
        cancel = threading.Event()
        models = {"main": info.get("main_model") or self.model}
        # le secours peut être le même modèle : on relance simplement la même requête
        backup = info["backup_model"] if "backup_model" in info else (self.backup_model or None)
        if backup and "-live" in backup:
            backup = None  # un modèle Live ne peut pas répondre via generateContent

        def start(src):
            threading.Thread(target=self._worker, args=(src, models[src], contents, out, cancel,
                                                       info.get("manual", self.manual)),
                             daemon=True).start()

        usage = info.setdefault("usage", {})  # src -> (modèle, usage_metadata cumulé)

        def record(src, u):
            if u is not None:
                usage[src] = (models[src], u)

        start("main")
        running = {"main"}
        errs: dict[str, Exception] = {}
        deadline = time.perf_counter() + HEDGE_AFTER_S
        winner = None
        first = None
        try:
            while winner is None:
                wait = None if (backup is None or "backup" in models) else max(0.0, deadline - time.perf_counter())
                try:
                    src, kind, data = out.get(timeout=wait)
                except queue.Empty:  # principal trop lent : on lance aussi le secours
                    models["backup"] = backup
                    start("backup")
                    running.add("backup")
                    continue
                if kind == "exc":
                    running.discard(src)
                    errs[src] = data
                    retriable = _is_retriable(data)
                    if src == "main" and backup and "backup" not in models and retriable:
                        models["backup"] = backup
                        start("backup")
                        running.add("backup")
                        continue
                    if running:
                        continue  # l'autre modèle peut encore répondre
                    raise errs.get("main", data)
                winner = src
                first = None
                if kind == "text":
                    first = data[0]
                    record(src, data[1])
                if kind == "end":
                    break

            info["model"] = models[winner]
            info["started"] = True  # du texte est arrivé : plus question de relancer ailleurs
            if first:
                yield first
            if kind != "end":
                while True:
                    src, kind, data = out.get()
                    if kind == "text":
                        record(src, data[1])  # le perdant consomme aussi des tokens
                    if src != winner:
                        continue
                    if kind == "text":
                        yield data[0]
                    elif kind == "end":
                        break
                    else:
                        raise data
        finally:
            cancel.set()  # le perdant s'arrête à son prochain morceau

    # --------------------------------------------------------------- principal
    def process(self, audio: bytes, emit: Emit, t_ref: float | None = None, mime: str = "audio/wav",
                manual: bool | None = None):
        """Analyse un extrait. Événements envoyés via `emit(kind, **data)` :
        transcript(text) · question(text) · delta(text) · done(first_s, total_s, model)
        · none() · model(name) · error(msg)
        """
        t_ref = t_ref or time.perf_counter()
        tried_fallback = False
        # Le mode appartient à l'envoi, même si l'utilisateur change le bouton ensuite.
        info: dict = {"manual": self.manual if manual is None else manual}
        while True:
            try:
                self._run(audio, mime, emit, t_ref, info)
                return
            except _ResponseFormatError as exc:
                if not info.get("format_retry"):
                    info["format_retry"] = True
                    continue
                emit("error", msg=str(exc))
                return
            except errors.ClientError as exc:
                if exc.code == 404 and not tried_fallback:
                    # modèle inconnu pour cette clé : on bascule sur un Flash disponible
                    tried_fallback = True
                    fallback = self.pick_fallback_model()
                    if fallback and fallback != self.model:
                        emit("error", msg=f"Model '{self.model}' not found, switching to '{fallback}'.")
                        self.set_model(fallback)
                        emit("model", name=fallback)
                        continue
                if self._try_alternate(exc, info):
                    continue
                emit("error", msg=_short_error(exc))
                return
            except Exception as exc:
                if self._try_alternate(exc, info):
                    continue
                emit("error", msg=_short_error(exc))
                return

    def _try_alternate(self, exc: Exception, info: dict) -> bool:
        """Principal ET secours surchargés (503, délai…) : dernier essai sur un autre modèle,
        pour ne pas rater la question. Uniquement si rien n'a encore été affiché."""
        if info.get("started") or info.get("main_model") or not _is_retriable(exc):
            return False
        alt = next((m for m in ALTERNATE_MODELS if m not in (self.model, self.backup_model)), None)
        if not alt:
            return False
        manual = info.get("manual", self.manual)
        info.clear()
        info.update(main_model=alt, backup_model=None, manual=manual)
        return True

    def _run(self, audio: bytes, mime: str, emit: Emit, t_ref: float, info: dict | None = None):
        info = {} if info is None else info
        info.pop("usage", None)
        try:
            self._run_stream(audio, mime, emit, t_ref, info)
        finally:  # tokens consommés (y compris si le flux a été coupé ou a échoué)
            items = [(model, _usage_dict(u)) for model, u in info.get("usage", {}).values()]
            if items:
                emit("usage", items=items)

    def _run_stream(self, audio: bytes, mime: str, emit: Emit, t_ref: float, info: dict):
        if info.get("manual", self.manual):
            self._run_manual(audio, mime, emit, t_ref, info)
            return
        stream = self._race(self._contents(audio, mime), info)
        raw = ""
        head_done = False
        answer_from = -1  # index du début de la réponse dans `clean`
        sent = 0
        first_s = None
        transcript = ""
        try:
            for text in stream:
                raw += text
                clean = raw.replace("**", "")

                if not head_done:
                    head = _parse_head(clean, final=False)
                    if head is None:
                        continue
                    transcript, question, answer_from, kind = head
                    head_done = True
                    emit("transcript", text=transcript)
                    if question is None:  # pas de question : on coupe le flux tout de suite
                        self._remember(transcript)
                        emit("none")
                        return
                    emit("question", text=question, qtype=kind)

                if answer_from < 0:
                    answer_from = _answer_start(clean, final=False)
                if answer_from >= 0:
                    answer = clean[answer_from:]
                    if answer.endswith("*"):  # peut-être la moitié d'un « ** » : on attend
                        answer = answer[:-1]
                    if len(answer) > sent:
                        if first_s is None:
                            first_s = time.perf_counter() - t_ref
                        emit("delta", text=answer[sent:])
                        sent = len(answer)
        finally:
            stream.close()

        # fin du flux
        clean = raw.replace("**", "")
        if not head_done:
            head = _parse_head(clean, final=True)
            if head is None or head[1] is None:
                self._remember(head[0] if head else "")
                emit("none")
                return
            transcript, question, answer_from, kind = head
            emit("transcript", text=transcript)
            emit("question", text=question, qtype=kind)
        if answer_from < 0:
            answer_from = _answer_start(clean, final=True)
        answer = clean[answer_from:]
        if len(answer) > sent:
            if first_s is None:
                first_s = time.perf_counter() - t_ref
            emit("delta", text=answer[sent:])
        self._remember(transcript)
        emit("done", first_s=first_s or 0.0, total_s=time.perf_counter() - t_ref,
             model=info.get("model", self.model))

    def _run_manual(self, audio: bytes, mime: str, emit: Emit, t_ref: float, info: dict):
        """Un résultat structuré : pas de Q: NONE silencieux ni de faux titre en Manual."""
        stream = self._race(self._contents(audio, mime), info)
        try:
            raw = "".join(stream)
        finally:
            stream.close()
        try:
            result = json.loads(raw)
            transcript = result["transcript"]
            title, body = result["title"], result["body"]
            is_question = result["is_question"]
            if (not isinstance(transcript, str) or not isinstance(is_question, bool)
                    or not isinstance(title, str) or not title.strip()
                    or not isinstance(body, str) or not body.strip()):
                raise ValueError("Missing title or body")
        except (ValueError, TypeError, KeyError) as exc:
            raise _ResponseFormatError("Manual: no usable title and answer received. Please press Send again.") from exc
        self._remember(transcript)
        emit("transcript", text=transcript.strip())
        emit("question", text=title.strip(), qtype="question" if is_question else "note")
        emit("delta", text=body.strip())
        elapsed = time.perf_counter() - t_ref
        emit("done", first_s=elapsed, total_s=elapsed, model=info.get("model", self.model))

    def _remember(self, transcript: str):
        t = transcript.strip()
        if t and t not in ("(rien)", "(nothing)"):
            self.history.append(t[:400])


def _usage_dict(u) -> dict:
    """usage_metadata de Gemini -> {text_in, audio_in, out, cached} en tokens."""
    audio = sum(
        d.token_count or 0
        for d in (u.prompt_tokens_details or [])
        if "AUDIO" in str(d.modality).upper()
    )
    prompt = u.prompt_token_count or 0
    return {
        "text_in": max(0, prompt - audio),
        "audio_in": audio,
        "out": (u.candidates_token_count or 0) + (u.thoughts_token_count or 0),
        "cached": u.cached_content_token_count or 0,
    }


def _is_retriable(exc: Exception) -> bool:
    if isinstance(exc, errors.APIError):
        return exc.code in _RETRIABLE
    return True  # délai dépassé, coupure réseau…


def _parse_head(clean: str, final: bool):
    """Retourne (transcription, question|None, début_réponse, type) ou None si incomplet.
    type = "question" (ligne Q:) ou "note" (ligne N: du mode Manual, pas de question)."""
    m = _HEAD_RE.search(clean)
    if not m:
        if not final:
            return None
        text = clean.strip()
        if not text or "AUCUNE" in text.upper() or re.search(r"\bQ\s*:\s*NONE\b|^NONE\b", text, re.I):
            return (text, None, -1, "question")
        return ("", "(question detected)", 0, "question")  # format non respecté : on affiche tout
    transcript = m.group(1).strip()
    kind = "note" if m.group(2) == "N" else "question"
    rest_at = m.end()
    nl = clean.find("\n", rest_at)
    qpart = clean[rest_at:] if nl < 0 else clean[rest_at:nl]
    if _NONE_RE.match(qpart):
        return (transcript, None, -1, kind)
    if nl < 0 and not final:
        return None  # ligne Q pas encore complète
    question = qpart.strip() or "(question)"
    if nl < 0:
        return (transcript, question, len(clean), kind)
    return (transcript, question, _answer_start(clean, final, nl + 1), kind)


def _answer_start(clean: str, final: bool, after: int | None = None) -> int:
    if after is None:
        m = re.search(r"\n\s*[QN]\s*:[^\n]*\n", clean)
        if not m:
            return len(clean) if final else -1
        after = m.end()
    rest = clean[after:]
    rm = _R_RE.match(rest)
    if rm:
        return after + rm.end()
    if final or len(rest.strip()) > 3:
        return after + (len(rest) - len(rest.lstrip()))
    return -1  # on attend de voir arriver « R: »


def _version_key(name: str):
    """Trie « gemini-3.8-flash » avant « gemini-3.5-flash » ; les alias -latest en tête."""
    nums = re.findall(r"\d+(?:\.\d+)?", name)
    version = float(nums[0]) if nums else (99.0 if "latest" in name else 0.0)
    return (version, "lite" not in name, "preview" not in name, name)


def _short_error(exc: Exception) -> str:
    if isinstance(exc, errors.APIError):
        msg = getattr(exc, "message", None) or str(exc)
        hint = {
            400: "request rejected",
            401: "invalid API key",
            403: "API key refused",
            404: "model not found",
            429: "quota exceeded, try again shortly",
            500: "Gemini server error",
            503: "Gemini overloaded, try again",
        }.get(exc.code, "")
        return f"Gemini {exc.code} {hint} — {str(msg)[:200]}"
    return f"{type(exc).__name__}: {str(exc)[:200]}"
