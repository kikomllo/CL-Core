import pytest
import os
import sys
import json
import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
from clDaemon import CentralDaemon

@pytest.fixture
def daemon(mocker):
    # These tests exercise the fuzzy-routing/dialogue-state layer, not the SLM itself (that's
    # tests/test_clSLM.py) -- constructing the real engines would load actual GGUF models via
    # llama.cpp on every test. That's slow even when it works, and on a machine with no GPU
    # (core.json defaults to gpu_layers: -1) it can hang instead of erroring, taking the whole
    # suite down with it. A disabled stub keeps `daemon.slm`/`daemon.reply_slm` real objects
    # (`.enabled` is False, `parse_intent_async`/`generate_reply_async` are AsyncMocks) so a test
    # that wants SLM behavior can still patch/await them, same as it could on the real thing.
    def fake_slm(core_config):
        engine = MagicMock(enabled=False)
        engine.parse_intent_async = AsyncMock(return_value=None)
        engine.generate_reply_async = AsyncMock(return_value=None)
        return engine
    mocker.patch("clDaemon.SLMInferenceEngine", side_effect=fake_slm)
    mocker.patch("clDaemon.ReplySLMEngine", side_effect=fake_slm)
    d = CentralDaemon()
    # Several settings-toggle code paths (silent_mode, enable_followup, ecosystem_state)
    # persist to the real config/core.json via this call -- stub it out so exercising
    # those paths in a test can't leave the real config mutated on disk.
    d.loader.update_json_atomic = MagicMock()
    d.silent_mode = False          # a machine's saved silent mode must not decide whether a test hears a reply
    return d

class TestDaemonCoreLogic:
    """Core NLP pipeline tests: typos, filler words, pluralization, and subsets."""

    @pytest.mark.parametrize("spoken_text, expected_action, variable_key, variable_value", [
        # --- 1. SPOTIFY SPECIFICITY & PLURALIZATION ---
        ("play my playlists chill vibes", "play", "playlist_name", "chill vibes"),
        ("play the playlist Meet the makers", "play", "playlist_name", "meet the makers"),
        ("play shape of you by ed sheeran", "play", "track_name", "shape of you"),
        ("resume the music please", "play", None, None),
        ("play the next song", "next", None, None),
        ("go back a song", "previous", None, None),
        ("rewind the song", "rewind", None, None),
        ("switch music to this device", "transfer_here", None, None),
        ("move the music to this computer", "transfer_here", None, None),

        # --- 2. SMART LIGHTING ---
        ("turn the lights on", "on", None, None),
        ("kill the lights", "off", None, None),
        ("toggle the light", "toggle", None, None),
        ("set the light to crimson red please", "on", "color", "crimson red"),
        ("make it ocean blue in here", "on", "color", "ocean blue"),
        ("set the light to light blue", "on", "color", "light blue"),

        # Integer Extraction
        ("dim the light to 45 percent", "on", "lum", 45),
        ("make the lights 100 percent.", "on", "lum", 100),
        ("plz set brightness to 75 percent.", "on", "lum", 75),

        # Relative brightness (must not collide with the absolute {lum} templates above)
        ("lower the brightness", "brightness_down", None, None),
        ("increase the brightness", "brightness_up", None, None),
        ("make it dimmer", "brightness_down", None, None),
        ("make it brighter", "brightness_up", None, None),

        # --- 3. SYSTEM MODULES & VARIABLES ---
        ("enter attention mode", "attention_on", None, None),
        ("exit work mode", "attention_off", None, None),
        ("start discovery mode", "discover", None, None),

        # --- 4. FUZZY FORGIVENESS & INTERNAL GRAMMAR ---
        ("playy some jazz", "play", "search_query", "jazz"),
        ("switch the lightssss", "toggle", None, None),
        ("set volume to 22 percentt", "volume", "volume", 22),
        ("play the track dancing in the dark please", "play", "track_name", "dancing in the dark"),
    ])
    @pytest.mark.asyncio
    async def test_single_intent_routing(self, daemon, spoken_text, expected_action, variable_key, variable_value):
        intents, _ = await daemon.route_voice_command(spoken_text)
        
        assert len(intents) == 1, f"Expected 1 intent for '{spoken_text}', got {len(intents)}"
        payload, topic = intents[0]
        
        assert payload.get("action") == expected_action, f"Action mismatch for '{spoken_text}'"
        
        if variable_key:
            assert variable_key in payload, f"Missing variable '{variable_key}' in payload"
            assert payload[variable_key] == variable_value, f"Value mismatch for '{variable_key}'"

    # system_restart_module/system_restart_all have no action_args in intents.json,
    # so their payloads never carry an "action" key -- checked via action_id instead
    # of the generic action-field pattern test_single_intent_routing above uses.
    @pytest.mark.asyncio
    @pytest.mark.parametrize("spoken_text, expected_target", [
        ("restart module voice sensor", "voice sensor"),
        ("reboot the spotify service", "spotify"),
    ])
    async def test_restart_module_routing(self, daemon, spoken_text, expected_target):
        intents, _ = await daemon.route_voice_command(spoken_text)
        assert len(intents) == 1
        payload, action_id = intents[0]
        assert action_id == "system.restart_module"
        assert payload.get("target") == expected_target

    @pytest.mark.asyncio
    async def test_restart_all_exact_template_match(self, daemon):
        intents, _ = await daemon.route_voice_command("restart the framework")
        assert len(intents) == 1
        assert intents[0][1] == "system.restart_all"

    @pytest.mark.asyncio
    async def test_noise_after_a_real_command_does_not_repeat_it(self, daemon):
        """A garbled/noise follow-up transcription must not get handed to
        Smart-Path with dialogue history in its prompt -- that combination
        tends to just repeat the prior action instead of recognizing there's
        nothing to do (see: a real 'lower the brightness' followed by a
        misheard 'nothing things' re-triggering the same brightness_down)."""
        first_intents, _ = await daemon.route_voice_command("lower the brightness")
        assert len(first_intents) == 1

        noise_intents, _ = await daemon.route_voice_command("nothing things")
        assert noise_intents == []

    @pytest.mark.asyncio
    async def test_smart_path_timeout_falls_back_instead_of_hanging(self, daemon, mocker):
        """An unbounded await on the Smart-Path call would strand the whole
        voice command with no response at all (e.g. if a model is still
        loading/downloading) -- it must time out and fall back instead."""
        mocker.patch.object(daemon.slm, "parse_intent_async", new=AsyncMock(side_effect=asyncio.TimeoutError()))

        intents, _ = await daemon.route_voice_command("turn on the kitchen light and play some jazz")

        assert isinstance(intents, list)

class TestDaemonStateTraps:
    """Tests context-aware locks that override standard NLP routing using the new Unified State Machine."""

    @pytest.mark.asyncio
    async def test_global_abort_trap(self, daemon):
        intents, _ = await daemon.route_voice_command("abort sequence")
        assert len(intents) == 1
        assert intents[0][0]["action"] == "abort"
        assert intents[0][1] == "system.abort"
        assert daemon.active_context["type"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("phrase", ["abort", "cancel that", "stop", "never mind", "abort sequence"])
    async def test_bare_abort_phrases_still_abort(self, daemon, phrase):
        intents, _ = await daemon.route_voice_command(phrase)
        assert intents[0][1] == "system.abort"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("phrase", [
        "cancel all alarms", "cancel reminder", "cancel reminder and remind me in 10 minutes", "stop the music",
    ])
    async def test_a_command_containing_an_abort_word_is_not_swallowed_as_an_abort(self, daemon, phrase):
        """Live bug: 'cancel reminder and remind me in 10 minutes' was aborted (nothing happened) because the global
        abort check looked for the word anywhere in the sentence, before any intent could match."""
        intents, _ = await daemon.route_voice_command(phrase)
        assert all(action_id != "system.abort" for _, action_id in intents)

    @pytest.mark.asyncio
    async def test_spotify_choice_trap(self, daemon):
        daemon.active_context = {"type": "spotify_choice", "expires_at": time.time() + 20.0}
        intents, _ = await daemon.route_voice_command("3")

        assert len(intents) == 1
        assert intents[0][1] == "spotify.control"
        assert intents[0][0] == {"action": "play_choice", "choice_index": 3}
        assert daemon.active_context["type"] is None

    @pytest.mark.asyncio
    async def test_discovery_choice_trap(self, daemon):
        daemon.active_context = {"type": "discovery_choice", "expires_at": time.time() + 20.0}
        intents, _ = await daemon.route_voice_command("1")

        assert len(intents) == 1
        assert intents[0][1] == "system.discovery"
        assert intents[0][0] == {"action": "save_discovery", "index": 1}
        assert daemon.active_context["type"] is None

    @pytest.mark.asyncio
    async def test_claude_reply_trap_bypasses_ask_claude_prefix(self, daemon):
        """Once Claude has asked a question and reopened the mic for its own
        answer, the reply must go straight back to Claude without needing
        the 'ask claude' prefix again -- that prefix is only for starting a
        conversation, not for continuing one already in progress."""
        daemon.active_context = {"type": "claude_reply", "expires_at": time.time() + 30.0}
        intents, _ = await daemon.route_voice_command("yes it's working great")

        assert len(intents) == 1
        assert intents[0][1] == "claude.ask"
        assert intents[0][0] == {"text": "yes its working great"}
        assert daemon.active_context["type"] is None

    @pytest.mark.asyncio
    async def test_claude_reply_trap_still_honors_abort(self, daemon):
        daemon.active_context = {"type": "claude_reply", "expires_at": time.time() + 30.0}
        intents, _ = await daemon.route_voice_command("nevermind")

        assert len(intents) == 1
        assert intents[0][1] == "system.abort"
        assert daemon.active_context["type"] is None

    @pytest.mark.asyncio
    async def test_speak_with_claude_session_arms_claude_reply_context(self, daemon, mock_mqtt, message_stream):
        """The claude_session flag on system.speak is what tells the daemon
        the upcoming mic-open is for a Claude conversation reply, not a
        normal followup -- it must set active_context accordingly once
        request_reply is also true."""
        mock_mqtt.messages = message_stream([
            ("jarvis/sys/speak", json.dumps({"text": "Anything else?", "request_reply": True, "claude_session": True})),
        ])

        await daemon.run()

        assert daemon.active_context["type"] == "claude_reply"

    @pytest.mark.asyncio
    async def test_speak_without_claude_session_does_not_arm_claude_reply(self, daemon, mock_mqtt, message_stream):
        """A normal request_reply followup (no claude_session flag) must not
        accidentally route the user's next utterance to Claude."""
        mock_mqtt.messages = message_stream([
            ("jarvis/sys/speak", json.dumps({"text": "Anything else?", "request_reply": True})),
        ])

        await daemon.run()

        assert daemon.active_context["type"] != "claude_reply"


class TestDaemonMQTTIntegration:
    """Tests the decoupled boundaries using pytest-mock async streams."""
    
    @pytest.mark.asyncio
    async def test_intent_shadowing_and_merging(self, daemon, mock_mqtt, message_stream):
        """Tests that multiple conflicting instructions merge into a single payload."""
        
        voice_payload = "set the desk light to 50 percent and actually make it red"
        
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", voice_payload)
        ])
        
        await daemon.run()
        
        publish_calls = mock_mqtt.publish.call_args_list
        light_calls = [call for call in publish_calls if call[0][0] == "home/room/all/set"]
        
        assert len(light_calls) == 1, "Daemon failed to shadow/merge intents; published multiple times."
        
        sent_payload = json.loads(light_calls[0][0][1])
        assert sent_payload["action"] == "on"
        assert sent_payload["lum"] == 50
        assert sent_payload["color"] == "red"

    @pytest.mark.asyncio
    async def test_reminder_creation_does_not_trigger_optimistic_reply(self, daemon, mock_mqtt, message_stream, mocker):
        """clUtilities.py speaks its own 'Scheduling...' + final result for
        alarm/reminder/calendar creation asynchronously (real time parsing
        happens in a background thread) -- the daemon's optimistic reply-SLM
        path must not also fire and talk over it."""
        mock_speak = mocker.patch.object(daemon, "_speak_natural_reply", new=AsyncMock())
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", "remind me to call mom in 30 minutes")
        ])

        await daemon.run()

        publish_calls = mock_mqtt.publish.call_args_list
        reminder_calls = [c for c in publish_calls if c[0][0] == "jarvis/sys/reminder/create"]
        assert len(reminder_calls) == 1
        mock_speak.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_action_without_a_followup_does_not_reopen_the_mic(self, daemon, mock_mqtt, message_stream, mocker):
        """Live bug: every action published mic_control open_window (a silent 7s no-wake-word
        window), so the mic opened by itself even when no follow-up question was spoken."""
        mocker.patch.object(daemon, "_speak_natural_reply", new=AsyncMock())
        mocker.patch.object(daemon, "_roll_followup", return_value=(False, None))
        mock_mqtt.messages = message_stream([("jarvis/sensor/voice", "turn the lights off")])

        await daemon.run()

        mic_calls = [json.loads(c[0][1]) for c in mock_mqtt.publish.call_args_list if c[0][0] == "jarvis/sys/mic_control"]
        assert not any(c.get("action") == "open_window" for c in mic_calls)
        assert daemon.pending_mic_request is False

    @pytest.mark.asyncio
    async def test_a_followup_that_fires_is_spoken_with_the_reply(self, daemon, mock_mqtt, message_stream, mocker):
        """The percentage roll still decides: when it fires, the question rides on the confirmation
        and the speak message asks the mic to reopen after it."""
        mocker.patch.object(daemon, "_roll_followup", return_value=(True, "Shall I put some music on?"))
        daemon.reply_slm.enabled = True
        daemon.reply_slm.generate_reply_async = AsyncMock(return_value="Done sir.")
        mock_mqtt.messages = message_stream([("jarvis/sensor/voice", "turn the lights off")])

        await daemon.run()
        await asyncio.sleep(0.1)          # the reply is generated in a background task

        speaks = [json.loads(c[0][1]) for c in mock_mqtt.publish.call_args_list if c[0][0] == "jarvis/sys/speak"]
        assert any(s["request_reply"] is True and "Shall I put some music on?" in s["text"] for s in speaks)

    @pytest.mark.asyncio
    async def test_music_is_ducked_when_tts_audio_is_ready_not_when_tts_starts_working(self, daemon, mock_mqtt, message_stream):
        daemon.is_spotify_playing = True
        mock_mqtt.messages = message_stream([("jarvis/sys/tts_state", json.dumps({"state": "active"}))])
        await daemon.run()
        actions = lambda: [a for a in (json.loads(c[0][1]).get("action") for c in mock_mqtt.publish.call_args_list
                                       if c[0][0] == "pc/spotify/control") if a in ("duck", "unduck")]
        assert actions() == []

        mock_mqtt.messages = message_stream([("jarvis/sys/tts_audio", json.dumps({"state": "ready"}))])
        await daemon.run()
        assert actions() == ["duck"]

        mock_mqtt.messages = message_stream([("jarvis/sys/tts_state", json.dumps({"state": "idle"}))])
        await daemon.run()
        assert actions() == ["duck", "unduck"]

    @pytest.mark.asyncio
    async def test_the_mic_reopens_for_the_answer_once_the_followup_has_been_spoken(self, daemon, mock_mqtt, message_stream):
        mock_mqtt.messages = message_stream([
            ("jarvis/sys/speak", json.dumps({"text": "Done sir. Anything else?", "request_reply": True})),
            ("jarvis/sys/tts_state", json.dumps({"state": "idle"})),
        ])

        await daemon.run()

        mic = [json.loads(c[0][1]).get("action") for c in mock_mqtt.publish.call_args_list if c[0][0] == "jarvis/sys/mic_control"]
        assert mic == ["request_reply"]

    @pytest.mark.asyncio
    async def test_template_reply_with_a_followup_reopens_the_mic_after_it_is_spoken(self, daemon, mock_mqtt):
        """The static-template fallback speaks its follow-up via tts_request, which never goes
        through the speak handler that arms pending_mic_request -- it must arm it itself."""
        daemon.reply_slm.enabled = False
        payload = {"target_topic": "home/room/all/set", "command": {"action": "off"}, "followup_text": "Anything else?"}

        await daemon._speak_natural_reply(mock_mqtt, "light.set", {}, "turn the lights off", True, "Anything else?", payload)

        assert daemon.pending_mic_request is True
        assert any(c[0][0] == "jarvis/sys/tts_request" for c in mock_mqtt.publish.call_args_list)

    @pytest.mark.asyncio
    async def test_template_reply_without_a_followup_leaves_the_mic_alone(self, daemon, mock_mqtt):
        daemon.reply_slm.enabled = False
        payload = {"target_topic": "home/room/all/set", "command": {"action": "off"}, "followup_text": None}

        await daemon._speak_natural_reply(mock_mqtt, "light.set", {}, "turn the lights off", False, None, payload)

        assert daemon.pending_mic_request is False

    @pytest.mark.asyncio
    async def test_spotify_play_by_track_never_gets_a_followup(self, daemon, mock_mqtt, message_stream, mocker):
        """A search-driven Spotify play (track/artist/search_query given) can
        turn into a CONFIDENCE_LOW 'please choose one of these' prompt once
        the actuator's real search result comes back, which isn't known yet
        at dispatch time. The optimistic reply-SLM confirmation still fires
        (so a clean match isn't left silent), but it must never carry a
        follow-up question that could talk over that prompt -- so
        _roll_followup itself is skipped for this action, not just ignored."""
        mock_speak = mocker.patch.object(daemon, "_speak_natural_reply", new=AsyncMock())
        mock_roll = mocker.patch.object(daemon, "_roll_followup")
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", "play shape of you by ed sheeran")
        ])

        await daemon.run()

        publish_calls = mock_mqtt.publish.call_args_list
        spotify_calls = [c for c in publish_calls if c[0][0] == "pc/spotify/control" and '"status"' not in c[0][1]]   # not the startup status poll
        assert len(spotify_calls) == 1
        mock_roll.assert_not_called()
        mock_speak.assert_called_once()
        should_followup_arg = mock_speak.call_args[0][4]
        suggestion_text_arg = mock_speak.call_args[0][5]
        assert should_followup_arg is False
        assert suggestion_text_arg is None

    @pytest.mark.asyncio
    async def test_spotify_confidence_low_feedback_surfaces_options_to_ui(self, daemon, mock_mqtt, message_stream):
        """The candidate list Spotify embeds in its CONFIDENCE_LOW feedback
        message must reach the UI via jarvis/sys/ui_options -- previously it
        was discarded and the user was told to check 'the terminal', so the
        fullscreen dashboard never showed anything to choose from."""
        feedback_msg = "CONFIDENCE_LOW|\n[1] Shape of You by Ed Sheeran\n[2] Shivers by Ed Sheeran"
        mock_mqtt.messages = message_stream([
            ("jarvis/feedback", json.dumps({"device": "spotify", "message": feedback_msg}))
        ])

        await daemon.run()

        assert daemon.active_context["type"] == "spotify_choice"
        publish_calls = mock_mqtt.publish.call_args_list
        options_calls = [c for c in publish_calls if c[0][0] == "jarvis/sys/ui_options"]
        assert len(options_calls) == 1
        options_payload = json.loads(options_calls[0][0][1])
        assert options_payload["options"] == ["[1] Shape of You by Ed Sheeran", "[2] Shivers by Ed Sheeran"]

    @pytest.mark.asyncio
    async def test_network_drop_recovery(self, daemon, mock_mqtt, mocker):
        """Tests that an aiomqtt.MqttError triggers a 5-second sleep and keeps the service alive."""
        import aiomqtt
        
        # 1. Simulate a network drop immediately when listening for messages
        async def failing_stream():
            raise aiomqtt.MqttError("Broker connection lost mid-stream")
            yield
            
        mock_mqtt.messages = failing_stream()
        
        # 2. Patch sleep so we don't actually wait 5 seconds, and use it to break the infinite loop
        mock_sleep = mocker.patch("asyncio.sleep", new_callable=AsyncMock)
        mock_sleep.side_effect = asyncio.CancelledError() 
        
        # 3. Act & Assert
        with pytest.raises(asyncio.CancelledError):
            await daemon.run()
            
        mock_sleep.assert_awaited_once_with(1)

    @pytest.mark.asyncio
    async def test_state_ttl_expiration(self, daemon, mock_mqtt, message_stream, mocker):
        """Tests that the unified state machine drops active context after the TTL expires."""
        future_time = time.time() + 25.0
        mocker.patch("time.time", return_value=future_time)
        
        # Simulate a context that was set 25 seconds ago (so it should be expired now)
        daemon.active_context = {"type": "spotify_choice", "expires_at": future_time - 5.0}
        
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", "1")
        ])
        
        await daemon.run()
        
        assert daemon.active_context["type"] is None
        
        publish_calls = mock_mqtt.publish.call_args_list
        spotify_calls = [c for c in publish_calls if c[0][0] == "pc/spotify/control" and '"status"' not in c[0][1]]   # not the startup status poll
        assert len(spotify_calls) == 0, "Daemon executed expired state logic."

    @pytest.mark.asyncio
    async def test_silent_mode_suppresses_tts_and_followup(self, daemon, mock_mqtt, message_stream):
        """Tests that enabling silent mode suppresses TTS speak requests and followups."""
        # The daemon publishes state changes to jarvis/sys/daemon_control and relies on
        # the broker looping its own publish back to it (it's subscribed to that topic
        # too); the mock client doesn't do that automatically, so it's simulated here.
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", "enable silent mode"),
            ("jarvis/sys/daemon_control", json.dumps({"action": "silent_mode_on"})),
            ("jarvis/sensor/voice", "turn on living room light")
        ])
        
        await daemon.run()
        
        assert daemon.silent_mode is True
        
        publish_calls = mock_mqtt.publish.call_args_list
        speak_calls = [c for c in publish_calls if c[0][0] == "jarvis/sys/speak"]
        tts_req_calls = [c for c in publish_calls if c[0][0] == "jarvis/sys/tts_request"]
        
        # When silent mode is enabled, no TTS speech or followup request should be published
        assert len(tts_req_calls) == 0
        assert len(speak_calls) == 0

class TestDynamicFollowups:
    """_roll_followup replaces the old always-on 'anything else' with a
    weighted-candidate pool (generic + state-driven suggestions), a
    fire-probability roll, and per-candidate cooldowns."""

    @pytest.fixture(autouse=True)
    def _followups_on(self, daemon):
        """The daemon reads `enable_followup` from this machine's core.json (a user can switch follow-ups off); these tests are about the roll, not that setting."""
        daemon.followups_enabled = True
        daemon.silent_mode = False

    @staticmethod
    def _capture_choices_pool(mocker):
        """Wraps random.choices to record the candidate pool it's called
        with, while still behaving like the real thing."""
        import random as random_module
        real_choices = random_module.choices
        captured = {}

        def wrapper(population, weights=None, k=1):
            captured["population"] = list(population)
            return real_choices(population, weights=weights, k=k)

        mocker.patch("random.choices", side_effect=wrapper)
        return captured

    def test_master_switch_off_disables_everything(self, daemon):
        daemon.followups_enabled = False
        should, text = daemon._roll_followup("light.set", "off")
        assert (should, text) == (False, None)

    def test_discovery_action_suppresses_the_whole_mechanism(self, daemon):
        should, text = daemon._roll_followup("system.discovery", "discover")
        assert (should, text) == (False, None)

    def test_generic_fires_when_rolls_succeed(self, daemon, mocker):
        mocker.patch("random.choices", return_value=["generic"])
        mocker.patch("random.random", return_value=0.0)
        should, text = daemon._roll_followup("light.set", "off")
        assert should is True
        assert text in daemon.responses_data["followup_suggestions"]["generic"]

    def test_fire_roll_failure_yields_no_followup(self, daemon, mocker):
        mocker.patch("random.choices", return_value=["generic"])
        mocker.patch("random.random", return_value=0.99)  # above every configured fire_probability
        should, text = daemon._roll_followup("light.set", "off")
        assert (should, text) == (False, None)

    def test_missing_phrase_pool_fails_gracefully_without_crashing(self, daemon, mocker):
        """Phrase text lives in responses.json now (not hardcoded) -- a
        misconfigured/missing pool must not crash the roll, just skip it."""
        daemon.responses_data["followup_suggestions"] = {}
        mocker.patch("random.choices", return_value=["generic"])
        mocker.patch("random.random", return_value=0.0)
        should, text = daemon._roll_followup("light.set", "off")
        assert (should, text) == (False, None)

    def test_lights_off_evening_ineligible_during_the_day(self, daemon, mocker):
        daemon.any_light_on = False
        daemon.followup_evening_start_hour = 19
        daemon.followup_evening_end_hour = 7
        mocker.patch("clDaemon.datetime.datetime").now.return_value.hour = 12  # midday
        captured = self._capture_choices_pool(mocker)

        daemon._roll_followup("light.set", "off")

        assert "lights_off_evening" not in captured["population"]

    def test_lights_off_evening_ineligible_right_after_turning_a_light_on(self, daemon, mocker):
        """Guards against the jarvis/sys/light_status confirmation lagging the
        dispatch -- any_light_on might still read False from before this
        exact command turned a light on."""
        daemon.any_light_on = False
        daemon.followup_evening_start_hour = 0
        daemon.followup_evening_end_hour = 24  # always "evening" for this test
        captured = self._capture_choices_pool(mocker)

        daemon._roll_followup("light.set", "on")

        assert "lights_off_evening" not in captured["population"]

    def test_lights_off_evening_ineligible_right_after_turning_a_light_off(self, daemon, mocker):
        """Turning a light off was the user's explicit choice -- immediately
        asking 'want it back on?' contradicts what they just asked for, so
        this candidate must not fire for the action that just did that."""
        daemon.any_light_on = False
        daemon.followup_evening_start_hour = 0
        daemon.followup_evening_end_hour = 24  # always "evening" for this test
        captured = self._capture_choices_pool(mocker)

        daemon._roll_followup("light.set", "off")

        assert "lights_off_evening" not in captured["population"]

    def test_music_paused_ineligible_right_after_starting_playback(self, daemon, mocker):
        daemon.is_spotify_playing = False
        captured = self._capture_choices_pool(mocker)

        daemon._roll_followup("spotify.control", "play")

        assert "music_paused" not in captured["population"]

    def test_asked_candidate_is_ineligible_again_until_short_cooldown_elapses(self, daemon, mocker):
        daemon.is_spotify_playing = True  # excludes music_paused so the pool is just ["generic"]
        mocker.patch("random.choices", return_value=["generic"])
        mocker.patch("random.random", return_value=0.0)
        should, _ = daemon._roll_followup("light.set", "off")
        assert should is True

        # Immediately after: with generic in cooldown and nothing else eligible
        # (any_light_on defaults True, spotify is playing), the pool is empty.
        should_again, text_again = daemon._roll_followup("light.set", "off")
        assert (should_again, text_again) == (False, None)

    @pytest.mark.asyncio
    async def test_explicit_decline_escalates_to_the_longer_cooldown(self, daemon):
        daemon.pending_suggestion = "generic"
        daemon.suggestion_cooldowns["generic"] = time.time() + 10  # short cooldown already set

        await daemon.route_voice_command("no thanks")

        assert daemon.pending_suggestion is None
        remaining = daemon.suggestion_cooldowns["generic"] - time.time()
        # Declined cooldown (60 min default) should now dominate the short one.
        assert remaining > 55 * 60

class TestDaemonEdgeCases:
    @pytest.mark.asyncio
    async def test_malformed_json_payload(self, daemon, mock_mqtt, message_stream):
        """Ensure the daemon gracefully handles broken JSON on MQTT topics."""
        mock_mqtt.messages = message_stream([
            ("jarvis/sys/speak", "{ broken json"),
            ("jarvis/sys/alarm/ring", "not a json"),
            ("jarvis/sys/mic_state", "{}"),
            ("jarvis/sensor/voice", "test command")
        ])
        
        # Should not raise exception
        await daemon.run()
        
        # If it didn't crash, the test passed. No need to assert specific publish logic 
        # since it correctly drops malformed JSON.
        assert True

    @pytest.mark.asyncio
    async def test_missing_payload_fields(self, daemon, mock_mqtt, message_stream):
        """Ensure missing expected keys in JSON don't crash processing."""
        import json
        mock_mqtt.messages = message_stream([
            ("jarvis/sys/alarm/ring", json.dumps({"wrong_key": "value"})),
            ("jarvis/sys/speak", json.dumps({"other_key": True})),
            ("jarvis/sensor/voice", "hello")
        ])
        
        # Should complete successfully
        await daemon.run()
        assert not daemon.pending_mic_request


class TestClaudeBridge:
    """'ask claude ...' bypasses normal intent routing and goes straight to
    a dedicated topic for an active Claude Code session to pick up."""

    @pytest.mark.parametrize("clean_text, expected_question", [
        ("ask claude if this is working", "if this is working"),
        ("hey claude what time is it", "what time is it"),
        ("tell claude to check the logs", "to check the logs"),
        ("claude, are you there", "are you there"),
        ("okay ask claude what's up", "whats up"),
    ])
    @pytest.mark.asyncio
    async def test_route_voice_command_bridges_to_claude(self, daemon, clean_text, expected_question):
        intents, ctx = await daemon.route_voice_command(clean_text)

        assert ctx is None
        assert len(intents) == 2
        question_payload, question_action = intents[0]
        assert question_action == "claude.ask"
        assert question_payload == {"text": expected_question}

        speak_payload, speak_action = intents[1]
        assert speak_action == "system.speak"
        assert speak_payload["text"] == "Sending that to Claude."
        assert speak_payload["request_reply"] is False

    @pytest.mark.asyncio
    async def test_bare_claude_with_no_question_falls_through(self, daemon):
        """'claude' alone (empty capture group) must not match -- there's
        nothing to send, so it should fall through to normal routing
        instead of bridging an empty question."""
        intents, _ = await daemon.route_voice_command("claude")
        assert not any(action_id == "claude.ask" for _, action_id in intents)

    def test_stt_correction_cloud_to_claude(self, daemon):
        """Whisper commonly mis-hears 'Claude' as 'Cloud' -- the
        stt_corrections dictionary must fix it before intent matching."""
        corrected = daemon.sanitize_transcription("ask cloud if this works")
        assert "claude" in corrected
        assert "cloud" not in corrected

    @pytest.mark.parametrize("raw_text, expected_stripped, expected_present", [
        ("Hey, Jarvis. ask claude if this is working", "ask claude if this is working", True),
        ("hey jarvis ask claude if this is working", "ask claude if this is working", True),
        ("Jarvis, turn on the lights", "turn on the lights", True),
        ("turn on the lights", "turn on the lights", False),
    ])
    def test_strip_wake_word_tolerates_punctuation(self, daemon, raw_text, expected_stripped, expected_present):
        """A comma after the greeting ('Hey, Jarvis.') previously left the
        whole wake word (and everything after it) unstripped, since the
        old pattern only spanned whitespace, not punctuation."""
        stripped, was_present = daemon.strip_wake_word(raw_text)
        assert was_present is expected_present
        assert stripped.lower() == expected_stripped.lower()

    @pytest.mark.asyncio
    async def test_end_to_end_voice_bridge_with_comma_and_mishearing(self, daemon, mock_mqtt, message_stream):
        """Reproduces the exact real-world failing utterance found during
        live testing: a comma-punctuated wake word plus Whisper hearing
        'Claude' as 'Cloud'. Both must be corrected and the question must
        still reach the Claude bridge with a non-spurious confirmation."""
        daemon._set_chat_online(True)
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "Hey, Jarvis. Ask Cloud if this is working."})),
        ])

        await daemon.run()

        publish_calls = mock_mqtt.publish.call_args_list
        claude_calls = [c for c in publish_calls if c[0][0] == "jarvis/claude/question"]
        assert len(claude_calls) == 1
        claude_payload = json.loads(claude_calls[0][0][1])
        assert claude_payload["text"] == "if this is working"
        assert claude_payload["silent"] is True

        speak_calls = [c for c in publish_calls if c[0][0] == "jarvis/sys/speak"]
        assert any(json.loads(c[0][1])["text"] == "Sending that to Claude." for c in speak_calls)

    @pytest.mark.asyncio
    async def test_with_the_chat_down_the_question_waits_and_the_supervisor_is_asked_to_start_it(self, daemon, mock_mqtt, message_stream, mocker):
        mocker.patch("clDaemon.CHAT_BOOT_WAIT_S", 0.2)
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "Hey, Jarvis. Ask Claude if this is working."})),
        ])

        await daemon.run()
        await asyncio.sleep(0.4)

        publish_calls = mock_mqtt.publish.call_args_list
        assert [c for c in publish_calls if c[0][0] == "jarvis/claude/question"] == []
        manager = [json.loads(c[0][1]) for c in publish_calls if c[0][0] == "jarvis/sys/manager"]
        assert manager == [{"action": "restart_module", "target": "claude chat"}]
        spoken = [json.loads(c[0][1])["text"] for c in publish_calls if c[0][0] == "jarvis/sys/speak"]
        assert "Claude chat is offline." in spoken


class TestCutOffCommands:
    """Live log 2026-11-27: the recording closed on a pause after "turn on the" and the fragment ran as
    "turn on all lights". A visibly unfinished transcript is held and the next utterance joined onto it."""

    @pytest.mark.parametrize("text", [
        "turn on the-", "turn on the", "set the lights to", "play jazz and", "turn on the...", "turn on my…",
    ])
    def test_unfinished_phrases_are_detected(self, daemon, text):
        assert daemon.is_truncated(text) is True

    @pytest.mark.parametrize("text", [
        "turn on the lights", "turn on", "turn off.", "pause music", "what time is it?", "",
    ])
    def test_finished_phrases_are_not(self, daemon, text):
        assert daemon.is_truncated(text) is False

    def test_the_rest_of_the_command_is_joined_onto_the_fragment(self, daemon):
        assert daemon.join_or_hold_partial("turn on the-", False) == ("", True)
        assert daemon.join_or_hold_partial("lights", False) == ("turn on the lights", False)
        assert daemon._partial is None

    def test_a_new_wake_word_or_a_stale_fragment_is_not_joined(self, daemon):
        daemon.join_or_hold_partial("turn on the-", False)
        assert daemon.join_or_hold_partial("play music", True) == ("play music", False)

        daemon.join_or_hold_partial("turn on the-", False)
        daemon._partial = (daemon._partial[0], time.time() - daemon.PARTIAL_JOIN_SECONDS - 1)
        assert daemon.join_or_hold_partial("lights", False) == ("lights", False)

    def test_a_second_cut_off_is_routed_not_held_forever(self, daemon):
        daemon.join_or_hold_partial("turn on the-", False)
        assert daemon.join_or_hold_partial("living room and", False) == ("turn on the living room and", False)

    @pytest.mark.asyncio
    async def test_a_cut_off_command_runs_nothing_and_reopens_the_mic(self, daemon, mock_mqtt, message_stream):
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "Hey Jarvis, turn on the-"})),
        ])

        await daemon.run()

        topics = [c[0][0] for c in mock_mqtt.publish.call_args_list]
        assert not any(t.startswith("home/") for t in topics)
        opens = [json.loads(c[0][1]) for c in mock_mqtt.publish.call_args_list if c[0][0] == "jarvis/sys/mic_control"]
        assert {"action": "open_window"} in opens

    @pytest.mark.asyncio
    async def test_the_continuation_completes_the_command(self, daemon, mock_mqtt, message_stream):
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "Hey Jarvis, turn on the-"})),
            ("jarvis/sensor/voice", json.dumps({"text": "lights"})),
        ])

        await daemon.run()

        lights = [json.loads(c[0][1]) for c in mock_mqtt.publish.call_args_list if c[0][0] == "home/room/all/set"]
        assert len(lights) == 1 and lights[0]["action"] == "on"

    @pytest.mark.asyncio
    async def test_the_window_held_open_for_the_rest_is_closed_once_it_arrives(self, daemon, mock_mqtt, message_stream):
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "Hey Jarvis, turn on the-"})),
            ("jarvis/sensor/voice", json.dumps({"text": "lights"})),
        ])

        await daemon.run()

        actions = [json.loads(c[0][1])["action"] for c in mock_mqtt.publish.call_args_list if c[0][0] == "jarvis/sys/mic_control"]
        assert actions.index("open_window") < actions.index("close_window")

    @pytest.mark.asyncio
    async def test_a_plain_command_never_closes_a_window(self, daemon, mock_mqtt, message_stream):
        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "Hey Jarvis, turn on the lights"})),
        ])

        await daemon.run()

        actions = [json.loads(c[0][1]).get("action") for c in mock_mqtt.publish.call_args_list if c[0][0] == "jarvis/sys/mic_control"]
        assert "close_window" not in actions


class TestWhichLightQuestion:
    """When a light command has no usable target the daemon asks which light, instead of dropping it
    (a cut-off "turn on the") or hitting the wrong one (a name no saved light matches)."""

    @staticmethod
    def spoken(client):
        return [json.loads(c[0][1]) for c in client.publish.call_args_list if c[0][0] == "jarvis/sys/speak"]

    @pytest.mark.asyncio
    async def test_an_unfinished_light_command_asks_which_light(self, daemon):
        client = MagicMock(publish=AsyncMock())
        daemon._partial = ("turn on the", time.time() - 60)

        await daemon._expire_partial(client)

        assert daemon._partial is None
        assert daemon.active_context["type"] == "light_target_clarify"
        assert daemon.active_context["pending"] == {"action": "on"}
        assert self.spoken(client) == [{"text": "Which light should I turn on?", "request_reply": True}]

    @pytest.mark.asyncio
    async def test_an_unfinished_non_light_command_is_dropped_silently(self, daemon):
        client = MagicMock(publish=AsyncMock())
        daemon._partial = ("play some music by the", time.time() - 60)

        await daemon._expire_partial(client)

        assert daemon._partial is None and daemon.active_context["type"] is None
        client.publish.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer, target", [
        ("kitchen", "kitchen"), ("the bedroom", "bedroom"), ("in the living room", "living room"),
        ("all", "all"), ("everything", "all"), ("both of them", "all"),
    ])
    async def test_the_answer_runs_the_pending_command_on_that_light(self, daemon, answer, target):
        daemon.active_context = {"type": "light_target_clarify", "expires_at": time.time() + 30, "pending": {"action": "off"}}

        intents, _ = await daemon.route_voice_command(answer)

        assert intents == [({"action": "off", "light_target": target}, "light.set")]
        assert daemon.active_context["type"] is None

    @pytest.mark.asyncio
    async def test_the_pending_colour_survives_the_question(self, daemon):
        daemon.active_context = {"type": "light_target_clarify", "expires_at": time.time() + 30, "pending": {"action": "on", "color": "red"}}

        intents, _ = await daemon.route_voice_command("kitchen")

        assert intents == [({"action": "on", "color": "red", "light_target": "kitchen"}, "light.set")]

    @pytest.mark.asyncio
    async def test_a_different_command_is_not_taken_as_a_light_name(self, daemon):
        daemon.active_context = {"type": "light_target_clarify", "expires_at": time.time() + 30, "pending": {"action": "on"}}

        intents, _ = await daemon.route_voice_command("play music")

        assert [a for _, a in intents] == ["spotify.control"]

    @pytest.mark.asyncio
    async def test_cancel_drops_the_question(self, daemon):
        daemon.active_context = {"type": "light_target_clarify", "expires_at": time.time() + 30, "pending": {"action": "on"}}

        intents, _ = await daemon.route_voice_command("cancel")

        assert [a for _, a in intents] == ["system.abort"]

    @pytest.mark.asyncio
    async def test_control_asking_about_an_unknown_name_opens_the_question(self, daemon, mock_mqtt, message_stream):
        mock_mqtt.messages = message_stream([
            ("jarvis/feedback", json.dumps({"device": "smart_lights", "status": "success", "action": "request_light_target",
                                            "message": "I don't have a light called garage. Which one: bedroom or kitchen?",
                                            "pending": {"action": "on"}})),
        ])

        await daemon.run()

        spoken = [json.loads(c[0][1]) for c in mock_mqtt.publish.call_args_list if c[0][0] == "jarvis/sys/speak"]
        assert spoken == [{"text": "I don't have a light called garage. Which one: bedroom or kitchen?", "request_reply": True}]
        assert daemon.active_context["type"] == "light_target_clarify"

    @pytest.mark.asyncio
    async def test_it_gives_up_after_two_questions_in_a_row(self, daemon):
        client = MagicMock(publish=AsyncMock())
        for _ in range(3):
            await daemon._ask_light_target(client, {"action": "on"}, "Which light?")

        said = [s["text"] for s in self.spoken(client)]
        assert said[:2] == ["Which light?", "Which light?"]
        assert "left them as they are" in said[2]


class TestSttTrainingCapture:
    """The Debug tab's 'Save correct STT-to-action pairs' toggle: a voice
    command that resolves to a real action should be written out as a
    training example (matching training/data/synthetic_lora_dataset.jsonl's
    {messages: [...]} shape) plus its paired audio, but only while the flag
    is on, and only for commands that actually resolved to something."""

    @pytest.mark.asyncio
    async def test_toggle_via_mqtt_and_capture_on_resolved_action(self, daemon, mock_mqtt, message_stream, tmp_path):
        daemon.loader.config_dir = str(tmp_path / "config")
        os.makedirs(daemon.loader.config_dir, exist_ok=True)

        audio_src = tmp_path / "voice_command_test.wav"
        audio_src.write_bytes(b"fake-wav-bytes")

        daemon.capture_stt_training_data = False

        mock_mqtt.messages = message_stream([
            ("jarvis/sys/debug_control", json.dumps({"flag": "capture_stt_training_data", "enabled": True})),
            ("jarvis/sensor/voice", json.dumps({"text": "turn the lights on", "audio_path": str(audio_src)})),
        ])

        await daemon.run()

        assert daemon.capture_stt_training_data is True

        capture_dir = tmp_path / "data" / "training_capture" / "stt_action"
        jsonl_path = capture_dir / "captured.jsonl"
        assert jsonl_path.exists()

        lines = jsonl_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1
        record = json.loads(lines[0])
        assert record["messages"][0]["role"] == "system"
        assert record["messages"][1] == {"role": "user", "content": "turn the lights on"}
        actions = json.loads(record["messages"][2]["content"])["actions"]
        assert any(a["action_id"] == "light.set" for a in actions)

        wav_files = list(capture_dir.glob("*.wav"))
        assert len(wav_files) == 1
        assert wav_files[0].read_bytes() == b"fake-wav-bytes"

    @pytest.mark.asyncio
    async def test_nothing_written_while_flag_stays_off(self, daemon, mock_mqtt, message_stream, tmp_path):
        daemon.loader.config_dir = str(tmp_path / "config")
        os.makedirs(daemon.loader.config_dir, exist_ok=True)

        audio_src = tmp_path / "voice_command_test.wav"
        audio_src.write_bytes(b"fake-wav-bytes")

        daemon.capture_stt_training_data = False

        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "turn the lights on", "audio_path": str(audio_src)})),
        ])

        await daemon.run()

        assert not (tmp_path / "data" / "training_capture").exists()


class TestScratchAudioCleanup:
    """clWhisper.py saves a scratch WAV for every voice command and never
    cleans it up itself (data/scratch/ otherwise grows forever). The daemon
    is the one place that knows the outcome of a command, so it deletes the
    file once nothing downstream needs it -- except for a reminder.create
    with a voice message, which clUtilities.py copies out and deletes
    asynchronously on its own."""

    @pytest.mark.asyncio
    async def test_unmatched_stt_deletes_scratch_audio(self, daemon, mock_mqtt, message_stream, tmp_path):
        audio_src = tmp_path / "voice_command_unmatched.wav"
        audio_src.write_bytes(b"fake-wav-bytes")

        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "asdkjfh qwoiuer", "audio_path": str(audio_src)})),
        ])

        await daemon.run()

        assert not audio_src.exists()

    @pytest.mark.asyncio
    async def test_resolved_non_reminder_command_deletes_scratch_audio(self, daemon, mock_mqtt, message_stream, tmp_path):
        audio_src = tmp_path / "voice_command_lights.wav"
        audio_src.write_bytes(b"fake-wav-bytes")

        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "turn the lights on", "audio_path": str(audio_src)})),
        ])

        await daemon.run()

        assert not audio_src.exists()

    @pytest.mark.asyncio
    async def test_reminder_command_leaves_scratch_audio_for_clutilities_to_clean_up(self, daemon, mock_mqtt, message_stream, tmp_path):
        audio_src = tmp_path / "voice_command_reminder.wav"
        audio_src.write_bytes(b"fake-wav-bytes")

        mock_mqtt.messages = message_stream([
            ("jarvis/sensor/voice", json.dumps({"text": "remind me to call mom in 30 minutes", "audio_path": str(audio_src)})),
        ])

        await daemon.run()

        assert audio_src.exists()

class TestComplexRequestGate:
    """Whisper ends nearly every transcript with a period, so punctuation alone must not send a
    simple command down the ~1s SLM path (live: even 'play music.' was routed to it)."""

    @pytest.mark.parametrize("transcript, clean", [
        ("play music.", "play music"),
        ("Turn the lights on.", "turn the lights on"),
        ("play my playlist, cartooning.", "play my playlist cartooning"),   # one natural pause
        ("What time is it?", "what time is it"),
        ("pause the music!", "pause the music"),
        ("turn off the desk light, please.", "turn off the desk light please"),
    ])
    def test_plain_commands_take_the_fast_path(self, daemon, transcript, clean):
        assert daemon._is_complex_request(clean, transcript) is False

    @pytest.mark.parametrize("transcript, clean", [
        ("Hm? Internal error, man. It's an over put.", "hm internal error man its an over put"),
        ("turn off the light... no, the other one", "turn off the light no the other one"),
        ("turn off the light, no, the other one, please", "turn off the light no the other one please"),
        ("Set the light to red, actually blue.", "set the light to red actually blue"),
        ("turn the lights on and play some music.", "turn the lights on and play some music"),   # two actions
        ("turn on the kitchen light and the bedroom light and the desk light.",
         "turn on the kitchen light and the bedroom light and the desk light"),                 # long
        ("Play jazz. Actually, pause.", "play jazz actually pause"),
    ])
    def test_hesitation_corrections_and_compound_requests_still_use_the_slm(self, daemon, transcript, clean):
        assert daemon._is_complex_request(clean, transcript) is True


class TestWakeWordMishearings:
    """Real transcripts where Whisper mangled 'Hey Jarvis' sent simple commands down the ~1s SLM path."""

    def cleaned(self, daemon, raw):
        return daemon.strip_wake_word(daemon.sanitize_transcription(raw))

    @pytest.mark.parametrize("raw, expected", [
        ("Hey tervis pause music", "pause music"),                     # live
        ("HRVS, pause music.", "pause music."),                        # live
        ("No Jarvis change the light color to white", "change the light color to white"),   # live
        ("New Jarvis post music", "post music"),                       # live
        ("Hey, Jarvis. play music", "play music"),
        ("Okay jarvis turn off the lights", "turn off the lights"),
        ("Um, jarvis, pause", "pause"),
        ("Hey jarvs turn it off", "turn it off"),
        ("hey jervis play something", "play something"),
        ("Jarvis, turn on the lights", "turn on the lights"),
    ])
    def test_mangled_wake_words_are_still_stripped(self, daemon, raw, expected):
        stripped, present = self.cleaned(daemon, raw)
        assert present is True and stripped.lower() == expected.lower()

    @pytest.mark.parametrize("raw", [
        "No, Jarvis.",                    # an answer to a question, not a wake word
        "no jarvis",
        "New Jarvis",
    ])
    def test_a_bare_no_jarvis_stays_a_decline(self, daemon, raw):
        stripped, present = self.cleaned(daemon, raw)
        assert present is False and "jarvis" in stripped.lower()

    @pytest.mark.parametrize("raw", [
        "play something by travis scott",       # the name only counts at the start
        "turn on the light and play the music",
        "harvest moon by neil young",
        "what is the service status",
        "nervous breakdown",
        "set the desk light to red",
        "turn on the light, jarvis",            # name at the end is not a wake word to strip
    ])
    def test_ordinary_commands_are_left_alone(self, daemon, raw):
        stripped, present = self.cleaned(daemon, raw)
        assert present is False and stripped.lower() == daemon.sanitize_transcription(raw).lower()
        assert "jarvis" not in stripped.lower().split()[:1] or raw.lower().startswith("jarvis")

    @pytest.mark.parametrize("raw, expected", [
        ("turn the light on hey jarvis turn the light on", "turn the light on"),                    # live
        ("Hey Jarvis turn the light on hey jarvis turn the light on", "turn the light on"),
        ("turn the light on jarvis turn the light on", "turn the light on"),
        ("turn on the kitchen light turn on the kitchen light", "turn on the kitchen light"),
        ("Turn the light on. Hey Jarvis, turn the light on.", "turn the light on."),
    ])
    def test_a_command_caught_twice_is_collapsed(self, daemon, raw, expected):
        assert daemon.sanitize_transcription(raw).strip() == expected.lower()

    @pytest.mark.parametrize("raw", [
        "turn the light on hey jarvis turn the music off",      # two different commands
        "turn on the light and turn on the music",
        "play jazz play jazz",                                   # too short to be sure it is a stutter
    ])
    def test_different_or_short_phrases_are_not_collapsed(self, daemon, raw):
        assert daemon.sanitize_transcription(raw) == raw.lower()

    def test_wake_token_matcher(self, daemon):
        for word in ("jarvis", "jervis", "tervis", "hrvs", "jarvs", "garvis"):
            assert daemon._is_wake_token(word), word
        for word in ("travel", "service", "harvest", "mars", "javascript", "just", "pause", "play", "ask", "hey"):
            assert not daemon._is_wake_token(word), word

    @pytest.mark.parametrize("raw, action", [
        ("hey tervis pause music", "pause"),
        ("HRVS, pause music.", "pause"),
        ("No Jarvis play music", "play"),
    ])
    @pytest.mark.asyncio
    async def test_these_commands_now_take_the_fast_path(self, daemon, raw, action, mocker):
        """No SLM call: the fuzzy matcher answers once the wake word is gone."""
        slm = mocker.patch.object(daemon.slm, "parse_intent_async", new=AsyncMock(return_value=None))
        stripped, _ = self.cleaned(daemon, raw)

        intents, _ = await daemon.route_voice_command(stripped)

        slm.assert_not_called()
        assert [(c.get("action"), t) for c, t in intents] == [(action, "spotify.control")]


class TestContextActionsResolve:
    """The answers a dialogue context collects (to-do text, event name/time, which alarm to delete, an alarm dismissed by voice)
    must come back as action ids that exist in actions.json: an unknown id is logged and skipped, so the answer was lost."""

    @pytest.fixture
    def router(self):
        from utils.clActionRouter import ActionRouter
        return ActionRouter()

    async def route(self, daemon, context, text):
        daemon.active_context = {"expires_at": time.time() + 30, **context}
        queue, _ = await daemon.route_voice_command(text)
        return queue

    @pytest.mark.asyncio
    async def test_todo_text(self, daemon, router):
        (cmd, aid), = await self.route(daemon, {"type": "todo_add_target"}, "buy milk")
        topic, payload = router.prepare(aid, **cmd)
        assert topic == "jarvis/sys/todo/create" and payload["task"] == "buy milk"

    @pytest.mark.asyncio
    async def test_calendar_event_then_time(self, daemon, router):
        (cmd, aid), = await self.route(daemon, {"type": "calendar_add_target"}, "dentist")
        topic, payload = router.prepare(aid, **cmd)
        assert topic == "jarvis/sys/calendar/create" and payload["event"] == "dentist"
        (cmd, aid), = await self.route(daemon, {"type": "calendar_time_target", "event": "dentist"}, "tomorrow at 9 am")
        topic, payload = router.prepare(aid, **cmd)
        assert topic == "jarvis/sys/calendar/create" and payload == {"event": "dentist", "time_str": "tomorrow at 9 am"}

    @pytest.mark.asyncio
    async def test_calendar_fast_path_keeps_event_and_time(self, router):
        topic, payload = router.prepare("calendar.create", event="lunch", time_str="noon")
        assert payload == {"event": "lunch", "time_str": "noon"}

    @pytest.mark.asyncio
    async def test_delete_all_alarms(self, daemon, router):
        (cmd, aid), = await self.route(daemon, {"type": "alarm_delete", "alarms": [{"id": "1"}]}, "all")
        topic, payload = router.prepare(aid, **cmd)
        assert topic == "jarvis/sys/alarm/control" and payload == {"action": "delete", "id": "all"}

    @pytest.mark.asyncio
    async def test_dismissing_a_ringing_alarm(self, daemon, router):
        queue = await self.route(daemon, {"type": "alarm_ringing", "alarm_id": "42"}, "turn off alarm")
        (cmd, aid) = queue[0]
        topic, payload = router.prepare(aid, **cmd)
        assert topic == "jarvis/sys/alarm/deactivate" and payload == {"action": "deactivate", "id": "42"}


class TestAskClaudeWhileTheChatIsDown:
    """"Ask Claude ..." when the chat service is offline: start it through the supervisor and pass the question on once it is online;
    only a chat that does not come up gets "Claude chat is offline."."""

    @staticmethod
    def sent(client, topic):
        return [json.loads(c.args[1]) for c in client.publish.call_args_list if c.args[0] == topic]

    @pytest.mark.asyncio
    async def test_the_question_is_delivered_once_the_chat_comes_up(self, daemon, mocker):
        mocker.patch("clDaemon.CHAT_BOOT_WAIT_S", 2)
        client = MagicMock(publish=AsyncMock())
        task = asyncio.ensure_future(daemon._ask_claude_when_online(client, "jarvis/claude/question", {"text": "hello", "silent": True}))
        await asyncio.sleep(0.1)
        assert self.sent(client, "jarvis/sys/manager") == [{"action": "restart_module", "target": "claude chat"}]
        assert self.sent(client, "jarvis/claude/question") == []                 # held back until the service says it is online
        daemon._set_chat_online(True)
        await task
        assert self.sent(client, "jarvis/claude/question") == [{"text": "hello", "silent": True}]
        assert self.sent(client, "jarvis/sys/speak") == []

    @pytest.mark.asyncio
    async def test_a_chat_that_does_not_come_up_is_reported_offline(self, daemon, mocker):
        mocker.patch("clDaemon.CHAT_BOOT_WAIT_S", 0.2)
        client = MagicMock(publish=AsyncMock())
        await daemon._ask_claude_when_online(client, "jarvis/claude/question", {"text": "hello", "silent": True})
        assert self.sent(client, "jarvis/claude/question") == []
        assert self.sent(client, "jarvis/sys/speak") == [{"text": "Claude chat is offline."}]

    @pytest.mark.asyncio
    async def test_two_questions_in_a_row_start_the_chat_once(self, daemon, mocker):
        mocker.patch("clDaemon.CHAT_BOOT_WAIT_S", 2)
        client = MagicMock(publish=AsyncMock())
        first = asyncio.ensure_future(daemon._ask_claude_when_online(client, "jarvis/claude/question", {"text": "one"}))
        await asyncio.sleep(0.05)
        second = asyncio.ensure_future(daemon._ask_claude_when_online(client, "jarvis/claude/question", {"text": "two"}))
        await asyncio.sleep(0.05)
        daemon._set_chat_online(True)
        await asyncio.gather(first, second)
        assert len(self.sent(client, "jarvis/sys/manager")) == 1
        assert [p["text"] for p in self.sent(client, "jarvis/claude/question")] == ["one", "two"]

    def test_the_online_topic_updates_the_state(self, daemon):
        daemon._set_chat_online(True)
        assert daemon.chat_online is True and daemon.chat_online_event.is_set()
        daemon._set_chat_online(False)
        assert daemon.chat_online is False and not daemon.chat_online_event.is_set()
