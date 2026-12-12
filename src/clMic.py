import os
import sys
import json
import base64
import numpy as np
import pyaudio
import logging
import collections
import time
import threading
import wave
import paho.mqtt.publish as publish
import paho.mqtt.client as mqtt_client
from typing import Dict, Any, Tuple, Optional, Deque
from contextlib import contextmanager
from ctypes import CFUNCTYPE, c_char_p, c_int, cdll

# --- OPTIMIZATION FLAGS ---
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["TFLITE_NUM_THREADS"] = "1"

def py_error_handler(filename, line, function, err, fmt): pass
try:
    ERROR_HANDLER_FUNC = CFUNCTYPE(None, c_char_p, c_int, c_char_p, c_int, c_char_p)
    c_error_handler = ERROR_HANDLER_FUNC(py_error_handler)
    asound = cdll.LoadLibrary('libasound.so.2')
    asound.snd_lib_error_set_handler(c_error_handler)
except Exception: pass

import warnings
warnings.filterwarnings("ignore")
logging.getLogger("httpx").setLevel(logging.WARNING)

import sys, os
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..' if 'src' in __file__ else 'src'))
from utils.clLogging import setup_logging
setup_logging('MIC')
from utils.clEndpointer import Endpointer
from utils.clEcho import ReferenceBuffer, EchoCanceller
from utils.clEchoGuard import EchoGuard

@contextmanager
def silence_c_errors():
    devnull = os.open(os.devnull, os.O_WRONLY)
    old_stderr = os.dup(2)
    sys.stderr.flush()
    try:
        os.dup2(devnull, 2)
        yield
    finally:
        os.dup2(old_stderr, 2)
        os.close(old_stderr)
        os.close(devnull)

class VoiceSensor:
    """Lightweight front-end for VAD and Audio Capture."""
    FORMAT: int = pyaudio.paInt16
    CHANNELS: int = 1
    RATE: int = 16000
    CHUNK: int = 1280
    MAX_RECORD_SECONDS: int = 10
    INITIAL_SILENCE_SECONDS: float = 3.0
    SILENCE_LIMIT_SECONDS: float = 2.5
    # Fraction of the trailing window that must be quiet to call it silence.
    SILENCE_RATIO_THRESHOLD: float = 0.85

    MIN_BASELINE: int = 100              
    VOICE_ACT_BUFFER: float = 1.40  
    SILENCE_CUT_BUFFER: float = 1.25    
    MAX_CEILING_BUFFER: float = 3.00        

    def __init__(self, target_word: str = "hey_jarvis"):
        self.target_word: str = target_word
        self.base_dir: str = os.path.dirname(os.path.abspath(__file__))
        
        self.tts_busy: bool = False
        self.tts_queue_count: int = 0  
        self.already_spoke: bool = False
        self.ambient_noise_buffer: Deque[float] = collections.deque(maxlen=100)
        self.fast_ema: Optional[float] = None
        self.slow_ema: Optional[float] = None
        self.tts_lock_time: float = 0.0
        
        self.active_window_end: float = 0.0
        self.pending_active_window: bool = False
        self._last_dispatch: float = 0.0   # when the last command was sent on; a wake word right after it is the same phrase firing twice
        self.awaiting_reply: bool = False
        self.attention_mode: bool = False
        
        self.is_processing: bool = False
        self.processing_timer: float = 0.0
        
        self.system_ready: bool = False
        self.ptt_active: bool = False
        self.pending_input_device_change: bool = False
        self.target_input_device: Optional[str] = None  # set below from core.json
        
        self.vad_hangtime: int = 0
        self.pre_speech_buffer: Deque[np.ndarray] = collections.deque(maxlen=15)
        self.ring_buffer: Deque[np.ndarray] = collections.deque(maxlen=30) # <--- ADD THIS HERE
        self.last_vol_publish: float = 0.0
        self._wakeword_debug_frames: list = []  # see _save_wakeword_debug_clip
        self._wakeword_peak_score: float = 0.0  # highest score seen this attempt; filters noise from debug saves

        self.attention_multiplier = self._load_attention_multiplier()
        self.target_input_device = self._load_initial_input_device()
        self.debug_wakeword_logging: bool = self._load_debug_flag("wakeword_debug_logging")
        self.debug_wakeword_saving: bool = self._load_debug_flag("wakeword_debug_saving")
        self.capture_wakeword_positive: bool = self._load_debug_flag("capture_wakeword_positive")

        with silence_c_errors():
            self.audio: pyaudio.PyAudio = pyaudio.PyAudio()
            
        self.mic_stream: Optional[pyaudio.Stream] = None
        self.native_rate: int = self.RATE  # overwritten by _open_stream if the device needs resampling
        self.native_chunk: int = self.CHUNK
        self._resample_tail: Optional[np.ndarray] = None  # trailing raw samples carried into the next _read_chunk resample call
        self.oww_model = self._init_wakeword()
        self.vad_cfg = self._load_vad_settings()
        self.vad = self._init_vad()
        self._init_barge_in()
        self.mqtt: mqtt_client.Client = self._init_mqtt()

    def _load_attention_multiplier(self) -> float:
        config_path = os.path.abspath(os.path.join(self.base_dir, "..", "config", "core.json"))
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                return float(json.load(f).get("vad_settings", {}).get("attention_mode_multiplier", 1.50))
        except Exception:
            return 1.50

    def _init_barge_in(self) -> None:
        """Interrupting JARVIS while it speaks: the TTS service publishes what it plays, an echo canceller
        removes it from the mic, and the wake word is listened for over the rest. `EchoGuard` lowers
        JARVIS's own voice when the speaker is too loud for any canceller to cope (auto_limit)."""
        cfg = {"enabled": True, "auto_limit": True, "wake_threshold": 0.6, "hits": 1, "target_esr_db": 4.0}
        try:
            with open(os.path.join(self.base_dir, "..", "config", "core.json"), "r", encoding="utf-8") as f:
                stored = json.load(f).get("settings", {}).get("barge_in", {})
            for key, default in cfg.items():
                if key in stored:
                    cfg[key] = type(default)(stored[key])
        except Exception:
            pass
        self.barge_cfg = cfg
        self.ref = ReferenceBuffer()
        self.aec = EchoCanceller() if cfg["enabled"] else None
        state_path = os.path.abspath(os.path.join(self.base_dir, "..", "data", "barge_in_state.json"))
        self.guard = EchoGuard(target_esr_db=cfg["target_esr_db"], state_path=state_path)
        self.tts_gain: float = self.guard.gain
        self._barge_hits: int = 0
        self._barge_ring: Deque[np.ndarray] = collections.deque(maxlen=19)   # ~1.5s of cleaned audio before the trigger
        self._echo_samples: list = []
        self._forced_wake: Optional[list] = None   # cleaned audio handed to the next recording after a barge-in
        self.bargein_hold_until: float = 0.0       # stale tts_state/request_reply from the interrupted reply are ignored until then
        self._interrupted: bool = False
        self.ambient_plain: float = 0.003          # room noise rms (fraction of full scale), tracked while idle
        self._notified_limit: bool = False
        if cfg["enabled"] and self.aec is not None and not self.aec.available:
            logging.warning("pyaec is not installed: interrupting JARVIS will rely on the wake word alone (no echo cancellation).")

    @staticmethod
    def _plain_rms(chunk: np.ndarray) -> float:
        return float(np.sqrt(np.mean((chunk.astype(np.float32) / 32768.0) ** 2)))

    def _clean(self, raw: np.ndarray) -> np.ndarray:
        """The mic chunk with JARVIS's own playback removed (while it is, or just was, speaking)."""
        if self.aec is not None and self.aec.available and self.ref.active(time.time(), tail=0.6):
            far = self.ref.get(time.time() - len(raw) / self.RATE, len(raw))
            return self.aec.process(raw, far)
        return raw

    BARGE_QUIET_SECONDS = 2.0

    def _just_dispatched(self) -> bool:
        return time.time() - self._last_dispatch < self.BARGE_QUIET_SECONDS

    def _barge_in_step(self) -> bool:
        """One 80ms listening step while JARVIS speaks. True when the user said the wake word over it:
        speech is stopped and the next recording starts from the cleaned audio around the trigger."""
        raw = np.frombuffer(self._read_chunk(), dtype=np.int16)
        self._echo_samples.append(self._plain_rms(raw))
        clean = self._clean(raw)
        self._barge_ring.append(clean)
        self.oww_model.predict(clean)
        score = max((list(buf)[-1] for buf in self.oww_model.prediction_buffer.values()), default=0.0)
        # A bit stricter than the normal 0.5 (the echo of JARVIS's own voice must never stop JARVIS), but a
        # single chunk is enough: the wake word's score peaks briefly, and measured on recordings
        # requiring two chunks in a row missed most interruptions without preventing any false stop.
        self._barge_hits = self._barge_hits + 1 if score > self.barge_cfg["wake_threshold"] else 0
        if self._barge_hits < self.barge_cfg["hits"]:
            return False
        if self._just_dispatched():
            # The model fires late, on the tail of the command just sent ("Hey Jarvis, play music" -> a second
            # hit a second later): not an interruption, and acting on it cut the reply off for a bare "How can I help?".
            self._barge_hits = 0
            self.oww_model.reset()
            return False

        logging.info(f"BARGE-IN: wake word heard over JARVIS (score {score:.2f}) -> stopping speech.")
        self._interrupt_speech()
        self._forced_wake = list(self._barge_ring)
        self._barge_ring.clear()
        self._barge_hits = 0
        self.oww_model.reset()
        return True

    def _interrupt_speech(self) -> None:
        """Stop JARVIS talking now (wake word over it, or the push-to-talk key)."""
        self._publish("jarvis/sys/tts_stop", "stop")
        self.tts_busy = False
        self._interrupted = True
        self.bargein_hold_until = time.time() + 2.0

    def _finish_echo_measurement(self) -> None:
        """After an uninterrupted reply: how loud was JARVIS's voice at the mic? If the speaker is so loud
        that interrupting couldn't work, lower JARVIS's own level (EchoGuard decides how far)."""
        samples, self._echo_samples = self._echo_samples, []
        interrupted, self._interrupted = self._interrupted, False
        if interrupted or not self.barge_cfg["auto_limit"] or len(samples) < 16:
            return
        loud = float(np.percentile(samples[5:-3], 75))
        echo = max(loud ** 2 - self.ambient_plain ** 2, 0.0) ** 0.5
        new_gain = self.guard.note_echo(echo, self.tts_gain)
        logging.debug(f"[ECHO] level {echo:.4f} at gain {self.tts_gain:.2f}; echo/voice {self.guard.esr_db()}")
        if new_gain is None:
            return
        direction = "Lowering" if new_gain < self.tts_gain else "Raising"
        logging.info(f"[ECHO] {direction} JARVIS's voice {self.tts_gain:.2f} -> {new_gain:.2f} "
                     f"(echo/voice {self.guard.esr_db():.1f} dB; keeps interrupting possible).")
        self.tts_gain = new_gain
        self._publish("jarvis/sys/tts_control", {"action": "set_gain", "gain": new_gain})
        if new_gain < 0.95 and not self._notified_limit:
            self._notified_limit = True
            self._publish("jarvis/sys/speak", {"text": "I've lowered my voice a little, so I can still hear you if you interrupt me."})

    def _load_vad_settings(self) -> Dict[str, Any]:
        """core.json -> vad_settings. engine: "silero" (neural endpointing) or "rms" (volume thresholds);
        end_silence_ms: non-speech that ends a command; speech_threshold: Silero score counted as speech;
        wake_wait_ms: how long after the wake word the command may take to start before it counts as a bare "Jarvis"."""
        cfg = {"engine": "silero", "end_silence_ms": 700, "speech_threshold": 0.5, "wake_wait_ms": 1600}
        config_path = os.path.abspath(os.path.join(self.base_dir, "..", "config", "core.json"))
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                stored = json.load(f).get("vad_settings", {})
            for key, default in cfg.items():
                if key in stored:
                    cfg[key] = type(default)(stored[key])
        except Exception:
            pass
        return cfg

    def _init_vad(self) -> Optional[Any]:
        """Silero VAD for endpointing; None (volume thresholds) when disabled or it can't load."""
        if self.vad_cfg["engine"] != "silero":
            logging.info("Endpointing: volume thresholds (vad_settings.engine = rms).")
            return None
        try:
            from utils.clVad import SileroVad
            vad = SileroVad()
            logging.info(f"Endpointing: Silero VAD (command ends after {self.vad_cfg['end_silence_ms']}ms of silence).")
            return vad
        except Exception as e:
            logging.warning(f"Silero VAD unavailable ({e}); falling back to volume-threshold endpointing.")
            return None

    def _load_initial_input_device(self) -> Optional[str]:
        config_path = os.path.abspath(os.path.join(self.base_dir, "..", "config", "core.json"))
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                return json.load(f).get("settings", {}).get("audio_settings", {}).get("input_device")
        except Exception:
            return None

    def _load_debug_flag(self, flag: str) -> bool:
        config_path = os.path.abspath(os.path.join(self.base_dir, "..", "config", "core.json"))
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                return bool(json.load(f).get("settings", {}).get("debug_flags", {}).get(flag, False))
        except Exception:
            return False

    def _init_wakeword(self) -> Any:
        logging.info("Booting Wake Word Engine...")
        import openwakeword
        from openwakeword.model import Model
        
        custom_model_dir = os.path.join(self.base_dir, "..", "config", "models")
        os.makedirs(custom_model_dir, exist_ok=True)
        custom_path = os.path.join(custom_model_dir, f"{self.target_word}.onnx")
        
        if os.path.exists(custom_path):
            jarvis_path = custom_path
            logging.info(f"Loaded custom wake word model from: {custom_path}")
        else:
            available_models = openwakeword.get_pretrained_model_paths()
            jarvis_path = next((path for path in available_models if self.target_word in path), None)
            
        if not jarvis_path:
            logging.critical(f"Error: '{self.target_word}.onnx' not found in {custom_model_dir} or pre-trained models!")
            sys.exit(1)
            
        try:
            return Model(wakeword_models=[jarvis_path])
        except TypeError:
            return Model(wakeword_model_paths=[jarvis_path])

    def _init_mqtt(self) -> mqtt_client.Client:
        client = mqtt_client.Client(mqtt_client.CallbackAPIVersion.VERSION2)
        client.on_message = self._on_mqtt_message
        
        try:
            client.connect("localhost", 1883, 60)
            client.subscribe("jarvis/sys/speak")
            client.subscribe("jarvis/sys/mic_open")
            client.subscribe("jarvis/sys/mic_control")
            client.subscribe("jarvis/sys/tts_state") 
            client.subscribe("jarvis/sys/whisper_state")
            client.subscribe("jarvis/sys/audio_process")
            client.subscribe("jarvis/sys/tts_ref")
            client.subscribe("jarvis/sys/debug_control")
            client.loop_start()
            return client
        except Exception as e:
            logging.critical(f"Failed to connect to MQTT broker: {e}")
            sys.exit(1)
            
    def _on_mqtt_message(self, client: mqtt_client.Client, userdata: Any, msg: mqtt_client.MQTTMessage) -> None:
        payload_str = msg.payload.decode('utf-8')
        payload = {}
        if payload_str.strip().startswith("{"):
            try: payload = json.loads(payload_str)
            except json.JSONDecodeError: pass
        else:
            payload = {"action": payload_str}

        action = payload.get("action")

        if msg.topic == "jarvis/sys/tts_ref":
            try:
                import base64
                self.ref.add(float(payload["t0"]), int(payload["off"]), np.frombuffer(base64.b64decode(payload["pcm"]), dtype=np.int16))
            except Exception as e:
                logging.debug(f"Bad echo reference message: {e}")
            return

        if msg.topic == "jarvis/sys/debug_control":
            flag = payload.get("flag")
            if flag == "wakeword_debug_logging":
                self.debug_wakeword_logging = bool(payload.get("enabled"))
            elif flag == "wakeword_debug_saving":
                self.debug_wakeword_saving = bool(payload.get("enabled"))
            elif flag == "capture_wakeword_positive":
                self.capture_wakeword_positive = bool(payload.get("enabled"))
            if not (self.debug_wakeword_saving or self.capture_wakeword_positive):
                self._wakeword_debug_frames = []
                self._wakeword_peak_score = 0.0

        elif msg.topic == "jarvis/sys/audio_process":
            if payload.get("state") == "idle":
                self.is_processing = False

        elif msg.topic == "jarvis/sys/tts_state":
            state = payload.get("state")
            self.is_processing = False
            if state == "active":
                self.tts_busy = True
                self.tts_lock_time = time.time()
                if self.bargein_hold_until <= time.time():
                    self._echo_samples = []
                    self._barge_ring.clear()
                    self._barge_hits = 0
            elif state == "idle":
                self.tts_busy = False
                if time.time() < self.bargein_hold_until:
                    # The user interrupted: a recording is already starting from the cleaned audio, so
                    # don't reset the wake word model or drain the mic stream underneath it.
                    logging.info("TTS stopped by the user. Listening.")
                    self._echo_samples = []
                    self._interrupted = False
                else:
                    self._finish_echo_measurement()
                    self.oww_model.reset()
                    self.pre_speech_buffer.clear()
                    self.vad_hangtime = 0

                    try:
                        available = self.mic_stream.get_read_available()
                        if available > 0: self.mic_stream.read(available, exception_on_overflow=False)
                    except Exception: pass

                    logging.info("TTS pipeline clear. Releasing microphone lock.")
        
        elif msg.topic == "jarvis/sys/whisper_state":
            if payload.get("state") == "ready":
                self.system_ready = True
                logging.info("Whisper Engine handshake received. Unlocking microphone.")
                
        elif msg.topic == "jarvis/sys/mic_open" or action == "open_window":
            self.pending_active_window = True

        elif action in ("close_window", "cancel"):
            # close_window: the rest of a cut-off command already arrived, so the window held open for it is not needed.
            # cancel: a dialogue context ended (or the daemon is about to speak), so nothing is being waited for any more.
            self.pending_active_window = False
            self.active_window_end = 0.0
            if action == "cancel":
                self.awaiting_reply = False

        elif action == "ptt_start":
            if self.tts_busy:
                self._interrupt_speech()          # pressing the key while JARVIS talks cuts it off
            self.ptt_active = True
            self.pending_active_window = True
            logging.info("PTT Started - Forcing active listening.")
            
        elif action == "ptt_stop":
            self.ptt_active = False
            logging.info("PTT Stopped.")
            
        elif action == "ptt_toggle":
            self.ptt_active = not self.ptt_active
            if self.ptt_active:
                if self.tts_busy:
                    self._interrupt_speech()
                self.pending_active_window = True
                logging.info("PTT Toggled ON - Forcing active listening.")
            else:
                logging.info("PTT Toggled OFF.")
            
        elif action == "request_reply" and time.time() < self.bargein_hold_until:
            logging.info("Follow-up window skipped: the user interrupted the reply.")

        elif action == "request_reply":
            self.tts_busy = False
            self.awaiting_reply = True
            self.ambient_noise_buffer.clear()
            self.oww_model.reset()
            self.pre_speech_buffer.clear()
            self.vad_hangtime = 0
            
        elif action == "attention_on":
            self.attention_mode = True
            self.ambient_noise_buffer.clear()
            self.oww_model.reset()
            self.pre_speech_buffer.clear()
            self.vad_hangtime = 0
            
        elif action == "attention_off":
            self.attention_mode = False
            logging.info("Attention Mode DEACTIVATED.")

        elif action == "set_input_device":
            self.target_input_device = payload.get("device_name")
            self.pending_input_device_change = True
            logging.info(f"Input device change requested: {self.target_input_device or 'System Default'}")

    def _publish(self, topic: str, payload: Any) -> None:
        try:
            data = json.dumps(payload) if isinstance(payload, dict) else payload
            self.mqtt.publish(topic, data)
        except Exception as e:
            logging.warning(f"MQTT Publish Error on '{topic}': {e}")

    def _calculate_thresholds(self) -> Tuple[float, float, float]:
        if len(self.ambient_noise_buffer) > 10:
            true_background = list(self.ambient_noise_buffer)[:-5]
            raw_baseline = float(np.percentile(true_background, 75))
            noise_std = float(np.std(true_background))
        else:
            raw_baseline = float(np.percentile(self.ambient_noise_buffer, 75)) if self.ambient_noise_buffer else float(self.MIN_BASELINE)
            noise_std = 0.0
            
        baseline = max(raw_baseline, self.MIN_BASELINE)
        
        # Dynamic gap scaling based on how loud the mic naturally is
        # Quiet mics get tighter gaps so they can still capture audio.
        # Loud mics scale up to the user's custom high buffers to prevent random noise.
        loudness_factor = min(max((raw_baseline - 300.0) / 1700.0, 0.0), 1.0)
        
        base_act_mod = 1.15
        # Silence-cutoff margin above baseline in quiet rooms.
        base_sil_mod = 1.10
        
        act_mod = base_act_mod + (loudness_factor * (self.VOICE_ACT_BUFFER - base_act_mod))
        sil_mod = base_sil_mod + (loudness_factor * (self.SILENCE_CUT_BUFFER - base_sil_mod))
        
        # Increase gap slightly if the background noise is erratic (high variance)
        cv = (noise_std / raw_baseline) if raw_baseline > 0 else 0
        if cv > 0.1:
            act_mod += min((cv - 0.1) * 0.5, 0.2)
            sil_mod += min((cv - 0.1) * 0.3, 0.15)
            
        ceil_mod = self.MAX_CEILING_BUFFER
        
        if self.attention_mode:
            act_mod *= self.attention_multiplier
            sil_mod *= self.attention_multiplier
            ceil_mod *= self.attention_multiplier
            
        activation = min(baseline * act_mod, baseline * ceil_mod)
        silence = min(baseline * sil_mod, baseline * ceil_mod)
        
        return baseline, activation, silence

    def _record_command(self, act_thresh: float, sil_thresh: float, bypass_wakeword: bool, pass_pre_frames: list = None, is_already_speaking: bool = False, wakeword_triggered: bool = False) -> str:
        if self.tts_busy: 
            if not self.attention_mode: self._publish("jarvis/sys/mic_state", {"state": "idle"})
            return ""

        # --- Dynamic wait limit for standalone wake words ---
        if wakeword_triggered and not is_already_speaking:
            # 0.8s was shorter than the natural beat after "Jarvis": the command that followed was lost and a
            # "How can I help?" played over it.
            wait_limit = self.vad_cfg["wake_wait_ms"] / 1000.0
        elif bypass_wakeword:
            wait_limit = 5.0
        else:
            wait_limit = self.INITIAL_SILENCE_SECONDS
        
        if not self.attention_mode:
            logging.info(f"LISTENING... (Trigger: >{act_thresh:.0f} | Cutoff: <{sil_thresh:.0f} | Timeout: {wait_limit}s)")
            self._publish("jarvis/sys/mic_state", {"state": "listening"})
        
        frames = pass_pre_frames if pass_pre_frames else []
        max_chunks = int(self.RATE / self.CHUNK * self.MAX_RECORD_SECONDS)
        silence_limit_chunks = int(self.RATE / self.CHUNK * self.SILENCE_LIMIT_SECONDS)
        wait_limit_chunks = int(self.RATE / self.CHUNK * wait_limit)
        
        wait_counter = 0
        silence_window: Deque[int] = collections.deque(maxlen=silence_limit_chunks)
        started_speaking = is_already_speaking
        
        last_rms = 0
        last_voice_t = None  # last chunk at/above the silence cutoff, for the latency trace
        flatline_counter = 0
        FLATLINE_LIMIT_CHUNKS = int(self.RATE / self.CHUNK * 1.5)
        was_ptt = getattr(self, "ptt_active", False)

        # Neural endpointing (Silero) when available: the command ends after `end_silence_ms` of
        # non-speech, instead of waiting for the volume to stay under a threshold for ~2s.
        endpointer, ep_state = None, None
        speech_levels: list = []
        if self.vad is not None:
            self.vad.reset()
            thr = self.vad_cfg["speech_threshold"]
            endpointer = Endpointer(chunk_s=self.CHUNK / self.RATE,
                                    end_silence_s=self.vad_cfg["end_silence_ms"] / 1000.0,
                                    wait_s=wait_limit, speech_on=thr, speech_off=max(0.1, thr - 0.15),
                                    already_speaking=is_already_speaking)

        try:
            available = self.mic_stream.get_read_available()
            if available > 0: self.mic_stream.read(available, exception_on_overflow=False)
        except Exception: pass

        for _ in range(max_chunks):
            # --- FIX: Ensure we reset mic_state to idle if interrupted by TTS ---
            if self.tts_busy: 
                if not self.attention_mode: self._publish("jarvis/sys/mic_state", {"state": "idle"})
                return ""

            data = self._read_chunk()
            audio_chunk = self._clean(np.frombuffer(data, dtype=np.int16))
            frames.append(audio_chunk)
            
            audio_float = audio_chunk.astype(np.float32)
            vad_audio = np.append(audio_float[0], audio_float[1:] - 0.95 * audio_float[:-1])
            raw_rms = np.sqrt(np.mean(np.square(vad_audio)))
            rms = ((raw_rms / 500.0) ** 1.5) * 500.0 if raw_rms > 0 else 0
            
            bar_length = int(max(0, min(rms / 100, 40))) 
            meter = "█" * bar_length + "-" * (40 - bar_length)
            self._publish("jarvis/sys/volume", {
                "rms": int(rms),
                "bar": meter,
                "status": "RECORDING"
            })
            
            if endpointer is not None:
                prob = self.vad.process(audio_chunk)
                if getattr(self, "ptt_active", False):
                    endpointer.hold()
                    ep_state = Endpointer.SPEAKING
                else:
                    ep_state = endpointer.update(prob)
                if endpointer.started and not started_speaking:
                    started_speaking = True
                    if not self.attention_mode:
                        self._publish("jarvis/sys/mic_state", {"state": "recording"})
                if endpointer.in_speech:
                    last_voice_t = time.time()
                    speech_levels.append(self._plain_rms(audio_chunk))
            elif not started_speaking:
                if rms > act_thresh:
                    started_speaking = True
                    silence_window.clear()
                    if not self.attention_mode:
                        self._publish("jarvis/sys/mic_state", {"state": "recording"})
                else:
                    wait_counter += 1
            else:
                rms_delta = abs(rms - last_rms)

                if rms_delta < (act_thresh * 0.15):
                    flatline_counter += 1
                else:
                    flatline_counter = 0

                silence_window.append(1 if rms < sil_thresh else 0)
                if rms >= sil_thresh:
                    last_voice_t = time.time()

            if getattr(self, "ptt_active", False):
                started_speaking, flatline_counter = True, 0
                silence_window.clear()
                was_ptt = True
            elif was_ptt:
                logging.info("PTT Released -> Breaking recording loop.")
                break

            last_rms = rms

            if endpointer is not None:
                command_ended = ep_state == Endpointer.END
                timed_out = ep_state == Endpointer.TIMEOUT
                reason = "Silence (VAD)"
            else:
                is_silent = (
                    len(silence_window) >= silence_limit_chunks
                    and (sum(silence_window) / len(silence_window)) >= self.SILENCE_RATIO_THRESHOLD
                )
                command_ended = started_speaking and (is_silent or flatline_counter >= FLATLINE_LIMIT_CHUNKS)
                timed_out = not started_speaking and wait_counter >= wait_limit_chunks
                reason = "Silence" if is_silent else "Volume Flatline"

            if command_ended:
                if not self.attention_mode:
                    logging.info(f"{reason} Detected! Audio captured.")
                break

            if timed_out:
                if frames and wakeword_triggered:
                    if not self.attention_mode: 
                        logging.info("Standalone wake word timeout. BYPASSING WHISPER.")
                    self._publish("jarvis/sys/mic_state", {"state": "idle"})
                    return "hey jarvis"
                else:
                    if not self.attention_mode: 
                        logging.warning("No voice detected. Closing mic.")
                    self._publish("jarvis/sys/mic_state", {"state": "idle"})
                    return ""
                
        if len(speech_levels) >= 4:
            self.guard.note_voice(float(np.median(speech_levels)))   # how loud this user's commands are

        final_audio = np.concatenate(frames).astype(np.float32) / 32768.0
        audio_b64 = base64.b64encode(final_audio.tobytes()).decode('utf-8')
        
        t_dispatch = self._last_dispatch = time.time()
        self._publish("jarvis/sys/audio_process", {
            "audio_b64": audio_b64,
            "trace": {"t_speech_end": last_voice_t or t_dispatch, "t_dispatch": t_dispatch},
        })
        logging.info("Audio buffer dispatched to Inference Engine.")
        
        self.is_processing = True
        self.processing_timer = time.time()
        self._publish("jarvis/sys/mic_state", {"state": "processing"}) 
        
        return ""

    def _flush_buffer(self):
        try:
            available = self.mic_stream.get_read_available()
            if available > 0:
                self.mic_stream.read(available, exception_on_overflow=False)
        except Exception:
            pass

    def _write_wakeword_frames_to_wav(self, dest_dir: str, filename: str) -> str:
        dest_dir = os.path.abspath(dest_dir)
        os.makedirs(dest_dir, exist_ok=True)
        path = os.path.join(dest_dir, filename)
        audio = np.concatenate(self._wakeword_debug_frames)
        with wave.open(path, 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.RATE)
            wf.writeframes(audio.astype(np.int16).tobytes())
        return path

    def _save_wakeword_debug_clip(self) -> None:
        """Dumps every chunk fed to the wake word model during one
        activation attempt to a WAV, so it can be inspected or replayed
        offline -- wake word audio otherwise never touches disk, unlike
        PTT/dispatched commands. Gated by debug_wakeword_saving."""
        try:
            scratch_dir = os.path.join(self.base_dir, "..", "data", "scratch")
            path = self._write_wakeword_frames_to_wav(scratch_dir, f"wakeword_debug_{int(time.time()*1000)}.wav")
            logging.debug(f"[WAKEWORD] Saved debug clip: {path}")
        except Exception as e:
            logging.warning(f"[WAKEWORD] Failed to save debug clip: {e}")

    def _save_wakeword_positive_clip(self) -> None:
        """Saves a genuine successful trigger's audio as a labeled positive
        example for future wake-word model retraining. Gated by
        capture_wakeword_positive on the Debug tab."""
        try:
            capture_dir = os.path.join(self.base_dir, "..", "data", "training_capture", "wakeword_positive")
            path = self._write_wakeword_frames_to_wav(capture_dir, f"wakeword_positive_{int(time.time()*1000)}.wav")
            logging.debug(f"[WAKEWORD] Saved training-positive clip: {path}")
        except Exception as e:
            logging.warning(f"[WAKEWORD] Failed to save training-positive clip: {e}")

    def _open_stream(self, device_name: Optional[str]) -> None:
        from utils.clAudioDevices import resolve_capture_device_index
        idx = resolve_capture_device_index(self.audio, device_name)
        open_kwargs = dict(format=self.FORMAT, channels=self.CHANNELS,
                            input=True, input_device_index=idx) if idx is not None else \
                      dict(format=self.FORMAT, channels=self.CHANNELS, input=True)

        try:
            # Most devices accept 16kHz directly -- try it first so the
            # common case never pays for resampling.
            with silence_c_errors():
                self.mic_stream = self.audio.open(rate=self.RATE, frames_per_buffer=self.CHUNK, **open_kwargs)
            self.native_rate = self.RATE
            self.native_chunk = self.CHUNK
        except OSError:
            # WASAPI rejects 16kHz on some devices -- open native rate, resample in _read_chunk().
            native_rate = int(self.audio.get_device_info_by_index(idx)["defaultSampleRate"]) if idx is not None \
                else int(self.audio.get_default_input_device_info()["defaultSampleRate"])
            native_chunk = int(round(self.CHUNK * native_rate / self.RATE))
            with silence_c_errors():
                self.mic_stream = self.audio.open(rate=native_rate, frames_per_buffer=native_chunk, **open_kwargs)
            self.native_rate = native_rate
            self.native_chunk = native_chunk
            logging.warning(f"Device does not support {self.RATE}Hz directly; capturing at {native_rate}Hz and resampling.")

        self._resample_tail = None  # new stream -- no valid history to carry into the first resample call

    def _read_chunk(self, exception_on_overflow: bool = False) -> bytes:
        """Reads exactly self.CHUNK samples at self.RATE (16kHz), resampling
        from the stream's actual native rate first if _open_stream had to
        fall back to one (see above).

        Resampling each chunk in isolation would restart resample_poly's
        anti-aliasing filter cold at every ~80ms chunk boundary, stamping a
        discontinuity into the output every single chunk -- invisible to a
        coarse RMS/level meter (so the mic still looks fine), but severe
        enough at the spectral level to make Whisper hallucinate on
        otherwise-clean speech. Carrying a short tail of raw samples across
        calls (classic overlap-discard) gives the filter real context at
        each boundary instead."""
        raw = self.mic_stream.read(self.native_chunk, exception_on_overflow=exception_on_overflow)
        if self.native_rate == self.RATE:
            return raw
        import scipy.signal
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32)

        overlap = max(1, self.native_rate // 50)  # ~20ms of prior context
        tail = self._resample_tail if self._resample_tail is not None else np.zeros(overlap, dtype=np.float32)
        overlap_out = int(round(len(tail) * self.RATE / self.native_rate))

        resampled = scipy.signal.resample_poly(np.concatenate([tail, audio]), self.RATE, self.native_rate)
        resampled = resampled[overlap_out:]
        self._resample_tail = audio[-overlap:]

        if len(resampled) < self.CHUNK:
            resampled = np.pad(resampled, (0, self.CHUNK - len(resampled)))
        elif len(resampled) > self.CHUNK:
            resampled = resampled[:self.CHUNK]
        return np.clip(resampled, -32768, 32767).astype(np.int16).tobytes()

    def _switch_input_device(self, device_name: Optional[str]) -> None:
        try:
            if self.mic_stream is not None:
                self.mic_stream.stop_stream()
                self.mic_stream.close()
            self._open_stream(device_name)
            logging.info(f"Input device switched to: {device_name or 'System Default'}")
        except Exception as e:
            logging.error(f"Failed to switch input device to '{device_name}': {e}")
            self._open_stream(None)

        # Room acoustics changed with the new mic -- old thresholds/state no longer apply.
        self.ambient_noise_buffer.clear()
        self.fast_ema = None
        self.slow_ema = None
        self.oww_model.reset()
        self.pre_speech_buffer.clear()
        self.ring_buffer.clear()
        self.vad_hangtime = 0

    def listen(self) -> None:
        self._open_stream(self.target_input_device)

        import time
        logging.info("Waiting for Ecosystem (Whisper) to come online...")
        
        while not self.system_ready:
            self._flush_buffer() # Keep clearing the mic so we don't build up a massive delay
            time.sleep(0.2)
        
        logging.info(f"--- SYSTEM READY: Listening for '{self.target_word}' ---")
        self._publish("jarvis/sys/module_ready", {"module": "mic"})

        while True:
            if self.pending_input_device_change:
                self.pending_input_device_change = False
                self._switch_input_device(self.target_input_device)
                continue

            if self.tts_busy:
                # The lock is a safety net for a lost "idle"; a long reply that is still playing keeps it.
                if hasattr(self, 'tts_lock_time') and (time.time() - self.tts_lock_time) > 15.0 \
                        and not self.ref.active(time.time(), tail=1.0):
                    self.tts_busy = False
                    self.tts_queue_count = 0
                    continue

                if self.barge_cfg["enabled"] and not self.ptt_active:
                    try:
                        self._barge_in_step()
                        continue
                    except Exception as e:
                        logging.warning(f"Barge-in listening failed ({e}); not listening while JARVIS speaks.")
                        self.barge_cfg["enabled"] = False

                try:
                    available = self.mic_stream.get_read_available()
                    if available > 0: self.mic_stream.read(available, exception_on_overflow=False)
                except Exception: pass
                time.sleep(0.1)
                continue

            if self.pending_active_window:
                self.active_window_end = time.time() + 7.0
                self.pending_active_window = False 

            audio_data = np.frombuffer(self._read_chunk(), dtype=np.int16)
            self.ring_buffer.append(audio_data)
            
            audio_float = audio_data.astype(np.float32)
            
            # 1. High-Pass Filter (Removes bass/thumps below ~300Hz)
            hp_audio = np.append(audio_float[0], audio_float[1:] - 0.95 * audio_float[:-1])

            # 2. Low-Pass Filter (Removes cymbals/high-freq noise above ~3000Hz)
            vad_audio = np.append(hp_audio[0], 0.6 * hp_audio[1:] + 0.4 * hp_audio[:-1])

            raw_rms = np.sqrt(np.mean(np.square(vad_audio)))
            # Exponential expansion (noise gate)
            current_rms = ((raw_rms / 500.0) ** 1.5) * 500.0 if raw_rms > 0 else 0
            self.ambient_noise_buffer.append(current_rms)
            
            if self.fast_ema is None:
                self.fast_ema = current_rms
                self.slow_ema = current_rms
            else:
                self.fast_ema = 0.2 * current_rms + 0.8 * self.fast_ema
                self.slow_ema = 0.01 * current_rms + 0.99 * self.slow_ema
                
            bar_length = int(max(0, min(current_rms / 100, 40))) 
            meter = "█" * bar_length + "-" * (40 - bar_length)
            
            status_tag = "STANDARD"
            if self.attention_mode: status_tag = "ATTENTION"
            elif self.awaiting_reply: status_tag = "REPLY"
            elif time.time() < self.active_window_end: status_tag = "ACTIVE_WIN"
            
            b_noise, a_thresh, s_thresh = self._calculate_thresholds()
            if current_rms <= a_thresh:
                self.ambient_plain = 0.98 * self.ambient_plain + 0.02 * self._plain_rms(audio_data)

            # Fallback: Unlock if Whisper/Daemon crashes and never responds for 15 seconds
            if self.is_processing and (time.time() - self.processing_timer > 15.0):
                self.is_processing = False
                self._publish("jarvis/sys/mic_state", {"state": "idle"})

            if not self.is_processing:
                now = time.time()
                is_speaking = current_rms > a_thresh
                publish_interval = 0.08 if is_speaking else 0.33
                
                if (now - self.last_vol_publish > publish_interval):
                    self._publish("jarvis/sys/volume", {
                        "rms": int(current_rms),
                        "bar": meter,
                        "status": status_tag,
                        "b_noise": int(b_noise),
                        "a_thresh": int(a_thresh),
                        "s_thresh": int(s_thresh)
                    })
                    self.last_vol_publish = now
            
            is_active_window = time.time() < self.active_window_end
            bypass_wakeword = self.attention_mode or self.awaiting_reply or is_active_window
            
            voice_triggered = (self.attention_mode and (current_rms > a_thresh)) or self.awaiting_reply or is_active_window
            wakeword_triggered = False

            if not bypass_wakeword:
                model_ran = False
                capture_frames = self.debug_wakeword_saving or self.capture_wakeword_positive
                if current_rms > a_thresh:
                    if self.debug_wakeword_logging and self.vad_hangtime <= 0:
                        logging.debug(f"[WAKEWORD] Activation threshold crossed: rms={current_rms:.0f} > thresh={a_thresh:.0f}")
                    self.vad_hangtime = 15
                    while self.pre_speech_buffer:
                        pre_chunk = self.pre_speech_buffer.popleft()
                        if capture_frames:
                            self._wakeword_debug_frames.append(pre_chunk)
                        self.oww_model.predict(pre_chunk)
                    if capture_frames:
                        self._wakeword_debug_frames.append(audio_data)
                    self.oww_model.predict(audio_data)
                    model_ran = True

                elif self.vad_hangtime > 0:
                    self.vad_hangtime -= 1
                    if capture_frames:
                        self._wakeword_debug_frames.append(audio_data)
                    self.oww_model.predict(audio_data)
                    model_ran = True

                else:
                    # Only worth saving if the model saw something even faintly
                    # wake-word-like -- pure noise (keyboard clicks, etc.) that
                    # never nudges the score at all has no diagnostic value.
                    if self.debug_wakeword_saving and self._wakeword_debug_frames and self._wakeword_peak_score >= 0.01:
                        self._save_wakeword_debug_clip()
                    self._wakeword_debug_frames = []
                    self._wakeword_peak_score = 0.0
                    self.pre_speech_buffer.append(audio_data)
                    self.oww_model.reset()

                if model_ran:
                    for mdl in self.oww_model.prediction_buffer.keys():
                        score = list(self.oww_model.prediction_buffer[mdl])[-1]
                        self._wakeword_peak_score = max(self._wakeword_peak_score, score)
                        if self.debug_wakeword_logging:
                            logging.debug(f"[WAKEWORD] '{mdl}' raw score: {score:.5f}")
                        if score > 0.5:
                            if self._just_dispatched():          # a late second hit on the command just sent: not a new "Jarvis"
                                self.oww_model.reset()
                                self._wakeword_debug_frames = []
                                break
                            wakeword_triggered = True
                            if self.capture_wakeword_positive and self._wakeword_debug_frames:
                                self._save_wakeword_positive_clip()
                            self._wakeword_debug_frames = []
                            break
            
            forced, self._forced_wake = self._forced_wake, None
            if forced is not None:
                wakeword_triggered = True

            if wakeword_triggered or voice_triggered:
                if not self.attention_mode: logging.info("\n")
                
                if wakeword_triggered:
                    logging.info("="*50)
                    logging.info("WAKE WORD DETECTED!")
                    
                if self.awaiting_reply: self.awaiting_reply = False
                if is_active_window: self.active_window_end = 0.0
                
                if forced is None and len(self.ambient_noise_buffer) < 5:   # (never eat the start of an interrupting command)
                    try:
                        available = self.mic_stream.get_read_available()
                        if available > 0: self.mic_stream.read(available, exception_on_overflow=False)
                        for _ in range(5):
                            data = self._read_chunk()
                            audio_float = np.frombuffer(data, dtype=np.int16).astype(np.float32)
                            vad_audio = np.append(audio_float[0], audio_float[1:] - 0.95 * audio_float[:-1])
                            raw_rms = np.sqrt(np.mean(np.square(vad_audio)))
                            chunk_rms = ((raw_rms / 500.0) ** 1.5) * 500.0 if raw_rms > 0 else 0
                            self.ambient_noise_buffer.append(chunk_rms)
                    except Exception: pass

                b_noise, a_thresh, s_thresh = self._calculate_thresholds()
                
                if not self.attention_mode:
                    logging.info(f"Room Baseline: {b_noise:.0f} | Activate: {a_thresh:.0f} | Silence: {s_thresh:.0f}")
                    
                pass_pre_frames = []
                is_already_speaking = False
                
                if wakeword_triggered or current_rms > a_thresh:
                    # After an interruption: the cleaned audio around the trigger, plus the chunk just read.
                    pass_pre_frames = (list(forced) + [self._clean(audio_data)]) if forced is not None else list(self.ring_buffer)
                    
                    # If they are actively talking right now, tell the recorder not to wait for new audio
                    if current_rms > a_thresh:
                        is_already_speaking = True
                    
                command_text = self._record_command(a_thresh, s_thresh, bypass_wakeword, pass_pre_frames, is_already_speaking, wakeword_triggered)
                
                if command_text:
                    self._publish("jarvis/sensor/voice", command_text)
                    self._last_dispatch = time.time()

                if not self.attention_mode: logging.info("="*50 + "\n")
                
                self.oww_model.reset()
                self.ambient_noise_buffer.clear()
                self.pre_speech_buffer.clear()
                self.ring_buffer.clear()
                self.vad_hangtime = 0
                
                # --- Explicit buffer flush with a tiny delay to ignore physical volume bumps ---
                time.sleep(0.15)
                self._flush_buffer()

    def shutdown(self) -> None:
        if self.mic_stream is not None:
            self.mic_stream.stop_stream()
            self.mic_stream.close()
        self.audio.terminate()
        self.mqtt.loop_stop()
        self.mqtt.disconnect()

def main():
    try:
        sensor = VoiceSensor(target_word="hey_jarvis")
        sensor.listen()
    except KeyboardInterrupt:
        logging.info("MANUAL SHUTDOWN TRIGGERED...")
    finally:
        if 'sensor' in locals(): sensor.shutdown()

if __name__ == "__main__":
    main()