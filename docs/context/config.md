# Config, ActionRouter and per-machine state

Read when editing `config/*.json`, `src/utils/clConfigLoader.py`, `clActionRouter.py`, `clLocalConfig.py`, or adding an action / payload field / core setting.

## Files in `config/`
`actions.json` (action registry), `intents.json` (+ `intents_schema.json`), `responses.json`, `core.json` (per machine), `core.default.json` (template), `profiles.json`, `modules.json` (which services run), `devices.json`, `entities.json`, `keybinds.json`, `system.json`, `grammars/`, `models/`.

## ActionRouter (`src/utils/clActionRouter.py`, singleton)
The one place an `action_id` (e.g. `light.set`, from the fast path or the SLM) becomes an MQTT topic + payload. `prepare(action, **kwargs)` → `(topic, payload)`: starts from the registry's `payload`, then for each field in the entry's `schema`: a passed value of the wrong type **rejects the whole action** (a garbled fuzzy capture must never reach an actuator), else the `default`, else a missing `required` field rejects. **Fields not listed in the schema are dropped silently**, so any new payload field must be added to `actions.json`. `dispatch` = `prepare` + `paho publish.single`; the daemon uses `prepare` and publishes on its own connection. Actuators receive only already-routed MQTT messages. Registry loaded once; `reload()` is manual. **Every process builds its own `ActionRouter` at start** (the daemon, the Web UI, ...): after adding a field to a schema, restart the Web UI too (`restart_module` target `web ui`), or the dashboard's buttons keep sending the old schema and the new field is silently dropped (seen 2026-12-20: a drag-reorder said "That move is not valid" because `from_pos`/`to_pos` never arrived).

## ConfigLoader (`src/utils/clConfigLoader.py`)
`load_json`, `load_and_validate(data, schema)` (JSON Schema, fail-fast), `update_json_atomic(file, callback)` (how services rewrite `core.json` safely). **Only `intents.json` is schema-validated today.** `.agents/AGENTS.md`: no legacy-compat fallbacks, keep configs on the strict modern schema.

## `core.json` is per machine and gitignored
Services rewrite it at runtime and it holds audio devices, `hardware`, `stt_model`. The tracked template is `config/core.default.json`. `src/utils/clLocalConfig.py` creates `core.json` from it and adds keys the template gained later, never overwriting a value (run by `clJarvis.py` at start, `ConfigLoader.load_json` and the test `conftest`). **A new core setting therefore goes in the template.** `python src/utils/clLocalConfig.py --profile lite|full` applies a hardware tier from `profiles.json` (lite = integrated graphics / 12 GB: CPU Whisper `base`, Piper, no GPU layers) and records `settings.performance_profile`. Pulling the commit that untracked `core.json` makes git delete or refuse a machine's existing copy: back it up first, restore after.

## Hot reload
Only the daemon reloads `intents.json` and `responses.json` (mtime poll, 5 s). Everything else needs a restart of its service.

## Redis
`src/utils/clRedisClient.py` (pooled client, `REDIS_HOST/PORT/DB` in `.env`) **is not used by any service**, and `tests/test_redis_migration.py` is empty. State is still in JSON files under `data/` and `config/`. Treat Redis as an unstarted idea, not a half-done migration.

## When you change `intents.json`
The action and reply models must be regenerated/retrained together: `training/CLAUDE.md`.

## Tests
`tests/test_clConfigLoader.py`, `tests/test_clLocalConfig.py`; `tests/conftest.py` builds `core.json` from the template.
