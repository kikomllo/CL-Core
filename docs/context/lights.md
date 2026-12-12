# Lights and smart devices (clControl)

Read when editing `src/clControl.py`, `light.set`, device discovery, Tapo/WiZ handling, or `config/devices.json` / `entities.json`.
Related: `daemon.md` ("Which light?" question), `docs/smart_devices_plan.md` (colour button, LSC/Tuya plug, schedules).

## What it is
`clControl.py` subscribes to `home/room/+/set` and `system/discovery`, drives WiZ (pywizlight) and Tapo bulbs (plus plugs), self-heals by MAC sweep when an IP changes, and publishes `jarvis/sys/light_status` and `jarvis/feedback`.

**Per-network profiles:** `LightManager` reads the current WiFi SSID (`utils/clNetworkUtils.get_current_wifi_ssid`: `netsh wlan` on Windows, `iwgetid`/`nmcli` on Linux; details in `cross-platform.md`) and loads that network's lights from the `networks` map in `config/devices.json`, so the same install works at home and elsewhere. The match is exact first, then substring either way; **no match means no lights** (an empty set, logged), not a fallback to another network. A flat `lights` key in `devices.json` is the pre-`networks` format.

## Listener (`mqtt_service_listener`)
Subscribes `home/room/+/set` and `system/discovery`, announces `module_ready` (`light`). Actions: `discover` (`discovery_mode`, voice-driven scan; results come back as `awaiting_selection`), `save_discovery` (`index`), `list_saved` (shows saved lights in the UI options list and asks remove / set default / rename), `refresh_lights` (re-read `devices.json`), `intent_rename_light` / `intent_remove_light` / `intent_set_default_light` (`target_str`, matched with `_match_light`: index words `NUMBER_n`, substring either way; an empty target asks via `request_light_*`), and the normal on / off / toggle / colour / lum / temp / rgb commands (`control_bulb`, `adjust_brightness`). The "default light" is the legacy bulb in the `.env` credentials (`update_env_credentials`). Plugs (`_is_plug`, Tuya via `utils/clTuya.py`) share the same targets. Saved lights live in `config/devices.json`, colour names in `entities.json`; the last-used target is persisted (`_load_last_target`) and is what "the light" resolves to.

## `light.set` payload
- `color` (name from `config/entities.json`), `rgb` (`[r,g,b]`, validated 0–255 before any light is touched; an explicit rgb beats a name), `temp` (0–100 → each brand's kelvin range: WiZ 2700–6500, Tapo 2500–6500), `lum`, `light_target`.
- **`ActionRouter` forwards only fields listed in `actions.json`'s schema**: a new payload field must be added there or it silently vanishes (`config.md`).
- pywizlight rescales an rgb inside `PilotBuilder` (150,60,220 → 143,0,255): in tests compare with the library's own output, not the input.

## `jarvis/sys/light_status` (per light)
`name`, `is_on`, `offline`, `brand`, `colour` (capability), `brightness` (%), and `rgb` (colour mode) or `kelvin` (white mode; a Tapo bulb reports `color_temp` 0 in colour mode). Capability order: the light's own `"colour": true/false` in `devices.json`, then WiZ `bulbtype.features.color`, then Tapo `TAPO_MODEL` (l510/l520/l610 are white-only); unknown → it gets the colour button.

## Tapo connection handling (`LightManager._tapo_call`, constants in `clControl.py`)
A bulb allows one session at a time, and the Tapo library (Rust) ignores asyncio cancellation. So every call to a bulb goes through **one per-IP lock**, reuses its logged-in handle (dropped on any error; only a session/handshake error is retried once, so a toggle never runs twice), and is cut off after `TAPO_TIMEOUT`=6 s by `_bounded`, which abandons the call in the background (`asyncio.wait_for` would wait ~20 s for the library's connect timeout). Without this a toggle overlapping a poll gave `SESSION_TIMEOUT`/`Handshake2 failed`, and a bulb off Wi-Fi froze the Lights window.
Polling: `poll_light_status` every `POLL_INTERVAL`=25 s (plugs `PLUG_POLL_INTERVAL`=45 s) and on `poll_trigger`. A failed poll publishes `is_on: null` ("Not responding…") until the third miss makes it `offline`. Every command, successful or not, triggers a re-poll; its result goes out through `_publish_feedback` (fresh connection if the listener's is dead).

## Unknown target
`unknown_target`: a named light matching none of the saved ones publishes `jarvis/feedback` `action: request_light_target` with the saved-lights list and the `pending` command; the daemon asks (`daemon.md`).

## Tests
`tests/test_clControl.py`: `TestExplicitRgb`, `TestLightStatusColourFields`, `TestTapoSessionHandling`, `TestPollingResilience`, `TestFeedbackDelivery`, `TestUnknownLightTarget`; `tests/test_clTuya.py` for the plug.
