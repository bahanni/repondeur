"""Mode Live (gemini-3.8-live) : l'audio est envoyé EN CONTINU pendant que la personne parle,
et la réponse arrive en texte par un appel de fonction `afficher_reponse`.

Pourquoi un appel de fonction : les modèles Live ne savent répondre qu'en voix. En leur
demandant d'appeler `afficher_reponse(question, answer)` (ou `no_question` s'il n'y a pas de
question), on récupère du texte directement, sans voix générée (donc moins cher).

Mesuré le 25/11/2026 : réponse 0,8 à 1,3 s après la fin de la question, `no_question` en 0,7 s,
aucun audio produit.

Début / fin de parole : c'est NOTRE détecteur de voix qui les signale (activity_start /
activity_end) ; la détection automatique du serveur est désactivée.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from typing import Callable

import numpy as np
from google import genai
from google.genai import types

from audio_capture import to_wav
from gemini_responder import DEFAULT_BACKUP, DEFAULT_MODELS, QUESTION_FOCUS, GeminiResponder, language_name

LIVE_MODELS = ["gemini-3.8-live"]
LIVE_TEMPERATURE = 0.2
MIN_SPEECH_S = 0.4  # en dessous (clic, toux…) on n'envoie rien : pas de tour facturé
# Le contexte de la session (audio + texte) est refacturé à chaque tour : on le garde court.
COMPRESSION_TRIGGER = 3000
COMPRESSION_TARGET = 1200
KEEPALIVE_S = 30  # signal de maintien (Google coupe après 120 s sans rien recevoir) ; 0 = désactivé
STALE_AFTER_S = 8
# pas de réponse au bout de 8 s : on redemande (réponse normale 0,7 à 1,4 s, mais jusqu'à 5,7 s
# vu quand le serveur est chargé : un délai plus court relançait des questions juste lentes)
ANSWER_TIMEOUT_S = 8.0
REPLAY_SPEEDUP = 4     # question renvoyée à 4× le temps réel (5 s de parole -> 1,25 s)
HOLD_MAX_S = 2 * ANSWER_TIMEOUT_S + 4  # couvre aussi le renvoi de la question après 8 s
SPOKEN_IDLE_S = 1.0  # réponse dite à voix haute : finie quand la transcription n'avance plus 1 s
DEBUG = bool(os.environ.get("RH_LIVE_DEBUG"))  # journal détaillé (dépannage)


def _dbg(*a):
    if DEBUG:
        print(f"[live {time.perf_counter():9.2f}]", *a, file=sys.stderr, flush=True)  # coupure réseau plus longue : l'audio en attente est jeté au retour

STYLE_HINTS = {
    "short": "1 to 3 sentences",
    "normal": "one short paragraph (5 sentences maximum)",
    "detailed": "a complete, well-structured answer",
}

SYSTEM = """You listen to the live audio of a computer (call, meeting, job interview…). You are NOT \
a participant: never produce speech.
For each audio turn, call EXACTLY ONE function:
- afficher_reponse: when the audio contains a REAL question that expects an answer (direct \
question, or a request like "tell me about…", "explain…"). Give the question rephrased in \
{lang} and the answer, ALWAYS in {lang} (even if the question was in another language), \
{style}, accurate and clear.
- no_question: greeting, statement, rhetorical question, cut-off sentence, music, noise.
Use the earlier turns of the conversation when a question refers to them.
IMPORTANT: nobody can hear you. Speaking is useless: the ONLY way to answer is to call afficher_reponse."""

FUNCTIONS = [
    types.FunctionDeclaration(
        name="afficher_reponse",
        description="Show the answer to the question on the user's screen.",
        behavior="NON_BLOCKING",
        parameters=types.Schema(type="OBJECT", properties={
            "question": types.Schema(type="STRING", description="The question, rephrased."),
            "answer": types.Schema(type="STRING", description="The answer."),
        }, required=["question", "answer"]),
    ),
    types.FunctionDeclaration(
        name="no_question",
        description="Call when the audio contains no real question.",
        behavior="NON_BLOCKING",
    ),
]

# Mode Manual : l'utilisateur a appuyé sur Send -> il veut TOUJOURS un titre + un corps.
SYSTEM_MANUAL = """You listen to the live audio of a computer (call, meeting, job interview…). You are \
NOT a participant: never produce speech.
The user pressed "Send": they want your help with what was just said, EVEN IF there is no question.
ALWAYS call afficher_reponse exactly once, with:
- title: if a REAL question was asked, the question rephrased in {lang}; otherwise a short {lang} \
title (3 to 8 words) summarizing what was ACTUALLY said.
- body: written FOR THE USER (the person listening, e.g. the candidate). If a question was asked: the \
answer they can give. Otherwise: a short reply they could say back (e.g. to "Thanks for coming in" -> \
"Thank you for having me…"), or the key points to remember. ALWAYS in {lang} (even if the audio was \
in another language), {style}, accurate and clear.
- is_question: true ONLY if the audio contains an actual question or request; false for greetings, \
introductions and statements (e.g. "Thanks for coming in today, let's get started" -> false: title \
"Interview opening", body "Thank you for having me…").
Base everything ONLY on what was actually said: never invent or anticipate a question that was not \
asked, and never put a question of your own in the body.
LANGUAGE: title AND body MUST be in {lang}, even when the audio is in another language. Never write \
in another language.
Use the earlier turns of the conversation when relevant.
IMPORTANT: nobody can hear you. Speaking is useless: the ONLY way to answer is to call afficher_reponse."""

FUNCTIONS_MANUAL = [
    types.FunctionDeclaration(
        name="afficher_reponse",
        description="Show the title and the text on the user's screen.",
        behavior="NON_BLOCKING",
        parameters=types.Schema(type="OBJECT", properties={
            "title": types.Schema(type="STRING", description="The question rephrased, or a short title."),
            "body": types.Schema(type="STRING", description="The answer or the useful text."),
            "is_question": types.Schema(type="BOOLEAN", description="True if a real question was asked."),
        }, required=["title", "body", "is_question"]),
    ),
]

Emit = Callable[..., None]


def is_live(model: str) -> bool:
    return "-live" in (model or "") and "translate" not in model and "transcribe" not in model


def usage_dict(u) -> dict:
    """usage_metadata d'une session Live -> tokens par type (pour le calcul du coût)."""
    def by_modality(details):
        out = {}
        for d in details or []:
            key = "AUDIO" if "AUDIO" in str(d.modality).upper() else "TEXT"
            out[key] = out.get(key, 0) + (d.token_count or 0)
        return out
    pin = by_modality(u.prompt_tokens_details)
    pout = by_modality(u.response_tokens_details)
    prompt = u.prompt_token_count or 0
    resp = (u.response_token_count or 0) + (getattr(u, "thoughts_token_count", 0) or 0)
    audio_in = pin.get("AUDIO", 0)
    audio_out = pout.get("AUDIO", 0)
    return {
        "text_in": max(0, prompt - audio_in), "audio_in": audio_in,
        "out": max(0, resp - audio_out), "audio_out": audio_out,
        "cached": getattr(u, "cached_content_token_count", 0) or 0,
    }


class LiveResponder:
    """Session Live permanente dans un thread à part. Les méthodes `speech_*` sont appelées
    depuis le thread de capture audio ; les résultats repartent par `emit(kind, **data)`
    (mêmes événements que GeminiResponder : question, delta, done, none, transcript, usage, error)."""

    def __init__(self, api_key: str, model: str, emit: Emit):
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version="v1beta"))
        # Utilisé seulement si Live ne fournit pas de texte exploitable. Le chemin
        # standard sait imposer un titre, un corps et le type question/note en JSON.
        self._fallback = GeminiResponder(api_key, DEFAULT_MODELS[0], DEFAULT_BACKUP)
        self._fallback_task: asyncio.Task | None = None
        self.model = model
        self.emit = emit
        self.answer_style = "short"
        self.answer_language = "en"  # langue des réponses : "en" ou "fr" (bouton FR / EN)
        self.custom_instructions = ""
        self.context = ""
        self.manual = False  # mode manuel : la question n'est envoyée qu'au « Send »
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._out: asyncio.Queue | None = None
        self._session = None
        self._stop = False
        self._restart = False
        self._handle: str | None = None  # reprise de session (le serveur coupe ~toutes les 10 min)
        self._fresh = False  # prochaine connexion : session NEUVE (jeton de reprise ignoré)
        # tour de parole en cours (côté capture)
        self._pending: list[np.ndarray] = []
        self._opened = False
        self._t_end = 0.0
        self._heard = ""
        # tour de parole côté session : gardé pour le renvoyer si la connexion tombe en plein milieu
        self._turn_open = False          # activity_start envoyé, pas encore activity_end
        self._turn_audio: list[bytes] = []
        self._awaiting_answer = False    # activity_end envoyé, réponse pas encore reçue
        self._turn_id = 0                # numéro de la dernière question envoyée (filet de sécurité)
        self._held: list[tuple] = []     # parole retenue pendant qu'on attend une réponse
        self._spoken = ""                # réponse dite à voix haute (au lieu de la fonction)
        self._spoken_state: str | None = None  # None / "shown" (affichée) / "ignored" (« no question »)
        self._spoken_sent = 0
        self._spoken_t = 0.0
        self._spoken_last = 0.0
        self._spoken_watch = False
        self._held_since = 0.0

    # ------------------------------------------------------------ cycle de vie
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop = False
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="GeminiLive")
        self._thread.start()

    def stop(self):
        self._stop = True
        if self._loop and self._out:
            self._loop.call_soon_threadsafe(self._out.put_nowait, ("quit", None))
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None

    def reconfigure(self):
        """Contexte / instructions changés : nouvelle session (la consigne est fixée à la connexion)."""
        self._handle = None
        self._fresh = True
        self._restart = True
        if self._loop and self._out:
            self._loop.call_soon_threadsafe(self._out.put_nowait, ("restart", None))

    def set_model(self, model: str):
        if model and model != self.model:
            self.model = model
            self.reconfigure()

    # --------------------------------------------- appelé par le thread de capture
    def speech_start(self, preroll: np.ndarray):
        if self.manual and self._opened:  # manuel : la question continue après une pause
            self._send(("audio", _pcm(preroll)))
            return
        if self.manual and self._pending:
            self._pending.append(preroll)
            return
        self._pending = [preroll]
        self._opened = False

    def speech_frame(self, frame: np.ndarray):
        if self._opened:
            self._send(("audio", _pcm(frame)))
            return
        self._pending.append(frame)
        if sum(len(f) for f in self._pending) >= MIN_SPEECH_S * 16000:  # vraie parole : on ouvre le tour
            self._opened = True
            self._send(("start", None))
            self._send(("audio", _pcm(np.concatenate(self._pending))))
            self._pending = []

    def speech_end(self):
        if self.manual:
            return  # manuel : une pause ne termine pas la question, on attend « Send »
        if self._opened:
            self._send(("end", None))
        self._pending = []
        self._opened = False

    def send_now(self) -> bool:
        """« Send » : fin de la question, on demande la réponse tout de suite. False si rien entendu."""
        if not self._opened and self._pending:  # parole très courte : envoyée quand même
            self._opened = True
            self._send(("start", None))
            self._send(("audio", _pcm(np.concatenate(self._pending))))
        sent = self._opened
        if sent:
            self._send(("end", None))
        self._pending = []
        self._opened = False
        return sent

    def _send(self, item):
        if self._loop and self._out and not self._stop:
            self._loop.call_soon_threadsafe(self._out.put_nowait, item)

    # --------------------------------------------------------------- session
    def _config(self) -> types.LiveConnectConfig:
        system = (SYSTEM_MANUAL if self.manual else SYSTEM).format(
            style=STYLE_HINTS.get(self.answer_style, STYLE_HINTS["short"]),
            lang=language_name(self.answer_language))
        if self.custom_instructions.strip():
            system += "\n\nUser instructions (follow them):\n" + self.custom_instructions.strip()
        if self.context.strip():
            system += ("\n\nCONTEXT provided by the user (documents, resume, meeting topic…). "
                       "Use it whenever the question relates to it:\n<<<\n" + self.context.strip() + "\n>>>")
        system += "\n\n" + QUESTION_FOCUS
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],  # seule sortie acceptée ; le texte passe par la fonction
            system_instruction=system,
            tools=[types.Tool(function_declarations=FUNCTIONS_MANUAL if self.manual else FUNCTIONS)],
            temperature=LIVE_TEMPERATURE,
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            # la consigne (+ ton contexte/CV) est toujours gardée : la fenêtre glissante ne porte
            # que sur la conversation, d'où la taille de la consigne ajoutée aux seuils
            context_window_compression=types.ContextWindowCompressionConfig(
                trigger_tokens=len(system) // 4 + COMPRESSION_TRIGGER,
                sliding_window=types.SlidingWindow(target_tokens=len(system) // 4 + COMPRESSION_TARGET)),
            session_resumption=types.SessionResumptionConfig(handle=None if self._fresh else self._handle),
            # pas de « proactive_audio » : avec, le modèle sautait parfois une question
            # (il peut alors choisir de ne pas répondre). Ici il appelle toujours une fonction.
        )

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._out = asyncio.Queue()
        try:
            self._loop.run_until_complete(self._main())
        finally:
            # filets de sécurité encore en attente, etc. : annulés proprement avant de fermer
            pending = asyncio.all_tasks(self._loop)
            for t in pending:
                t.cancel()
            if pending:
                self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self._loop.close()
            self._loop = None
            self._out = None

    async def _main(self):
        failures = 0
        first: tuple | None = None   # élément de la file qui a déclenché la reconnexion
        idle = False                 # session fermée pour inactivité : on attend que quelqu'un parle
        connected_once = False
        offline_since: float | None = None  # début de la coupure réseau en cours
        while not self._stop:
            if idle:
                # Google ferme la session après un long silence (« client inactivity ») : rien de
                # grave. On se reconnecte seulement quand quelqu'un recommence à parler (≈ 0,7 s,
                # pendant que la personne parle encore), avec la reprise de session (contexte gardé).
                kind, data = await self._out.get()
                if kind == "quit":
                    break
                if kind == "restart":
                    continue  # la nouvelle consigne sera prise à la prochaine connexion
                first, idle = (kind, data), False
            self._restart = False
            connected = False
            try:
                async with self.client.aio.live.connect(model=self.model, config=self._config()) as session:
                    connected = True
                    self._fresh = False
                    if offline_since is not None:  # retour après une coupure réseau
                        if time.monotonic() - offline_since > STALE_AFTER_S:
                            self._drop_backlog()  # pas de réponses à des questions d'il y a longtemps
                        offline_since = None
                    failures = 0
                    self.emit("info", text=f"Live: {'re' if connected_once else ''}connected ({self.model})")
                    connected_once = True
                    self._session = session
                    try:
                        reason = await self._run_session(session, first)
                    finally:
                        self._session = None
                    first = None
                    if reason == "quit":
                        break
            except Exception as exc:
                if self._stop:
                    break
                msg = str(exc)
                if "inactivity" in msg.lower():
                    idle = True
                    self.emit("info", text="Live: idle, reconnects when someone speaks")
                    continue
                if not connected and self._handle:
                    self._handle = None  # reprise de session refusée/expirée : session neuve
                    continue
                if _is_permanent(msg):  # clé invalide, modèle inconnu… : réessayer ne sert à rien
                    self.emit("error", msg=f"Live: {msg[:160]}")
                    self.emit("error", msg="Live stopped: check your API key or choose another model.")
                    break
                # coupure réseau / serveur : on réessaie SANS s'arrêter, jusqu'au retour de la connexion
                failures += 1
                if offline_since is None:
                    offline_since = time.monotonic()
                if failures == 3:
                    self.emit("error", msg=f"Live: connection lost ({msg[:80]}). Retrying until it's back…")
                else:
                    self.emit("info", text=f"Live: reconnecting… ({failures})")
                await asyncio.sleep(min(10, failures))

    def _drop_backlog(self):
        """Après une longue coupure : on jette l'audio en attente (questions trop anciennes)."""
        keep = []
        while not self._out.empty():
            item = self._out.get_nowait()
            if item[0] in ("quit", "restart"):
                keep.append(item)
        for item in keep:
            self._out.put_nowait(item)
        self._turn_open, self._awaiting_answer, self._turn_audio = False, False, []
        self._held = []
        self.emit("busy_live", active=False)

    async def _keepalive(self, session):
        """Google ferme une session Live après 2 min sans rien recevoir. Un petit signal « pas
        d'audio pour l'instant » toutes les 30 s la garde ouverte (mesuré le 25/11/2026 : session
        toujours ouverte après 6 min, 0 token facturé ; sans signal elle ferme à 121 s)."""
        while True:
            await asyncio.sleep(KEEPALIVE_S)
            # jamais au milieu d'une question, ni pendant qu'on attend sa réponse
            if not self._turn_open and not self._awaiting_answer:
                await session.send_realtime_input(audio_stream_end=True)

    async def _run_session(self, session, first) -> str:
        """Fait tourner une session jusqu'à sa fin. Retourne "quit", "restart" ou "go_away"."""
        await self._replay(session)
        recv = asyncio.create_task(self._receive(session))
        send = asyncio.create_task(self._sender(session, first))
        tasks = {recv, send}
        if KEEPALIVE_S:
            tasks.add(asyncio.create_task(self._keepalive(session)))
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for t in done:
            if t.exception():
                raise t.exception()
        return next(iter(done)).result() or "go_away"

    async def _replay(self, session):
        """Nouvelle session alors qu'une question était en cours (ou sans réponse) : on la renvoie."""
        if not (self._turn_open or self._awaiting_answer) or not self._turn_audio:
            return
        _dbg(f"renvoi de la question ({len(self._turn_audio)} morceaux)")
        await session.send_realtime_input(activity_start=types.ActivityStart())
        for chunk in self._turn_audio:
            await session.send_realtime_input(audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000"))
            # rythme 4× le temps réel : envoyé d'un bloc, l'audio n'était parfois pas encore
            # « écouté » au moment de la fin de tour (le modèle répondait alors no_question)
            await asyncio.sleep(len(chunk) / 32000 / REPLAY_SPEEDUP)
        if self._awaiting_answer:
            await asyncio.sleep(0.25)
            await session.send_realtime_input(activity_end=types.ActivityEnd())
            # Dernier essai Live : sans réponse, le chemin standard prendra le relais.
            asyncio.create_task(self._watch_answer(session, self._turn_id, final=True))

    async def _sender(self, session, first=None) -> str:
        while True:
            recovering = self._fallback_task and not self._fallback_task.done()
            # la question précédente a sa réponse (ou on a trop attendu) : on envoie la suite retenue
            if self._held and (not self._awaiting_answer or
                               (not recovering and time.monotonic() - self._held_since > HOLD_MAX_S)):
                await self._flush_held(session)
                continue
            if first is not None:
                (kind, data), first = first, None
            else:
                timeout = (max(0.05, HOLD_MAX_S - (time.monotonic() - self._held_since))
                           if self._held and not recovering else None)
                try:
                    kind, data = await asyncio.wait_for(self._out.get(), timeout)
                except asyncio.TimeoutError:
                    continue
            if kind in ("quit", "restart"):
                return kind
            if kind == "wake":
                continue
            # Une nouvelle prise de parole pendant qu'on attend une réponse INTERROMPT le modèle :
            # la réponse est perdue (et « Analyzing… » restait bloqué). On la retient donc le temps
            # que la réponse arrive (≈ 1 s), puis on l'envoie en accéléré (_flush_held).
            if self._held or (kind in ("start", "audio") and self._awaiting_answer):
                if not self._held:
                    self._held_since = time.monotonic()
                    _dbg("parole retenue : on attend la réponse en cours")
                self._held.append((kind, data))
                continue
            await self._send_item(session, kind, data)

    async def _flush_held(self, session):
        if self._awaiting_answer:  # trop attendu : la question précédente est abandonnée
            self._awaiting_answer = False
            self.emit("busy_live", active=False)
            self.emit("info", text="Live: no answer for the previous question")
        held, self._held = self._held, []
        _dbg(f"envoi de la parole retenue ({len(held)} éléments)")
        for index, (kind, data) in enumerate(held):
            if kind == "end":
                await asyncio.sleep(0.25)  # laisse le modèle finir d'écouter avant la fin de tour
            await self._send_item(session, kind, data)
            if kind == "audio":  # 4× le temps réel (d'un bloc, l'audio n'est pas toujours « écouté »)
                await asyncio.sleep(len(data) / 32000 / REPLAY_SPEEDUP)
            if kind == "end":
                # Plusieurs Send rapprochés : attendre cette réponse avant le tour suivant.
                self._held = held[index + 1:]
                self._held_since = time.monotonic()
                break

    async def _send_item(self, session, kind, data):
        if kind == "start":
            self._heard = ""
            self._turn_open, self._awaiting_answer, self._turn_audio = True, False, []
            _dbg("-> activity_start")
            await session.send_realtime_input(activity_start=types.ActivityStart())
        elif kind == "audio":
            if not self._turn_open:  # session reprise en cours de tour : on rouvre le tour
                self._turn_open, self._turn_audio = True, []
                await session.send_realtime_input(activity_start=types.ActivityStart())
            self._turn_audio.append(data)
            await session.send_realtime_input(audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000"))
        elif kind == "end":
            if not self._turn_open:
                return
            _dbg(f"-> activity_end ({len(self._turn_audio)} morceaux audio)")
            await session.send_realtime_input(activity_end=types.ActivityEnd())
            self._turn_open, self._awaiting_answer = False, True
            self._spoken, self._spoken_state, self._spoken_sent = "", None, 0
            self._t_end = time.perf_counter()
            self._turn_id += 1
            self.emit("busy_live", active=True)
            asyncio.create_task(self._watch_answer(session, self._turn_id))

    async def _watch_answer(self, session, turn_id: int, final: bool = False):
        """Filet de sécurité : rarement, le serveur ne répond pas à une question (vu le 25/11/2026,
        et la session restait ensuite muette). Pas de réponse au bout de 8 s : nouvelle session,
        la question y est renvoyée (_replay). Redemander dans la MÊME session ne marche pas : si le
        modèle avait en fait répondu, il considère la question comme déjà traitée.
        `final` : c'était déjà le renvoi -> secours standard au lieu de recommencer."""
        await asyncio.sleep(ANSWER_TIMEOUT_S)
        if session is not self._session:
            return  # une ancienne connexion ne peut pas relancer une question déjà rejouée
        if self._fallback_task and not self._fallback_task.done():
            return
        if final:
            if turn_id == self._turn_id and self._awaiting_answer and not self._turn_open:
                self._start_fallback("Live retry timed out")
            return
        if (turn_id == self._turn_id and self._awaiting_answer and not self._turn_open and self._turn_audio
                and self._spoken_state is None):
            _dbg("pas de réponse : nouvelle session")
            self.emit("info", text="Live: no answer, retrying in a new session…")
            # session neuve, même si le serveur envoie entre-temps un nouveau jeton de reprise
            # (reprendre l'ancienne session = le modèle croit avoir déjà répondu)
            self._fresh = True
            if self._out:
                self._out.put_nowait(("restart", None))

    async def _receive(self, session) -> str:
        while True:
            async for msg in session.receive():
                if DEBUG:
                    sc_ = msg.server_content
                    _dbg("<-", ", ".join(x for x in (
                        msg.tool_call and "tool_call " + ",".join(f.name for f in msg.tool_call.function_calls or []),
                        sc_ and sc_.turn_complete and "turn_complete",
                        sc_ and sc_.interrupted and "INTERRUPTED",
                        sc_ and sc_.model_turn and f"model_turn({len(sc_.model_turn.parts or [])} parts)",
                        sc_ and sc_.input_transcription and "heard",
                        msg.usage_metadata and f"usage {msg.usage_metadata.prompt_token_count}",
                        msg.go_away is not None and "GO_AWAY",
                        msg.tool_call_cancellation and "TOOL_CALL_CANCELLED",
                    ) if x) or "(autre)")
                if msg.session_resumption_update and msg.session_resumption_update.new_handle:
                    self._handle = msg.session_resumption_update.new_handle
                if msg.go_away is not None:
                    return "go_away"  # le serveur va couper : reconnexion tout de suite (reprise de session)
                sc = msg.server_content
                if sc and sc.input_transcription and sc.input_transcription.text:
                    self._heard += sc.input_transcription.text
                if sc and sc.output_transcription and sc.output_transcription.text:
                    self._on_speech(sc.output_transcription.text)
                if msg.usage_metadata:
                    self.emit("usage", items=[(self.model, usage_dict(msg.usage_metadata))])
                if msg.tool_call:
                    for fc in msg.tool_call.function_calls or []:
                        await self._on_call(session, fc)
                if sc and sc.turn_complete:
                    self._on_turn_complete()

    def _on_speech(self, text: str):
        """Le modèle répond à voix haute au lieu d'appeler afficher_reponse (rare, vu le 25/11/2026
        sur « What does the word weakness mean? ») : on affiche la transcription de ce qu'il dit."""
        if not self._awaiting_answer or self._spoken_state == "ignored":
            return
        self._spoken += text
        self._spoken_last = time.perf_counter()
        if not self._spoken_watch:
            # Google n'envoie la « fin de tour » que plusieurs secondes après (le temps de « jouer »
            # l'audio) : on considère la réponse finie quand la transcription n'avance plus.
            self._spoken_watch = True
            asyncio.get_running_loop().create_task(self._spoken_idle_watch(self._turn_id))
        if not self.manual:
            self._show_spoken()

    def _show_spoken(self, final: bool = False):
        if self._spoken_state is None:
            head = self._spoken.strip()
            if not head or (not final and len(head) < 25 and not head.endswith((".", "?", "!"))):
                return  # on attend quelques mots pour savoir ce que c'est
            if not self.manual and _says_no_question(head):
                self._spoken_state = "ignored"
                return
            self._spoken_state, self._spoken_t = "shown", time.perf_counter()
            _dbg("réponse dite à voix haute : affichée depuis la transcription")
            if self._heard.strip():
                self.emit("transcript", text=self._heard.strip())
            self.emit("question", text=self._heard.strip() or "(question)")
            self.emit("delta", text=head)
            self._spoken_sent = len(self._spoken)
        elif self._spoken_state == "shown" and len(self._spoken) > self._spoken_sent:
            self.emit("delta", text=self._spoken[self._spoken_sent:])
            self._spoken_sent = len(self._spoken)

    async def _spoken_idle_watch(self, turn_id: int):
        while turn_id == self._turn_id and self._awaiting_answer:
            await asyncio.sleep(0.25)
            if time.perf_counter() - self._spoken_last > SPOKEN_IDLE_S:
                if turn_id == self._turn_id:
                    self._on_turn_complete()
                break
        self._spoken_watch = False

    def _on_turn_complete(self):
        """Fin de la réponse (fin de tour, ou transcription qui n'avance plus). Si elle était à
        voix haute (pas d'appel de fonction), elle se termine ici : la parole retenue repart."""
        if not self._awaiting_answer:
            return  # réponse par fonction déjà traitée
        spoken = self._spoken.strip()
        if self.manual or not spoken:
            self._start_fallback("Live answered with speech only" if spoken
                                 else "Live ended without an answer")
            return
        self._show_spoken(final=True)
        if self._spoken_state == "shown":
            first = self._spoken_t - self._t_end if self._t_end else 0.0
            self.emit("done", first_s=first, total_s=time.perf_counter() - self._t_end, model=self.model)
        else:
            self.emit("none")
        self._finish_answer()

    def _finish_answer(self):
        self._awaiting_answer = False
        if not self._turn_open:
            self._turn_audio = []
        self.emit("busy_live", active=False)
        if self._held and self._out:
            self._out.put_nowait(("wake", None))

    def _start_fallback(self, reason: str):
        if not self._awaiting_answer or (self._fallback_task and not self._fallback_task.done()):
            return
        self._fallback_task = asyncio.create_task(self._recover_answer(self._turn_id, reason))

    async def _recover_answer(self, turn_id: int, reason: str):
        """Récupère le même audio si Live a parlé, omis le titre ou n'a rien renvoyé."""
        if not self._awaiting_answer or turn_id != self._turn_id:
            return
        self.emit("info", text=f"{reason}. Recovering with Flash Lite…")
        manual = self.manual
        audio = b"".join(self._turn_audio)
        heard = self._heard.strip()
        self._fallback.answer_style = self.answer_style
        self._fallback.answer_language = self.answer_language
        self._fallback.custom_instructions = self.custom_instructions
        self._fallback.context = self.context

        def emit(kind, **data):
            if not self._stop and turn_id == self._turn_id and self._awaiting_answer:
                if kind == "done":
                    data["fallback_reason"] = reason
                self.emit(kind, **data)

        try:
            if not audio:
                emit("error", msg="Live: no recorded audio to recover. Please press Send after speaking.")
                return
            samples = np.frombuffer(audio, dtype="<i2").astype(np.float32) / 32768.0
            await asyncio.to_thread(self._fallback.process, to_wav(samples), emit,
                                    t_ref=self._t_end, manual=manual)
        except Exception as exc:
            emit("error", msg=f"Live recovery: {type(exc).__name__}: {str(exc)[:160]}")
        finally:
            if heard:
                self._fallback._remember(heard)
            if turn_id == self._turn_id and not self._stop:
                # Une réponse Live tardive ne doit pas se mélanger à la question suivante.
                self._fresh = True
                if self._out:
                    self._out.put_nowait(("restart", None))
                self._finish_answer()

    async def _on_call(self, session, fc):
        lat = time.perf_counter() - self._t_end if self._t_end else 0.0
        args = dict(fc.args or {})
        title = args.get("title") if self.manual else args.get("question")
        body = args.get("body") if self.manual else args.get("answer")
        valid = (fc.name == "afficher_reponse" and isinstance(title, str) and title.strip()
                 and isinstance(body, str) and body.strip()
                 and (not self.manual or isinstance(args.get("is_question"), bool)))
        recovering = self._fallback_task and not self._fallback_task.done()
        result = "ignored"
        if self._awaiting_answer and not recovering:
            if self._spoken_state == "shown":
                self._on_turn_complete()  # termine la réponse déjà visible, sans doublon
                result = "shown"
            elif valid:
                if self._heard.strip():
                    self.emit("transcript", text=self._heard.strip())
                    self._fallback._remember(self._heard)
                kind = "note" if args.get("is_question") is False else "question"
                self.emit("question", text=title.strip(), qtype=kind)
                self.emit("delta", text=body.strip())
                self.emit("done", first_s=lat, total_s=lat, model=self.model)
                self._finish_answer()
                result = "shown"
            elif fc.name == "no_question" and not self.manual:
                if self._heard.strip():
                    self.emit("transcript", text=self._heard.strip())
                    self._fallback._remember(self._heard)
                self.emit("none")
                self._finish_answer()
                result = "no_question"
            else:
                reason = ("Live marked the clip as no question" if fc.name == "no_question"
                          else "Live returned an invalid answer format")
                self._start_fallback(reason)
                result = "recovering"
        # réponse « silencieuse » : le modèle n'enchaîne pas sur un nouveau tour (pas de refacturation)
        await session.send_tool_response(function_responses=[types.FunctionResponse(
            id=fc.id, name=fc.name, response={"result": result}, scheduling="SILENT")])


def _says_no_question(text: str) -> bool:
    """Le modèle a dit à voix haute qu'il n'y avait pas de question (à ne pas afficher)."""
    t = text.lower()
    return any(k in t for k in ("no question", "not a question", "do not respond", "don't respond",
                                "<!--", "no_question", "aucune", "nothing to answer"))


def _is_permanent(msg: str) -> bool:
    """Erreur qui ne se réglera pas en réessayant (sinon : coupure réseau, serveur surchargé…)."""
    m = msg.lower()
    return any(k in m for k in ("api key", "api_key", "not found", "permission", "unauthenticated",
                                "invalid argument", "1007"))


def _pcm(samples: np.ndarray) -> bytes:
    return (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
