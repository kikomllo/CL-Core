# --- IMPORTS ---
import sys
import asyncio
import os
import json
import logging
import time
import datetime
import collections
import random
import re
import shutil
import aiomqtt
from typing import Dict, List, Tuple, Any, Optional

# --- CUSTOM MODULES ---
from utils.clConfigLoader import ConfigLoader
from nlp.clIntentEngine import IntentEngine
from nlp.clSLM import SLMInferenceEngine, ReplySLMEngine
from utils.clActionRouter import ActionRouter
from utils.clLatency import LatencyTrace
from utils.clConfirm import is_affirmative, is_shutdown_request, is_restart_request
from utils.clWindowNames import window_key

# Powering the computer off by voice: an exact phrase, a spoken yes, then a delay in which "cancel" still stops it (see utils/clConfirm.py).
POWEROFF_CONFIRM_S = 20          # how long the question waits for its answer (it includes the time the question takes to be spoken)
CHAT_BOOT_WAIT_S = 20            # a voice question to Claude while the chat service is down: how long to wait for it to come back up before saying so
POWEROFF_DELAY_S = 20            # after the yes: the computer shuts down this many seconds later unless the user says cancel / stop

# --- LOGGING SETUP ---
import sys, os
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..' if 'src' in __file__ else 'src'))
from utils.clLogging import setup_logging
setup_logging('DAEMON')

if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


class CentralDaemon:
    """MQTT Orchestrator with Dialogue State Memory & Hybrid Cognitive Routing."""

    def __init__(self):
        self.loader = ConfigLoader()
        self.action_router = ActionRouter()

        intents_data = self.loader.load_and_validate("intents.json", "intents_schema.json")
        core_data = self.loader.load_json("core.json")
        responses_data = self.loader.load_json("responses.json")
        self.responses_data = responses_data

        nlp_rules = core_data.get("nlp_rules", {})
        word_to_number = nlp_rules.get("word_to_number", {})
        abort_keywords = nlp_rules.get("abort_keywords", ["abort", "cancel", "nevermind", "stop"])
        decline_keywords = nlp_rules.get("decline_keywords", ["no thanks", "no thank you", "nothing else", "that's all", "nope"])
        self.compound_keywords = nlp_rules.get("compound_keywords", ["and", "also", "then", "plus"])
        self.correction_keywords = nlp_rules.get("correction_keywords", ["scratch that", "actually", "instead", "no wait", "never mind that"])

        self.stt_corrections = nlp_rules.get("stt_corrections", {})

        self._error_spoken_at = 0.0                      # monotonic time an actuator error was last spoken (see _speak_natural_reply)

        # --- UNIFIED STATE MACHINE & DIALOGUE MEMORY ---
        self.active_context = {
            "type": None, 
            "expires_at": 0.0
        }
        self._poweroff_authorised = False                    # set only by the spoken yes below, consumed by the dispatcher: nothing else may send terminal.shutdown
        self.dialogue_history = collections.deque(maxlen=6)  # Last 3 conversation turns (user + assistant)
        self.last_interaction_time = 0.0

        self.tts_state: str = "idle"
        self.tts_audio_ready: bool = False   # TTS has audio to play now (not merely "working on it"): only then is the music ducked
        self.mic_state: str = "idle"
        self._trace: Optional[LatencyTrace] = None  # current voice command's latency stamps
        self._partial: Optional[Tuple[str, float]] = None  # a command that stopped mid-phrase, waiting for the rest
        self._joined_partial: bool = False                 # the last utterance was joined onto a held fragment
        self._light_asks: Tuple[int, float] = (0, 0.0)     # (times in a row we asked "which light?", when last)
        self.is_ducked: bool = False
        self.attention_mode: bool = False
        self.pending_mic_request: bool = False
        self.is_spotify_playing: bool = False
        self.current_track: str = "None"
        self.last_light_target: str = "all"
        # Unknown until the first jarvis/sys/light_status arrives -- default to
        # "on" so the lights-off suggestion can't fire on a false assumption.
        self.any_light_on: bool = True
        self.plug_names: set = set()                          # lower-case names of the smart plugs, from light_status (their replies are not about lights)

        # --- DYNAMIC PROACTIVE FOLLOW-UPS ---
        # Per-candidate-id cooldown: candidate_id -> unix timestamp before which
        # it's ineligible again. Set short on any ask, escalated long on decline.
        self.suggestion_cooldowns: Dict[str, float] = {}
        self.pending_suggestion: Optional[str] = None

        conversational_data = responses_data.get("conversational", {})
        self.nlp = IntentEngine(intents_data, word_to_number, abort_keywords, conversational_data, decline_keywords)

        # Initialize SLM Cognitive Engine
        self.slm = SLMInferenceEngine(core_data)
        # Initialize the small dedicated personality/reply engine
        self.reply_slm = ReplySLMEngine(core_data)

        self.intents_file_path = os.path.join(self.loader.config_dir, "intents.json")
        self.last_intents_mtime = os.stat(self.intents_file_path).st_mtime if os.path.exists(self.intents_file_path) else 0

        self.responses_file_path = os.path.join(self.loader.config_dir, "responses.json")
        self.last_responses_mtime = os.stat(self.responses_file_path).st_mtime if os.path.exists(self.responses_file_path) else 0

        self.chat_online = False                            # jarvis/claude/chat/online (retained): the Claude chat service answers the voice questions
        self.chat_online_event = asyncio.Event()
        self._chat_boot_task: Optional[asyncio.Task] = None
        self.followups_enabled = core_data.get("settings", {}).get("enable_followup", True)
        self.silent_mode = core_data.get("settings", {}).get("silent_mode", False)
        self.capture_stt_training_data = core_data.get("settings", {}).get("debug_flags", {}).get("capture_stt_training_data", False)

        fu_cfg = core_data.get("settings", {}).get("followup_settings", {})
        self.followup_cooldown_asked_s = float(fu_cfg.get("cooldown_asked_minutes", 15)) * 60
        self.followup_cooldown_declined_s = float(fu_cfg.get("cooldown_declined_minutes", 60)) * 60
        self.followup_evening_start_hour = int(fu_cfg.get("evening_start_hour", 19))
        self.followup_evening_end_hour = int(fu_cfg.get("evening_end_hour", 7))
        default_candidates = {
            "generic": {"weight": 3, "fire_probability": 0.45},
            "lights_off_evening": {"weight": 2, "fire_probability": 0.40},
            "music_paused": {"weight": 1, "fire_probability": 0.20},
        }
        self.followup_candidates_cfg = fu_cfg.get("candidates", default_candidates)

    # -------------------------------------------------------------------------
    # STATE & TELEMETRY HELPERS
    # -------------------------------------------------------------------------
    def _get_system_snapshot(self) -> str:
        """Compiles real-time environment telemetry for the SLM context."""
        media = f"Playing '{self.current_track}'" if self.is_spotify_playing else "Paused/Idle"
        ctx = self.active_context.get("type") or "None"
        return f"Spotify: {media} | ActiveContext: {ctx} | LastTargetLight: {self.last_light_target}"

    def _capture_stt_training_example(self, user_text: str, actions: List[Dict[str, Any]], audio_path: str) -> None:
        """Saves a (transcription -> action) pair, matching synthetic_lora_dataset.jsonl's shape."""
        try:
            capture_dir = os.path.abspath(os.path.join(self.loader.config_dir, "..", "data", "training_capture", "stt_action"))
            os.makedirs(capture_dir, exist_ok=True)

            example_id = f"stt_action_{int(time.time() * 1000)}"
            if os.path.exists(audio_path):
                shutil.copy2(audio_path, os.path.join(capture_dir, f"{example_id}.wav"))

            record = {
                "messages": [
                    {"role": "system", "content": f"[STATE]: {self._get_system_snapshot()}"},
                    {"role": "user", "content": user_text},
                    {"role": "assistant", "content": json.dumps({"actions": actions})}
                ],
                "audio_file": f"{example_id}.wav"
            }
            with open(os.path.join(capture_dir, "captured.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except Exception as e:
            logging.warning(f"[TRAINING CAPTURE] Failed to save STT/action example: {e}")

    def _is_evening_hour(self) -> bool:
        hour = datetime.datetime.now().hour
        start, end = self.followup_evening_start_hour, self.followup_evening_end_hour
        if start <= end:
            return start <= hour < end
        return hour >= start or hour < end

    def _set_chat_online(self, online: bool) -> None:
        self.chat_online = online
        if online:
            self.chat_online_event.set()
        else:
            self.chat_online_event.clear()

    def _start_chat_then_ask(self, client, topic: str, payload: Dict[str, Any]) -> None:
        """The chat service is down while a voice question for Claude arrives: ask the supervisor to start it and hold the question
        until it says it is online. Several questions in a row share one start. Only a chat that does not come up gets the
        "offline" answer."""
        asyncio.create_task(self._ask_claude_when_online(client, topic, payload))

    async def _ask_claude_when_online(self, client, topic: str, payload: Dict[str, Any]) -> None:
        if self._chat_boot_task is None or self._chat_boot_task.done():
            logging.info("[DAEMON] The Claude chat is offline; asking the supervisor to start it.")
            await client.publish("jarvis/sys/manager", json.dumps({"action": "restart_module", "target": "claude chat"}))
            self._chat_boot_task = asyncio.ensure_future(self._wait_for_chat())
        if await self._chat_boot_task:
            await client.publish(topic, json.dumps(payload))
        else:
            logging.warning(f"[DAEMON] The Claude chat did not come up within {CHAT_BOOT_WAIT_S}s.")
            await client.publish("jarvis/sys/speak", json.dumps({"text": "Claude chat is offline."}))

    async def _wait_for_chat(self) -> bool:
        try:
            await asyncio.wait_for(self.chat_online_event.wait(), CHAT_BOOT_WAIT_S)
            return True
        except asyncio.TimeoutError:
            return False

    def _roll_followup(self, action_id: str, action: str) -> Tuple[bool, Optional[str]]:
        """Decides whether -- and what -- to proactively ask after a dispatched
        action, replacing the old always-on 'anything else' with two
        independent rolls: which eligible candidate gets considered, then
        whether it actually fires. Both capped low so this never feels
        scripted or repeats a just-declined suggestion too soon."""
        if not self.followups_enabled or self.silent_mode:
            return False, None

        # Discovery scans are already a lengthy, TTS-heavy interaction --
        # suppress the whole mechanism rather than piling more speech onto it.
        if action_id == "system.discovery" and action == "discover":
            return False, None

        now = time.time()
        # is_light_on_action guards against jarvis/sys/light_status lagging the
        # dispatch -- without it, a light just turned on could still look off
        # here, making the suggestion look like it ignored what just happened.
        # is_light_off_action is a different guard: turning a light off was
        # the user's explicit choice, so immediately asking "want it back on?"
        # contradicts what they just asked for, regardless of any lag.
        is_light_on_action = (action_id == "light.set" and action == "on")
        is_light_off_action = (action_id == "light.set" and action == "off")
        is_media_play_action = (action_id == "spotify.control" and action == "play")

        candidates = []
        if now >= self.suggestion_cooldowns.get("generic", 0):
            candidates.append("generic")
        if (not self.any_light_on and not is_light_on_action and not is_light_off_action
                and self._is_evening_hour()
                and now >= self.suggestion_cooldowns.get("lights_off_evening", 0)):
            candidates.append("lights_off_evening")
        if (not self.is_spotify_playing and not is_media_play_action
                and now >= self.suggestion_cooldowns.get("music_paused", 0)):
            candidates.append("music_paused")

        if not candidates:
            return False, None

        weights = [self.followup_candidates_cfg.get(c, {}).get("weight", 1) for c in candidates]
        chosen = random.choices(candidates, weights=weights, k=1)[0]

        fire_probability = self.followup_candidates_cfg.get(chosen, {}).get("fire_probability", 0.0)
        if random.random() >= fire_probability:
            return False, None

        # Read live (not cached at init) so responses.json's hot-reload picks
        # up phrase edits without a restart, same as every other phrase pool.
        phrase_pool = self.responses_data.get("followup_suggestions", {}).get(chosen, [])
        if not phrase_pool:
            logging.warning(f"[DAEMON] No phrases configured for follow-up candidate '{chosen}' in responses.json.")
            return False, None

        self.suggestion_cooldowns[chosen] = now + self.followup_cooldown_asked_s
        self.pending_suggestion = chosen
        return True, random.choice(phrase_pool)

    def _update_dialogue_history(self, role: str, content: str) -> None:
        now = time.time()
        # Invalidate stale conversation history older than 60 seconds
        if now - self.last_interaction_time > 60.0:
            self.dialogue_history.clear()
        self.dialogue_history.append({"role": role, "content": content})
        self.last_interaction_time = now

    async def _speak_natural_reply(
        self, client: aiomqtt.Client, action_id: str, args: Dict[str, Any],
        user_text: str, should_followup: bool, suggestion_text: Optional[str],
        fallback_payload: Dict[str, Any]
    ) -> None:
        """Generates a spoken confirmation via the reply SLM, decoupled from
        action dispatch -- the MQTT action has already been published before
        this runs as a background task, so a slow reply never delays the
        actual effect. Falls back to the static tts_request template if the
        reply model is disabled, times out, or returns nothing.

        The daemon (via _roll_followup) now fully owns whether/what to ask as
        a follow-up, so the model is always asked for just the base
        confirmation and the chosen suggestion_text is appended afterward."""
        trace = self._trace
        reply_text = None
        started = time.monotonic()
        if self.reply_slm.enabled:
            try:
                reply_text = await asyncio.wait_for(
                    self.reply_slm.generate_reply_async(action_id, args, user_text),
                    timeout=4.0
                )
            except asyncio.TimeoutError:
                logging.warning("[DAEMON] Reply generation timed out; falling back to template.")
            except Exception as e:
                logging.error(f"[DAEMON] Reply generation failed: {e}")

        if trace:
            trace.mark("t_reply_ready")

        if self._error_spoken_at >= started:
            return                                           # the actuator already said it failed: an optimistic "done" now would contradict it

        if reply_text:
            final_reply = f"{reply_text} {suggestion_text}" if suggestion_text else reply_text
            await client.publish("jarvis/sys/speak", json.dumps({
                "text": final_reply,
                "request_reply": should_followup
            }))
            self._update_dialogue_history("assistant", final_reply)
        else:
            if fallback_payload.get("followup_text"):
                # A template reply carrying a follow-up question: reopen the mic once it has been spoken
                # (the speak handler does this for request_reply; this path bypasses it).
                self.pending_mic_request = True
            await client.publish("jarvis/sys/tts_request", json.dumps(fallback_payload))

    def _is_complex_request(self, text: str, original_transcript: str) -> bool:
        """Evaluates sentence structure rather than relying on hardcoded dictionaries."""
        # 1. Hesitation / multi-clause check. Whisper ends nearly every transcript with a period
        # ("play music.") and often adds one comma at a natural pause ("play my playlist, x."), so
        # those alone say nothing -- treating them as "complex" sent almost every command down the
        # ~1s SLM path. What does signal a stumble or a compound/corrective request is an ellipsis,
        # a second sentence, several clauses, or a correction word.
        spoken = original_transcript.strip().rstrip(".!? ")
        if "..." in spoken or re.search(r"[.!?]\s", spoken) or spoken.count(",") >= 2:
            return True
        if re.search(r"\b(actually|instead|rather|i mean|scratch that|no wait|wait no)\b", text):
            return True

        # 2. Length check (Simple commands rarely exceed 6-7 words)
        words = text.split()
        if len(words) > 8:
            return True
            
        # 3. Action density check (If it contains multiple distinct triggers)
        action_verbs = {"turn", "switch", "play", "pause", "set", "remind", "create", "stop"}
        found_verbs = [w for w in words if w in action_verbs]
        if len(found_verbs) > 1:
            return True
            
        return False

    @staticmethod
    def _resolve_window_target(command: Dict[str, Any], action_id: str) -> Tuple[Dict[str, Any], str]:
        """"open / close <name>" is one intent for two things: a window of the dashboard (the name is turned into its key) or, when the name is none, an app on
        the computer (`terminal.open` / `terminal.close`, which looks it up in system.json)."""
        if action_id not in ("ui.show", "ui.hide"):
            return command, action_id
        name = str(command.get("window") or command.get("target") or "")
        key = window_key(name)
        if key:
            return {**{k: v for k, v in command.items() if k != "target"}, "window": key}, action_id
        app_id = "terminal.open" if action_id == "ui.show" else "terminal.close"
        return {**{k: v for k, v in command.items() if k not in ("window", "target")}, "target": name.strip()}, app_id

    def _targets_plug(self, action_id: str, payload: Dict[str, Any]) -> bool:
        """Is this light.set aimed at a device whose `kind` is plug (from light_status; the name means nothing, the user chose it)?"""
        target = str(payload.get("light_target") or "").lower()
        return action_id == "light.set" and bool(target) and target in self.plug_names and payload.get("action") in ("on", "off", "toggle")

    def _plug_reply_command(self, action_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """A light.set to a plug: its template reply is "<name> off", not "Lights off" (the key becomes plug_off / plug_on / plug_toggle)."""
        return {**payload, "action": f"plug_{payload['action']}"} if self._targets_plug(action_id, payload) else payload

    def _authorise_dispatch(self, action_id: str) -> bool:
        """The one gate before an action is sent: a shutdown goes out only with the authorisation the spoken yes set (once), whatever else produced it."""
        if action_id not in ("terminal.shutdown", "terminal.restart"):
            return True
        if not self._poweroff_authorised:
            logging.error(f"[POWER] Refused a {action_id.split('.')[1]} that was not confirmed by voice.")
            return False
        self._poweroff_authorised = False
        return True

    def _optimize_intent_queue(self, intents: List[Tuple[Dict[str, Any], str]]) -> List[Tuple[Dict[str, Any], str]]:
        """
        INTENT SHADOWING: Resolves temporal conflicts (self-corrections) 
        by accumulating unique attributes and overwriting conflicting ones.
        """
        optimized_map = {}
        for command, target_topic in intents:
            if target_topic in optimized_map:
                optimized_map[target_topic].update(command)
            else:
                optimized_map[target_topic] = command.copy()
            
        return [(cmd, topic) for topic, cmd in optimized_map.items()]

    def sanitize_transcription(self, text: str) -> str:
        """
        MIDDLEWARE: Intercepts known STT phonetic hallucinations and corrects them
        using exact core.json mappings and rapidfuzz phonetic matching before intent processing.
        """
        cleaned_text = text.lower().strip()
        from rapidfuzz import fuzz

        # 1. Configured dictionary replacements
        for hallucination, correction in self.stt_corrections.items():
            if hallucination in cleaned_text:
                cleaned_text = re.sub(rf'\b{re.escape(hallucination)}\b', correction, cleaned_text, flags=re.IGNORECASE)
                logging.info(f"[STT INTERCEPTOR] Replaced hallucination '{hallucination}' -> '{correction}'")

        # 2. Phonetic fuzzy replacement for wake words: the name only counts at the start, after at most
        # a couple of greeting/hesitation words ("hey", "no", "um"), so a command's own words are safe.
        words = cleaned_text.split()
        for i, w in enumerate(words[:3]):
            clean_w = re.sub(r'[^\w]', '', w)
            if self._is_wake_token(clean_w):
                words[i] = w.replace(clean_w, "jarvis")
                break
            if clean_w not in self._WAKE_PREFIXES:
                break

        return self._collapse_repeat(" ".join(words))

    # What Whisper turns "Hey" into before the name ("No Jarvis", "New Jarvis"), plus hesitations.
    _WAKE_PREFIXES = ("hey", "hi", "ok", "okay", "a", "uh", "ha", "eh", "oh", "yo", "hay", "no", "new", "now", "so", "um", "well")
    # Prefixes that, with nothing after the name, are really a decline ("No, Jarvis.") rather than a wake word.
    _DECLINE_PREFIXES = ("no", "new", "now")

    @staticmethod
    def _is_wake_token(word: str) -> bool:
        """True if `word` is Whisper's rendering of 'jarvis': close in spelling (ratio >= 75), the same
        metaphone, or the same consonants give or take one ('tervis', 'hrvs', 'jarvs') ending in s."""
        from rapidfuzz import fuzz
        import jellyfish
        if len(word) < 4:
            return False
        if word == "jarvis" or fuzz.ratio(word, "jarvis") >= 75:
            return True
        if jellyfish.metaphone(word) == jellyfish.metaphone("jarvis"):
            return True
        # The loose consonant match also needs a first sound Whisper confuses with "j" (t/h/g/d/c/y/j) so an
        # ordinary word with the same consonants ("nervous", "serves") is never mistaken for the name.
        skeleton = re.sub(r'[aeiouy]', '', word)
        return (word[0] in "jhtgdcy" and word.endswith(("s", "z")) and len(skeleton) >= 3
                and jellyfish.levenshtein_distance(skeleton, "jrvs") <= 1)

    @staticmethod
    def _collapse_repeat(text: str) -> str:
        """The mic sometimes catches a command twice around the wake word ('turn the light on hey jarvis
        turn the light on') or stutters it ('X X'); keep one copy. Only a near-exact repeat is collapsed."""
        from rapidfuzz import fuzz
        norm = lambda s: re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', s.lower())).strip()
        wake_head = r'^(?:(?:hey|hi|ok|okay)[.,!?\s]+)?jarvis\b[.,!?]*\s*'
        for m in re.finditer(r'\s(?:(?:hey|hi|ok|okay)[.,!?\s]+)?jarvis\b[.,!?]*\s+', text):
            before, after = norm(re.sub(wake_head, '', text[:m.start()].strip())), norm(text[m.end():])
            if before and after and (before == after or fuzz.ratio(before, after) >= 90):
                return text[m.end():].strip()
        words = text.split()
        half = len(words) // 2
        if len(words) >= 6 and len(words) % 2 == 0 and norm(" ".join(words[:half])) == norm(" ".join(words[half:])):
            return " ".join(words[half:])
        return text

    # Words a finished command never ends on: the speaker paused mid-phrase and the recording closed.
    _DANGLING_WORDS = frozenset({"the", "a", "an", "my", "our", "your", "to", "and", "or", "then", "of", "at", "in", "for", "with", "than"})
    PARTIAL_JOIN_SECONDS = 12.0

    @classmethod
    def is_truncated(cls, text: str) -> bool:
        """True when a transcript visibly stops mid-phrase: Whisper's trailing dash/ellipsis, or an
        article/preposition/conjunction as the last word ("turn on the-")."""
        text = text.strip()
        if not text:
            return False
        if text.endswith(("-", "–", "—", "…", "...")):
            return True
        last = re.sub(r"[^\w]", "", text.split()[-1]).lower()
        return last in cls._DANGLING_WORDS

    def join_or_hold_partial(self, text: str, has_wake_word: bool) -> Tuple[str, bool]:
        """Returns (text_to_route, hold). A cut-off command is held (never run: "turn on the" used to
        light every light) and the next utterance is joined onto it; a second cut-off, a new wake word
        or a stale fragment is not joined, so nothing is held forever."""
        pending, self._partial = self._partial, None
        self._joined_partial = False
        if pending and text and not has_wake_word and time.time() - pending[1] <= self.PARTIAL_JOIN_SECONDS:
            self._joined_partial = True
            return f"{pending[0]} {text}", False
        if self.is_truncated(text):
            self._partial = (re.sub(r"[\s\-–—….]+$", "", text), time.time())
            return "", True
        return text, False

    _LIGHT_VERBS = {"on": "turn on", "off": "turn off", "toggle": "toggle"}
    _ALL_WORDS = frozenset({"all", "everything", "every", "both", "everywhere"})

    async def _ask_light_target(self, client: aiomqtt.Client, pending: Dict[str, Any], message: str) -> None:
        """Asks which light a light command was for, then runs `pending` on the answer (context
        "light_target_clarify"). Gives up after two asks in a row so a name that matches nothing
        can't loop."""
        tries, at = self._light_asks
        tries = tries + 1 if time.time() - at < 60.0 else 1
        self._light_asks = (tries, time.time())
        if tries > 2:
            self._light_asks = (0, 0.0)
            await client.publish("jarvis/sys/speak", json.dumps({"text": "I still can't tell which light you mean, so I've left them as they are.", "request_reply": False}))
            return
        self.active_context = {"type": "light_target_clarify", "expires_at": time.time() + 30.0, "pending": dict(pending)}
        await client.publish("jarvis/sys/speak", json.dumps({"text": message, "request_reply": True}))

    async def _expire_partial(self, client: aiomqtt.Client) -> None:
        """A cut-off command never got its ending. If it was a plain light on/off/toggle ("turn on the"),
        ask which light instead of dropping it silently; anything else is dropped (never run)."""
        text, _ = self._partial
        self._partial = None
        for cmd, action_id in self.nlp.parse(self.nlp.normalize_text(text)):
            if action_id == "light.set" and set(cmd) == {"action"} and cmd["action"] in self._LIGHT_VERBS:
                logging.info(f"[VOICE INPUT] Cut-off '{text}' never finished: asking which light.")
                await self._ask_light_target(client, cmd, f"Which light should I {self._LIGHT_VERBS[cmd['action']]}?")
                return
        logging.info(f"[VOICE INPUT] Cut-off '{text}' never finished: dropped.")

    def _spoken_light_target(self, clean_text: str) -> str:
        """The answer to "which light?": an all-word means every light; otherwise the name, minus filler."""
        words = clean_text.split()
        if any(w in self._ALL_WORDS for w in words):
            return "all"
        while words and words[0] in ("the", "my", "in", "just", "uh", "um", "its"):
            words.pop(0)
        return " ".join(words)

    def strip_wake_word(self, text: str) -> Tuple[str, bool]:
        """Strips a leading 'hey/hi/ok/... jarvis' wake word. [.,!?\\s]+
        (not \\s+) tolerates Whisper punctuating a speech pause as
        'Hey, Jarvis.' -- \\s+ alone doesn't span the comma. Returns
        (stripped_text, wakeword_was_present)."""
        ww_pattern = r'^(?:(?P<pre>' + '|'.join(self._WAKE_PREFIXES) + r')[.,!?\s]+)?jarvis\b[.,!?]*\s*'
        match = re.search(ww_pattern, text, flags=re.IGNORECASE)
        if not match:
            return text, False
        rest = text[match.end():].strip()
        if not rest and (match.group('pre') or '').lower() in self._DECLINE_PREFIXES:
            return text, False          # "No, Jarvis." answers a question; it is not a wake word
        return rest, True

    # -------------------------------------------------------------------------
    # HYBRID ROUTING SWITCHBOARD
    # -------------------------------------------------------------------------
    async def route_voice_command(self, payload_data: str) -> Tuple[List[Tuple[Dict[str, Any], str]], Optional[str]]:
        """
        Hybrid Intent Switchboard:
        Pass 1: Active Interactive Context Check (Alarms, Prompts, Device Naming)
        Pass 2: Global Abort Check
        Pass 3: Fast-Path Regex/Fuzzy Matching (<10ms)
        Pass 4: Smart-Path SLM Cognitive Decoder (150-300ms on CPU)
        """
        self._poweroff_authorised = False                    # an authorisation never outlives the command it was given for
        sanitized_payload = self.sanitize_transcription(payload_data)
        clean_text = self.nlp.normalize_text(sanitized_payload)

        # 0. Claude chat: "ask claude ..." bypasses all normal intent
        # routing below and goes straight to a dedicated topic for an
        # active Claude Code session to pick up -- a raw text pass-through,
        # not a fixed action_id, since there's no action set to classify
        # into. Reuses the existing action-dispatch path (config/actions.json's
        # claude.ask entry) rather than publishing directly here.
        claude_match = re.match(r'^(?:hey |ok |okay )?(?:ask |tell )?claude[,]?\s+(.+)$', clean_text)
        if claude_match:
            question = claude_match.group(1).strip()
            if question:
                logging.info(f"[DAEMON] Routed to Claude chat: '{question}'")
                return [
                    ({"text": question}, "claude.ask"),
                    ({"text": "Sending that to Claude.", "request_reply": False}, "system.speak"),
                ], None

        # 1. Global Abort Check
        if self.nlp.is_abort_command(clean_text):
            self.active_context["type"] = None
            self.dialogue_history.clear()
            return [({"action": "abort"}, "system.abort")], "Cancelled."

        # 1b. Follow-up Decline Check ("no thanks" to a follow-up/suggestion)
        if self.nlp.is_decline_command(clean_text):
            self.active_context["type"] = None
            if self.pending_suggestion:
                # An explicit decline escalates that specific candidate's cooldown
                # well past the default post-ask cooldown, so it doesn't nag again
                # too soon -- other candidates are unaffected.
                self.suggestion_cooldowns[self.pending_suggestion] = time.time() + self.followup_cooldown_declined_s
                self.pending_suggestion = None
            logging.info(f"[DAEMON] Follow-up declined ('{clean_text}'); returning to idle silently.")
            return [], None

        # Any other response closes the pending-suggestion window without the
        # stronger decline-cooldown escalation above (e.g. the user answered
        # with an unrelated command, or literally said "yes" to it).
        self.pending_suggestion = None

        # 2. State Timeout Check
        if self.active_context["type"] and time.time() > self.active_context["expires_at"]:
            logging.info(f"[STATE] Active context '{self.active_context['type']}' expired.")
            self.active_context["type"] = None

        # Extract digit for index routing
        extracted_digits = re.findall(r'\d+', clean_text)
        choice_num = int(extracted_digits[0]) if extracted_digits else None

        # 3. Interactive Context Routing (Preserved Exactly)
        if self.active_context["type"] == "claude_reply":
            self.active_context["type"] = None
            if self.nlp.is_abort_command(clean_text): return [({"action": "abort"}, "system.abort")], None
            return [({"text": clean_text}, "claude.ask")], None

        if self.active_context["type"] == "poweroff_confirm":
            restart = self.active_context.get("kind") == "restart"
            word, noun, action_id = ("restart", "Restart", "terminal.restart") if restart else ("shutdown", "Shutdown", "terminal.shutdown")
            self.active_context = {"type": None, "expires_at": 0.0}
            if is_affirmative(clean_text):
                logging.warning(f"[POWER] {noun} confirmed by voice ('{clean_text}'): the computer will {'restart' if restart else 'shut down'} in {POWEROFF_DELAY_S} s unless cancelled.")
                self._poweroff_authorised = True
                say = f"Restarting in {POWEROFF_DELAY_S} seconds." if restart else f"Shutting down in {POWEROFF_DELAY_S} seconds."
                return [
                    ({"action": word, "delay": POWEROFF_DELAY_S, "silent": True}, action_id),
                    ({"text": f"{say} Say cancel to stop it.", "skip_ducking": True, "ignore_silent": True}, "system.speak"),
                ], None
            logging.info(f"[POWER] {noun} not confirmed ('{clean_text}'): cancelled.")
            return [({"text": f"{noun} cancelled.", "skip_ducking": True, "ignore_silent": True}, "system.speak")], None

        if self.active_context["type"] == "spotify_choice" and choice_num is not None:
            self.active_context["type"] = None
            return [({"action": "play_choice", "choice_index": choice_num}, "spotify.control")], None

        if self.active_context["type"] == "discovery_choice" and choice_num is not None:
            self.active_context["type"] = None
            return [({"action": "save_discovery", "index": choice_num}, "system.discovery")], None

        if self.active_context["type"] == "discovery_name":
            temp_name = self.active_context.get("temp_name", "unknown")
            self.active_context["type"] = None
            if clean_text.lower() == "skip" or self.nlp.is_abort_command(clean_text):
                return [({"action": "abort"}, "system.abort")], None
            return [({"action": "intent_rename_light", "target_str": f"{temp_name} to {clean_text}"}, "light.set")], None

        if self.active_context["type"] == "light_target_clarify":
            pending = self.active_context.get("pending") or {}
            self.active_context["type"] = None
            if self.nlp.is_abort_command(clean_text): return [({"action": "abort"}, "system.abort")], None
            # An all-word is the answer ("everything" alone would otherwise parse as restart-all); a phrase
            # that is a command of its own ("play music") is routed as one instead of being taken as a light.
            if not any(w in self._ALL_WORDS for w in clean_text.split()) and self.nlp.parse(clean_text):
                logging.info(f"[DAEMON] '{clean_text}' is a new command, not a light name.")
            else:
                return [({**pending, "light_target": self._spoken_light_target(clean_text)}, "light.set")], None

        if self.active_context["type"] == "light_remove_target":
            self.active_context["type"] = None
            if self.nlp.is_abort_command(clean_text): return [({"action": "abort"}, "system.abort")], None
            return [({"action": "intent_remove_light", "target_str": clean_text}, "light.set")], None

        if self.active_context["type"] == "light_default_target":
            self.active_context["type"] = None
            if self.nlp.is_abort_command(clean_text): return [({"action": "abort"}, "system.abort")], None
            return [({"action": "intent_set_default_light", "target_str": clean_text}, "light.set")], None

        if self.active_context["type"] == "todo_add_target":
            self.active_context["type"] = None
            if self.nlp.is_abort_command(clean_text): return [({"action": "abort"}, "system.abort")], None
            return [({"task": clean_text}, "todo.create")], None

        if self.active_context["type"] == "calendar_add_target":
            self.active_context["type"] = None
            if self.nlp.is_abort_command(clean_text): return [({"action": "abort"}, "system.abort")], None
            return [({"event": clean_text}, "calendar.create")], None

        if self.active_context["type"] == "calendar_time_target":
            event_name = self.active_context.get("event", "unknown")
            self.active_context["type"] = None
            if self.nlp.is_abort_command(clean_text): return [({"action": "abort"}, "system.abort")], None
            return [({"event": event_name, "time_str": clean_text}, "calendar.create")], None

        if self.active_context["type"] == "alarm_delete":
            alarms = self.active_context.get("alarms", [])
            self.active_context = {"type": None, "expires_at": 0.0}
            if clean_text.lower() in ["all", "everything", "all alarms"]:
                return [({"action": "delete", "id": "all"}, "alarm.control")], None
            elif choice_num is not None and 0 <= choice_num < len(alarms):
                selected_id = alarms[choice_num].get("id")
                return [({"action": "delete", "id": selected_id}, "alarm.control")], None
            elif self.nlp.is_abort_command(clean_text):
                return [({"action": "abort"}, "system.abort")], None

        if self.active_context["type"] == "reminder_delete":
            reminders = self.active_context.get("reminders", [])
            self.active_context = {"type": None, "expires_at": 0.0}
            if choice_num is not None and 0 <= choice_num < len(reminders):
                return [({"id": reminders[choice_num].get("id")}, "reminder.delete")], None
            elif self.nlp.is_abort_command(clean_text):
                return [({"action": "abort"}, "system.abort")], None

        if self.active_context["type"] == "light_rename_target":
            self.active_context["type"] = None
            if self.nlp.is_abort_command(clean_text): return [({"action": "abort"}, "system.abort")], None

        if self.active_context["type"] == "alarm_ringing":
            alarm_id = self.active_context.get("alarm_id")
            expected = str(self.active_context.get("expected_answer", "turn off alarm")).lower().strip()
            raw_intents = self.nlp.parse(clean_text)
            is_deactivate_intent = any(action_id == "alarm.deactivate" or (action_id == "alarm.control" and cmd.get("action") == "stop") for cmd, action_id in raw_intents)
            
            if expected in clean_text or is_deactivate_intent or any(w in clean_text for w in ["stop", "off", "awake", "dismiss", "disable", "cancel"]):
                logging.info(f"[ALARM] Deactivation challenge passed for alarm {alarm_id}.")
                self.active_context = {"type": None, "expires_at": 0.0}
                return [
                    ({"id": alarm_id}, "alarm.deactivate"),
                    ({"text": "Alarm deactivated, sir.", "skip_ducking": True}, "system.speak")
                ], None
            elif not clean_text or clean_text in ["you", "a", "it", "hey jarvis"]:
                logging.info(f"[ALARM] Standalone wake word received during alarm {alarm_id}. Opening microphone...")
                return [({"text": "Yes, sir? Say disable alarm.", "request_reply": True, "skip_ducking": True, "ignore_silent": True}, "system.speak")], None
            else:
                logging.warning(f"[ALARM] Deactivation challenge failed for text '{clean_text}'.")
                return [({"text": "Say disable alarm to turn it off.", "request_reply": True, "skip_ducking": True, "ignore_silent": True}, "system.speak")], None

        # 3b. Power off the computer: only an exact phrase, checked before any fuzzy matching (which once took "shut down the heater" for it) and never reachable
        # from the SLM; it only asks. The shutdown itself comes after a spoken yes (the context above).
        if is_shutdown_request(clean_text):
            self.active_context = {"type": "poweroff_confirm", "expires_at": time.time() + POWEROFF_CONFIRM_S}
            logging.warning("[POWER] Shutdown requested by voice: asking for confirmation.")
            return [({"text": "Shut down the computer, sir? Say yes to confirm.", "request_reply": True, "skip_ducking": True, "ignore_silent": True}, "system.speak")], None
        if is_restart_request(clean_text):
            self.active_context = {"type": "poweroff_confirm", "kind": "restart", "expires_at": time.time() + POWEROFF_CONFIRM_S}
            logging.warning("[POWER] Restart requested by voice: asking for confirmation.")
            return [({"text": "Restart the computer, sir? Say yes to confirm.", "request_reply": True, "skip_ducking": True, "ignore_silent": True}, "system.speak")], None

        # 4. Standard Fast-Path (0.01s Pattern Match)
        if not self._is_complex_request(clean_text, payload_data):
            raw_intents = self.nlp.parse(clean_text, sanitized_payload)
            if raw_intents:
                self._update_dialogue_history("user", clean_text)
                return self._optimize_intent_queue(raw_intents), None

        # 5. Smart-Path (SLM Cognitive Decoder) -- gated on the text actually
        # containing some recognized command vocabulary. Without this, a
        # garbled/noise transcription with dialogue history in its prompt
        # tends to just repeat the last real action instead of correctly
        # recognizing there's nothing to do.
        if self.slm.enabled and self.nlp.has_recognizable_content(clean_text):
            logging.info(f"[DAEMON] Fast-Path missed/compound detected. Routing to SLM Smart-Path: '{clean_text}'")
            snapshot = self._get_system_snapshot()
            slm_result = None
            try:
                slm_result = await asyncio.wait_for(
                    self.slm.parse_intent_async(clean_text, snapshot, list(self.dialogue_history)),
                    timeout=10.0
                )
            except asyncio.TimeoutError:
                # An unbounded await here would silently strand the whole voice
                # command with no response at all (e.g. if a model is still
                # loading/downloading) -- fall through to the Fast-Path retry below.
                logging.warning("[DAEMON] Smart-Path classification timed out; falling back to Fast-Path.")

            if slm_result and "actions" in slm_result and slm_result["actions"]:
                actions_list = []
                for act in slm_result["actions"]:
                    action_id = act.pop("action_id", "")
                    if action_id:
                        actions_list.append((act, action_id))

                self._update_dialogue_history("user", clean_text)
                return self._optimize_intent_queue(actions_list), None

        # 6. Final Fallback if SLM is inactive or returned empty
        fallback_intents = self.nlp.parse(clean_text, sanitized_payload)
        self._update_dialogue_history("user", clean_text)
        return self._optimize_intent_queue(fallback_intents), None

    # -------------------------------------------------------------------------
    # AUDIO EVALUATOR & TIMEOUTS
    # -------------------------------------------------------------------------
    async def evaluate_ducking(self, client: aiomqtt.Client):
        """Single source of truth for volume ducking logic."""
        if not self.is_spotify_playing and not self.is_ducked:
            return
            
        should_duck = False
        if self.tts_state == "active" and self.tts_audio_ready:
            should_duck = True
        elif self.mic_state in ["recording", "listening"] and not self.attention_mode:
            should_duck = True
            
        if should_duck and not self.is_ducked:
            if self.is_spotify_playing:
                await client.publish("pc/spotify/control", json.dumps({"action": "duck", "silent": True}))
                self.is_ducked = True
        elif not should_duck and self.is_ducked:
            await client.publish("pc/spotify/control", json.dumps({"action": "unduck", "silent": True}))
            self.is_ducked = False

    async def monitor_timeouts(self, client: aiomqtt.Client):
        while True:
            await asyncio.sleep(1)
            if self._partial and time.time() - self._partial[1] > self.PARTIAL_JOIN_SECONDS:
                await self._expire_partial(client)
            if self.active_context["type"] and time.time() > self.active_context["expires_at"]:
                logging.info(f"[STATE] Active context '{self.active_context['type']}' expired passively.")
                self.active_context = {"type": None, "expires_at": 0.0}
                await client.publish("jarvis/sys/ui_options", json.dumps({"options": []}))
                await client.publish("jarvis/sys/mic_control", json.dumps({"action": "cancel"}))
                await self.evaluate_ducking(client)
                    
    async def _watch_configs(self):
        while True:
            await asyncio.sleep(5)
            try:
                if os.path.exists(self.intents_file_path):
                    current_mtime = os.stat(self.intents_file_path).st_mtime
                    if current_mtime > self.last_intents_mtime:
                        logging.info("[CONFIG] intents.json modified. Reloading...")
                        new_data = self.loader.load_and_validate("intents.json", "intents_schema.json", fail_fast=False)
                        self.nlp.reload_intents(new_data)
                        self.last_intents_mtime = current_mtime
                        
                if os.path.exists(self.responses_file_path):
                    current_mtime = os.stat(self.responses_file_path).st_mtime
                    if current_mtime > self.last_responses_mtime:
                        logging.info("[CONFIG] responses.json modified. Reloading...")
                        new_responses = self.loader.load_json("responses.json")
                        self.responses_data = new_responses
                        self.nlp.conversational_data = new_responses.get("conversational", {})
                        self.last_responses_mtime = current_mtime
            except Exception as e:
                logging.error(f"[CONFIG] Error reloading configs: {e}")

    # -------------------------------------------------------------------------
    # MAIN MESSAGE LOOP
    # -------------------------------------------------------------------------
    async def run(self) -> None:
        logging.info("Central Daemon Online. Connecting to MQTT broker...")
        attempt = 0
        while True:
            try:
                async with aiomqtt.Client("localhost") as client:
                    attempt = 0
                    logging.info("MQTT broker connected. Subscribing to topics...")
                    monitor_task = asyncio.create_task(self.monitor_timeouts(client))
                    config_task = asyncio.create_task(self._watch_configs())

                    await client.subscribe("jarvis/sensor/voice")
                    await client.subscribe("jarvis/feedback")
                    await client.subscribe("jarvis/sys/speak")
                    await client.subscribe("jarvis/sys/tts_state")
                    await client.subscribe("jarvis/sys/tts_audio")
                    await client.subscribe("jarvis/sys/mic_state")
                    await client.subscribe("jarvis/sys/mic_control")
                    await client.subscribe("jarvis/sys/alarm/ring")
                    await client.subscribe("jarvis/sys/alarm/deactivate")
                    await client.subscribe("jarvis/claude/chat/online")
                    await client.subscribe("jarvis/sys/abort")
                    await client.subscribe("jarvis/sys/media_status")
                    await client.subscribe("jarvis/sys/light_status")
                    await client.subscribe("jarvis/sys/daemon_control")
                    await client.subscribe("jarvis/sys/debug_control")
                    await client.subscribe("jarvis/sys/trace")

                    logging.info("--- DAEMON READY: Listening for commands ---")
                    await client.publish("jarvis/sys/module_ready", json.dumps({"module": "brain"}))
                    # A restarted Daemon doesn't know whether music is playing (media_status only follows polls), so
                    # it would not duck until the next poll, minutes later.
                    await client.publish("pc/spotify/control", json.dumps({"action": "status", "silent": True}))
                    
                    async for message in client.messages:
                        topic = message.topic.value
                        payload_data = message.payload.decode('utf-8')
                        
                        if topic == "jarvis/sys/alarm/ring":
                            try:
                                payload = json.loads(payload_data)
                                self.active_context = {
                                    "type": "alarm_ringing",
                                    "alarm_id": payload.get("id"),
                                    "expected_answer": payload.get("expected_answer", "turn off alarm"),
                                    "expires_at": time.time() + 300.0
                                }
                                logging.info(f"[DAEMON] Alarm {payload.get('id')} ringing! Locking interface.")
                            except json.JSONDecodeError:
                                pass

                        elif topic == "jarvis/claude/chat/online":
                            try:
                                self._set_chat_online(bool(json.loads(payload_data).get("online")))
                            except (json.JSONDecodeError, AttributeError):
                                pass

                        elif topic == "jarvis/sys/alarm/deactivate":
                            if self.active_context["type"] == "alarm_ringing":
                                logging.info("[DAEMON] Alarm deactivated. Releasing interface context.")
                                self.active_context = {"type": None, "expires_at": 0.0}
                                await client.publish("jarvis/sys/calendar/request", json.dumps({"action": "daily_briefing"}))

                        elif topic == "jarvis/sys/abort":
                            logging.info("[SYSTEM] Universal Abort received. Clearing contexts.")
                            self.active_context = {"type": None, "expires_at": 0.0}
                            self.pending_mic_request = False
                            self.dialogue_history.clear()

                        elif topic == "jarvis/sys/speak":
                            try:
                                payload = json.loads(payload_data)
                                if payload.get("request_reply", False):
                                    self.pending_mic_request = True
                                    # Claude asked the question and wants the mic reopened for
                                    # its own answer -- the next utterance must go straight back
                                    # to Claude, not require "ask claude" again to be recognized.
                                    if payload.get("claude_session", False):
                                        self.active_context = {"type": "claude_reply", "expires_at": time.time() + 30.0}
                            except json.JSONDecodeError:
                                pass

                        elif topic == "jarvis/sys/tts_state":
                            try:
                                payload = json.loads(payload_data)
                                self.tts_state = payload.get("state", "idle")
                                self.tts_audio_ready = False      # every reply starts and ends without audio
                                if self.tts_state == "idle" and self.pending_mic_request:
                                    self.pending_mic_request = False
                                    await client.publish("jarvis/sys/mic_control", json.dumps({"action": "request_reply"}))
                                await self.evaluate_ducking(client)
                            except json.JSONDecodeError:
                                pass

                        elif topic == "jarvis/sys/tts_audio":
                            try:
                                if json.loads(payload_data).get("state") == "ready" and self.tts_state == "active":
                                    self.tts_audio_ready = True
                                    await self.evaluate_ducking(client)
                            except json.JSONDecodeError:
                                pass

                        elif topic == "jarvis/sys/mic_state":
                            try:
                                payload = json.loads(payload_data)
                                self.mic_state = payload.get("state", "idle")
                                await self.evaluate_ducking(client)
                            except json.JSONDecodeError:
                                pass
                                
                        elif topic == "jarvis/sys/mic_control":
                            try:
                                payload = json.loads(payload_data)
                                action = payload.get("action")
                                if action == "attention_on":
                                    self.attention_mode = True
                                elif action in ["attention_off", "cancel"]:
                                    self.attention_mode = False
                                await self.evaluate_ducking(client)
                            except json.JSONDecodeError:
                                pass
                            
                        elif topic == "jarvis/sys/media_status":
                            try:
                                payload = json.loads(payload_data)
                                self.is_spotify_playing = (payload.get("status") == "Playing")
                                self.current_track = payload.get("title", "Unknown")
                            except Exception:
                                pass

                        elif topic == "jarvis/sys/light_status":
                            try:
                                payload = json.loads(payload_data)
                                lights = payload.get("lights", [])
                                self.plug_names = {str(l.get("name", "")).lower() for l in lights if l.get("kind") == "plug"}
                                # a plug (the heater) is not a light: it must not stop "turn the lights off?" from being offered
                                self.any_light_on = any(l.get("is_on") for l in lights if not l.get("offline") and l.get("kind") != "plug")
                            except Exception:
                                pass

                        elif topic == "jarvis/sys/daemon_control":
                            try:
                                payload = json.loads(payload_data)
                                action_cmd = payload.get("action")
                                
                                if action_cmd in ["toggle_followup", "followup_on", "followup_off"]:
                                    if action_cmd == "followup_on": self.followups_enabled = True
                                    elif action_cmd == "followup_off": self.followups_enabled = False
                                    else: self.followups_enabled = not self.followups_enabled
                                        
                                    try:
                                        def update_cb(core):
                                            if "settings" not in core: core["settings"] = {}
                                            core["settings"]["enable_followup"] = self.followups_enabled
                                        self.loader.update_json_atomic("core.json", update_cb)
                                    except Exception as e:
                                        logging.error(f"Failed to persist followup setting: {e}")
                                        
                                    state_str = "enabled" if self.followups_enabled else "disabled"
                                    if not self.silent_mode:
                                        await client.publish("jarvis/sys/speak", json.dumps({"text": f"Follow ups are now {state_str}."}))
                                        
                                elif action_cmd in ["toggle_silent_mode", "silent_mode_on", "silent_mode_off"]:
                                    if action_cmd == "silent_mode_on": self.silent_mode = True
                                    elif action_cmd == "silent_mode_off": self.silent_mode = False
                                    else: self.silent_mode = not self.silent_mode
                                        
                                    try:
                                        def update_cb(core):
                                            if "settings" not in core: core["settings"] = {}
                                            core["settings"]["silent_mode"] = self.silent_mode
                                        self.loader.update_json_atomic("core.json", update_cb)
                                    except Exception as e:
                                        logging.error(f"Failed to persist silent_mode setting: {e}")
                                        
                                    state_str = "enabled" if self.silent_mode else "disabled"
                                    logging.info(f"[DAEMON] Silent mode is now {state_str}.")
                                    await client.publish("jarvis/sys/silent_mode", json.dumps({"silent_mode": self.silent_mode}))
                                    if not self.silent_mode:
                                        await client.publish("jarvis/sys/speak", json.dumps({"text": "Silent mode disabled."}))
                            except json.JSONDecodeError:
                                pass

                        elif topic == "jarvis/sys/debug_control":
                            try:
                                payload = json.loads(payload_data)
                                if payload.get("flag") == "capture_stt_training_data":
                                    self.capture_stt_training_data = bool(payload.get("enabled"))
                            except json.JSONDecodeError:
                                pass

                        elif topic == "jarvis/sys/trace":
                            # TTS reports when reply audio actually starts; only a trace
                            # opened by a voice command in the last 30s is closed by it.
                            try:
                                ev = json.loads(payload_data)
                                trace = self._trace
                                if trace and not trace.closed and time.time() - trace.created < 30.0:
                                    for k in ("t_tts_req", "t_synth_done", "t_audio"):
                                        if isinstance(ev.get(k), (int, float)):
                                            trace.t[k] = float(ev[k])
                                    trace.cached = ev.get("cached")
                                    trace.closed = True
                                    logging.info(f"[LATENCY] {trace.summary()}")
                            except (json.JSONDecodeError, AttributeError):
                                pass

                        elif topic == "jarvis/sensor/voice":
                            carried_trace = None
                            try:
                                data = json.loads(payload_data)
                                if not isinstance(data, dict):
                                    raise ValueError("not a JSON object")
                                text_payload = data.get("text", "")
                                audio_path = data.get("audio_path", "")
                                carried_trace = data.get("trace")
                            except (json.JSONDecodeError, ValueError):
                                text_payload = payload_data
                                audio_path = ""

                            self._trace = LatencyTrace(carried_trace)
                            self._trace.mark("t_daemon_recv")

                            captured_actions: List[Dict[str, Any]] = []
                            raw_payload = self.sanitize_transcription(text_payload)
                            raw_payload, is_wakeword_present = self.strip_wake_word(raw_payload)
                            raw_payload, hold_partial = self.join_or_hold_partial(raw_payload, is_wakeword_present)
                            if self._joined_partial:
                                # The window opened for the rest of that command isn't needed any more.
                                await client.publish("jarvis/sys/mic_control", json.dumps({"action": "close_window"}))
                            if hold_partial:
                                logging.info(f"[VOICE INPUT] Cut off mid-phrase ('{self._partial[0]}'): holding it and listening for the rest.")
                            clean_text = self.nlp.normalize_text(raw_payload)
                            logging.info(f"[VOICE INPUT] Raw: '{text_payload}' | Extracted: '{raw_payload}' | Normalized: '{clean_text}'")
                            
                            # Standalone Wake Word Check
                            if hold_partial:
                                intents = []
                            elif is_wakeword_present and not raw_payload:
                                import random
                                speak_responses = self.responses_data.get("mqtt", {}).get("jarvis/sys/speak", {})
                                choices = speak_responses.get("standalone_wakeword", ["Yes sir?"])
                                response_text = random.choice(choices)
                                intents = [({"text": response_text, "request_reply": True, "skip_ducking": True, "ignore_silent": True}, "system.speak")]
                            else:
                                intents, _ = await self.route_voice_command(raw_payload)
                            self._trace.mark("t_routed")

                            if intents:
                                # The mic only reopens by itself when a follow-up question was actually spoken
                                # (speak -> request_reply -> tts idle -> mic_control request_reply). It used to also
                                # open a silent 7s no-wake-word window after every action, which looked like a
                                # random mic-open when no follow-up was asked.
                                for command, action_id in intents:
                                    command, action_id = self._resolve_window_target(command, action_id)
                                    if audio_path and "audio_path" not in command:
                                        command["audio_path"] = audio_path
                                        
                                    if action_id == "system.abort" or (action_id == "jarvis/sys/control" and command.get("action") == "abort"):
                                        logging.info("[SYSTEM] Abort sequence initiated via voice command.")
                                        await client.publish("jarvis/sys/abort", json.dumps({"action": "abort"}))
                                        await self.evaluate_ducking(client)
                                        break

                                    elif action_id == "system.speak" and command.get("action") == "speak":
                                        logging.info("[DAEMON] Routing conversational intent to TTS.")
                                        await client.publish("jarvis/sys/speak", json.dumps({
                                            "text": command.get("text"),
                                            "request_reply": False
                                        }))
                                        continue

                                    elif action_id:
                                        if not self._authorise_dispatch(action_id):
                                            continue
                                        topic_out, payload_out = self.action_router.prepare(action_id, **command)
                                        
                                        if not topic_out:
                                            logging.error(f"[DAEMON] Failed to resolve action_id: {action_id}")
                                            continue

                                        if action_id == "claude.ask" and not self.chat_online:
                                            self._start_chat_then_ask(client, topic_out, payload_out)
                                            continue

                                        captured_actions.append({"action_id": action_id, **{k: v for k, v in command.items() if k != "audio_path"}})

                                        action = payload_out.get("action", "")
                                        is_silent = payload_out.get("silent", False)
                                        is_spotify_status = (action_id == "spotify.control" and action.startswith("status_"))
                                        
                                        if action_id == "state.change" and action:
                                            try:
                                                def update_cb(core):
                                                    if "settings" not in core: core["settings"] = {}
                                                    if "ecosystem" not in core: core["ecosystem"] = {}
                                                    core["settings"]["ecosystem_state"] = action.lower()
                                                    core["ecosystem"]["mode"] = action.upper()
                                                self.loader.update_json_atomic("core.json", update_cb)
                                            except Exception as e:
                                                logging.error(f"Failed to persist ecosystem state to core.json: {e}")

                                        logging.info(f"Routing intent -> {action_id} on {topic_out}: {payload_out}")
                                        await client.publish(topic_out, json.dumps(payload_out))
                                        if "t_action" not in self._trace.t:
                                            self._trace.mark("t_action")
                                            logging.info(f"[LATENCY] {self._trace.summary()}")

                                        # Voice synthesis trigger
                                        if action_id != "system.speak":
                                            # 1. Roll whether -- and what -- to proactively ask as a
                                            # follow-up (see _roll_followup: two independent rolls,
                                            # replacing the old always-on "anything else"). Skipped for
                                            # an ambiguous Spotify play, which may need its own CONFIDENCE_LOW prompt.
                                            is_ambiguous_spotify_play = (
                                                action_id == "spotify.control" and action == "play" and
                                                any(payload_out.get(k) for k in ("track_name", "artist_name", "search_query"))
                                            )
                                            if is_ambiguous_spotify_play:
                                                should_followup, suggestion_text = False, None
                                            else:
                                                should_followup, suggestion_text = self._roll_followup(action_id, action)

                                            # These actions can report their real outcome only
                                            # asynchronously (system.discovery's light rename/remove/
                                            # default can silently no-op or ask a clarifying question;
                                            # alarm/reminder/calendar creation parse the time in a
                                            # background thread and clUtilities.py speaks its own
                                            # "Scheduling..." + final result once that's done) -- an
                                            # optimistic reply here would talk over or duplicate that,
                                            # so let the actuator's own feedback speak for these instead.
                                            actuator_self_reports = (
                                                (action_id == "system.discovery" and action in (
                                                    "intent_rename_light", "intent_remove_light", "intent_set_default_light", "list_saved"
                                                ))
                                                or action_id in ("reminder.list", "reminder.pick_delete", "alarm.create", "reminder.create", "calendar.create", "calendar.read", "alarm.deactivate", "todo.finish", "todo.remove", "calendar.remove")
                                                or action_id.startswith("monitor.")
                                            )

                                            # 3. Handle Legacy ActionRouter Text
                                            if payload_out.get("text") and not is_silent and not self.silent_mode:
                                                final_text = payload_out.get("text")
                                                if should_followup and suggestion_text:
                                                    final_text += f" {suggestion_text}"

                                                await client.publish("jarvis/sys/speak", json.dumps({
                                                    "text": final_text,
                                                    "request_reply": should_followup
                                                }))

                                            # 4. Handle Dynamic Template Requests -> try the reply SLM
                                            # first, as a non-blocking background task (the action
                                            # above already published), falling back to the static
                                            # template if the reply model can't produce one in time.
                                            elif not is_spotify_status and not actuator_self_reports and not is_silent and not self.silent_mode:
                                                args_for_reply = {k: v for k, v in command.items() if k != "audio_path"}
                                                if self._targets_plug(action_id, command):
                                                    args_for_reply["kind"] = "plug"                    # the reply model cannot tell a plug from a light by its name
                                                fallback_payload = {
                                                    "target_topic": topic_out,
                                                    "command": self._plug_reply_command(action_id, payload_out),
                                                    "followup_text": suggestion_text if should_followup else None
                                                }
                                                asyncio.create_task(self._speak_natural_reply(
                                                    client, action_id, args_for_reply, clean_text, should_followup, suggestion_text, fallback_payload
                                                ))


                                if self.capture_stt_training_data and captured_actions and audio_path:
                                    self._capture_stt_training_example(raw_payload, captured_actions, audio_path)
                            else:
                                # Standalone wake word fallback
                                hallucinations = ["thank you", "thanks", "thanks for watching", "you", "a", "it"]
                                is_clean_empty = not clean_text or clean_text in hallucinations
                                
                                if is_wakeword_present and is_clean_empty and not self.silent_mode:
                                    logging.info("[DAEMON] Standalone wake word detected. Prompting user...")
                                    greeting = "Hello Sir, what can I do?" if not getattr(self, 'already_spoke', False) else "Yes sir?"
                                    self.already_spoke = True
                                    await client.publish("jarvis/sys/speak", json.dumps({
                                        "text": greeting,
                                        "request_reply": True
                                    }))
                                else:
                                    logging.warning(f"[UNMATCHED STT] Could not resolve intent for: '{text_payload}' | Clean text: '{clean_text}'")
                                    await self.evaluate_ducking(client)
                                        
                            # reminder.create copies+deletes this itself (clUtilities.py); clean up otherwise.
                            if audio_path and not any(a["action_id"] == "reminder.create" for a in captured_actions):
                                try:
                                    if os.path.exists(audio_path):
                                        os.remove(audio_path)
                                except Exception as e:
                                    logging.warning(f"[SCRATCH CLEANUP] Failed to remove {audio_path}: {e}")

                            await client.publish("jarvis/sys/audio_process", json.dumps({"state": "idle"}))
                            await client.publish("jarvis/sys/mic_state", json.dumps({"state": "idle"}))
                            if hold_partial:
                                await client.publish("jarvis/sys/mic_control", json.dumps({"action": "open_window"}))
                        
                        elif topic == "jarvis/feedback":
                            try:
                                fb = json.loads(payload_data)
                                device = fb.get('device')
                                msg = fb.get('message', '')
                                
                                if device == 'spotify' and isinstance(msg, dict) and msg.get('query_action'):
                                    query_action = msg.get('query_action')
                                    if msg.get('status') == 'success':
                                        status_text = (
                                            f"\n{'='*55}\n"
                                            f"NOW PLAYING: {msg.get('track')} - {msg.get('artist')}\n"
                                            f"CONTEXT:     {msg.get('context')}\n"
                                            f"UP NEXT:     {msg.get('next_in_queue')}\n"
                                            f"VOLUME:      {msg.get('volume')}%\n"
                                            f"{'='*55}\n"
                                        )
                                        logging.info(status_text)
                                        pseudo_cmd = {"action": query_action, **msg}
                                    else:
                                        pseudo_cmd = {"action": "status_idle"}
                                        
                                    if not fb.get('silent', False):
                                        await client.publish("jarvis/sys/tts_request", json.dumps({
                                            "target_topic": "pc/spotify/control", 
                                            "command": pseudo_cmd
                                        }))
                                
                                elif isinstance(msg, str) and "CONFIDENCE_LOW|" in msg:
                                    self.active_context = {"type": "spotify_choice", "expires_at": time.time() + 20.0}
                                    _, _, options_block = msg.partition("CONFIDENCE_LOW|")
                                    options = [line.strip() for line in options_block.splitlines() if line.strip()]
                                    await client.publish("jarvis/sys/ui_options", json.dumps({
                                        "title": "Choose a Track",
                                        "options": options if options else ["No matches found"]
                                    }))
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": "I found a few matches, please choose one from the list.", "request_reply": True}))

                                elif device == 'smart_lights' and fb.get('action') == 'awaiting_selection':
                                    self.active_context = {"type": "discovery_choice", "expires_at": time.time() + 30.0}
                                    devices = fb.get('devices', [])
                                    
                                    header = "\n" + "=" * 60 + "\n" + "{:^60}".format("DISCOVERED HARDWARE TARGETS") + "\n" + "=" * 60 + "\n"
                                    table_str = "  {:<5} {:<8} {:<15} {:<15}\n".format("IDX", "TYPE", "MODEL", "IP")
                                    table_str += "  " + "-" * 54 + "\n"
                                    for i, dev in enumerate(devices):
                                        table_str += "  {:<5} {:<8} {:<15} {:<15}\n".format(f"[{i}]", dev['type'].upper(), dev['model'], dev['ip'])
                                    footer = "=" * 60 + "\n"
                                    logging.info(header + table_str + footer)
                                    
                                    ui_options = []
                                    for i, dev in enumerate(devices):
                                        if dev.get('saved_name'):
                                            ui_options.append(f"[{i}] {dev['saved_name'].replace('_', ' ').title()}")
                                        else:
                                            ui_options.append(f"[{i}] {dev['type'].upper()} {dev['model']}")
                                    await client.publish("jarvis/sys/ui_options", json.dumps({
                                        "title": "Discovered Devices",
                                        "options": ui_options if ui_options else ["No devices found"]
                                    }))

                                    if msg:
                                        await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                elif device == 'alarms' and fb.get('action') == 'request_delete_selection':
                                    alarms = fb.get('alarms', [])
                                    self.active_context = {"type": "alarm_delete", "expires_at": time.time() + 30.0, "alarms": alarms}
                                    if alarms:
                                        msg = f"Found {len(alarms)} active alarms. Which one would you like to delete?"
                                    else:
                                        msg = "You have no active alarms scheduled."
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True if alarms else False}))

                                elif device == 'reminders' and fb.get('action') == 'request_delete_selection':
                                    self.active_context = {"type": "reminder_delete", "expires_at": time.time() + 30.0, "reminders": fb.get('reminders', [])}
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                elif device == 'smart_lights' and fb.get('action') == 'request_naming':
                                    self.active_context = {"type": "discovery_name", "expires_at": time.time() + 30.0, "temp_name": fb.get('temp_name')}
                                    msg = fb.get('message', '') + " What would you like to call this light?"
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                elif device == 'smart_lights' and fb.get('action') == 'request_light_action':
                                    msg = fb.get('message', '')
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                elif device == 'smart_lights' and fb.get('action') == 'request_light_target':
                                    await self._ask_light_target(client, fb.get('pending') or {}, msg)

                                elif device == 'smart_lights' and fb.get('action') == 'request_light_remove':
                                    self.active_context = {"type": "light_remove_target", "expires_at": time.time() + 30.0}
                                    msg = fb.get('message', '')
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                elif device == 'smart_lights' and fb.get('action') == 'request_light_default':
                                    self.active_context = {"type": "light_default_target", "expires_at": time.time() + 30.0}
                                    msg = fb.get('message', '')
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                elif device == 'smart_lights' and fb.get('action') == 'request_light_rename':
                                    self.active_context = {"type": "light_rename_target", "expires_at": time.time() + 30.0}
                                    msg = fb.get('message', '')
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                elif device == 'utilities' and fb.get('action') == 'request_todo_add':
                                    self.active_context = {"type": "todo_add_target", "expires_at": time.time() + 30.0}
                                    msg = fb.get('message', '')
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                elif device == 'utilities' and fb.get('action') == 'request_calendar_add':
                                    self.active_context = {"type": "calendar_add_target", "expires_at": time.time() + 30.0}
                                    msg = fb.get('message', '')
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                elif device == 'utilities' and fb.get('action') == 'request_calendar_time':
                                    self.active_context = {"type": "calendar_time_target", "expires_at": time.time() + 30.0, "event": fb.get('event', '')}
                                    msg = fb.get('message', '')
                                    await client.publish("jarvis/sys/speak", json.dumps({"text": msg, "request_reply": True}))

                                else:
                                    is_spotify = (device in ('spotify', 'terminal'))          # a successful terminal action is already answered by its reply template
                                    is_success = (fb.get('status') == 'success')
                                    is_silent = fb.get('silent', False)
                                    
                                    if msg and not is_silent:
                                        if is_spotify and is_success:
                                            pass 
                                        else:
                                            text_to_speak = msg if isinstance(msg, str) else str(msg)
                                            if not is_success:
                                                self._error_spoken_at = time.monotonic()
                                            await client.publish("jarvis/sys/mic_control", json.dumps({"action": "cancel"}))
                                            await client.publish("jarvis/sys/tts_stop", "stop")
                                            await client.publish("jarvis/sys/speak", json.dumps({
                                                "text": text_to_speak,
                                                "request_reply": self.followups_enabled
                                            }))
                                            
                            except json.JSONDecodeError:
                                pass
                                
            except (aiomqtt.MqttError, OSError, ConnectionRefusedError) as e:
                delay = min(30, 2 ** attempt)
                logging.error(f"MQTT Connection Error: {e}. Retrying in {delay}s...")
                if 'monitor_task' in locals() and not monitor_task.done():
                    monitor_task.cancel()
                if 'config_task' in locals() and not config_task.done():
                    config_task.cancel()
                attempt += 1
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                if 'monitor_task' in locals() and not monitor_task.done():
                    monitor_task.cancel()
                if 'config_task' in locals() and not config_task.done():
                    config_task.cancel()
                break
            except Exception as e:
                delay = min(30, 2 ** attempt)
                logging.error(f"Unexpected daemon error: {type(e).__name__}: {e}. Retrying in {delay}s...")
                attempt += 1
                await asyncio.sleep(delay)

if __name__ == "__main__":
    daemon = CentralDaemon()
    asyncio.run(daemon.run())