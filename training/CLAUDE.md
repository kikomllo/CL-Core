# training/ context (SLM pipeline)

Loaded automatically when working under `training/`. Everything else: the root `CLAUDE.md`. **Voice training (Piper fine-tune, the voice dataset, the Ultron voice) is not here: read `docs/context/voice-training.md`.**

## What lives where
`training/tools/` (generators, notebook scripts, benchmarks, voice tools) and `training/data/` (the `.jsonl` datasets, `benchmark_suite.json`, gitignored voice data) are deliberately separate from the runtime so this reads as its own sub-project. `config/intents.json` and `config/grammars/intent_schema.gbnf` stay in `config/` because the runtime reads them too (`nlp/clIntentEngine.py`, `nlp/clSLM.py`); only `gen_dataset.py` writes the grammar. A dedicated `training/.venv` holds the heavy training-only stack (`torch`, `unsloth`, `bitsandbytes`, `trl`, `peft`, `accelerate`; `training/requirements.txt`, **install order matters**: read its header, `unsloth`/`trl` otherwise replace a CUDA torch with a CPU wheel); the runtime venv only ever needs `llama-cpp-python`. Gitignored outputs: `outputs_action/`, `outputs_reply/`, `jarvis-brain-v2/`, `jarvis-reply-v1/` (and `*_gguf/`), the `*_log.txt` files.

## Two models
- **Action model** (Qwen2.5-0.5B-Instruct, grammar-constrained): classifies a command into `action_id` + args. Live: `models/jarvis-brain-v2-q4_k_m.gguf`.
- **Reply model** (SmolLM2-360M-Instruct, no grammar): phrases the spoken JARVIS-voiced confirmation for an already-decided action. Live: `models/jarvis-reply-v1-q8_0.gguf`.
**A change to `config/intents.json` (a new intent, a changed template) generally needs both regenerated and retrained together**: the action model's grammar and the reply model's phrase bank key off the same intent set. Batch intent changes so the (GPU-heavy, ~50 min per model) retrain happens once: see `docs/todo.md`.

## Retraining recipe
1. `python training/tools/gen_dataset.py`: regenerates **both** `training/data/synthetic_lora_dataset.jsonl` and `config/grammars/intent_schema.gbnf` from `intents.json` in one pass. The `.gbnf` is generated ("do not hand-edit"; its `action_id`/`action` enums come straight from `intents.json`): change intents, re-run, never edit the grammar.
2. `python training/tools/gen_reply_dataset.py`: regenerates `training/data/reply_lora_dataset.jsonl` from `intents.json` plus the script's own `PHRASE_BANK` / `SLOTTED_PHRASES` / `FOLLOWUP_PHRASES`. **A new intent needs a `PHRASE_BANK` entry or it silently gets no spoken confirmation.** `training/tools/listen_reply_samples.py` plays samples in the live TTS voice to judge wording before training.
3. Train: copy cells into a Kaggle/Colab notebook, or run locally on a CUDA GPU in `training/.venv`. `training/tools/kaggle_train_all.py` trains **both** (action, frees the GPU, then reply): the normal path (notebooks need both `.jsonl` as inputs; locally it finds them in `training/data/`). `kaggle_train.py` / `kaggle_reply_train.py` retrain one model.
4. `python training/tools/benchmark_slm.py`: runs `training/data/benchmark_suite.json` against the action GGUF under the grammar (`llama-cpp-python`) and reports per-category pass rates. Run it before promoting a GGUF. The reply model has no pass/fail benchmark: judge it by ear (`listen_reply_samples.py`).
5. `python training/tools/compare_slm_decoding.py` next to the benchmark: free decoding must stay ~99 % valid and match the constrained answer (see Fast decode).
6. Promote: `python training/tools/swap_models.py --stop` backs up the live GGUFs to `models/backup_before_<tag>/`, stops the ecosystem, waits for the daemon to release the files and replaces them (same names, so then `python boot.py` is all that is left; Claude's sessions cannot do it, the repo denies reading `models/`). Only if a file has a new name: point `config/core.json` → `settings.slm_settings.model_path` (and `reply_slm_settings.model_path`) at the new GGUF **and** keep `MODEL_PATH` in `benchmark_slm.py` on the same file (it is hardcoded, independent of `core.json`). Update `docs/todo.md` and, if categories were added, `benchmark_suite.json`.

## Model config (`core.json`)
`slm_settings` and `reply_slm_settings` each carry `model_path` and `model_url`. If the file is missing from `models/` at boot, `nlp/clSLM.py` `ensure_gguf_exists()` downloads it from `model_url` (a Hugging Face `resolve/main/...` link; currently `Kikomlo/jarvis-brain-v2` and `Kikomlo/jarvis-reply-v1`). Neither is a stock model, so there is no hardcoded fallback: an empty `model_url` with a missing file just disables that engine with a clear log line.
**Fast decode** (`slm_settings.fast_decode`, default true when the schema parses): the runtime decodes freely and validates against the schema parsed from the `.gbnf` (`nlp/clIntentSchema.py`), re-running under the grammar only when the output is invalid; the grammar is ~4× slower per token. So **the grammar file stays the single source of truth for what is valid**, and each new GGUF gets the `compare_slm_decoding.py` check.

## Gotchas
- Tests: `tests/test_clSLM.py` (engines), `tests/test_clIntentSchema.py` (the grammar-derived schema), `tests/test_clNlp.py` (intent engine), daemon tests for routing; there is no test that the datasets are in step with `intents.json`: regenerate and diff.
- Training load starves audio: do not judge TTS voices while a job runs (voice-training.md).
- Do not read `models/` or grep into `training/` caches (`.venv`, `outputs_*`, the model dirs): they are huge.
