# Plan: make model identity, availability, and selection non-hard-coded

Status: draft for review. No code written. Scope: Whisper model handling, model
selector options, displayed defaults, and installer model selection. Explicitly
out of scope: installer consolidation, CUDA wheel pinning, token-file cleanup,
arbitrary local model directory discovery, i18n, diarization presets.

## 1. Current state

Model identity exists in four places that already disagree:

- `templates/index.html:157-164` — static `<select>` with six options, `large-v3-turbo` marked selected.
- `mcp_proxy.py` — nine-entry `WHISPER_MODELS` catalogue with hand-written VRAM/speed/WER prose,
  plus a `_VALID_MODELS` gate. A comment in the catalogue points at `app.py`'s copy because the two
  cannot be trusted to stay in sync.
- `app.py:952-958` — `_th_models` set of Thai HF repo IDs used to force `language='th'`.
- `whisper_worker.py:239` — `WhisperModel(model_size, device=..., compute_type=...)`,
  no `download_root`; `scripts/probe_compute.py` hardcodes `large-v3-turbo` for the smoke probe.

Nothing enumerates what is actually on the machine. There is no models endpoint; grep finds no
`HF_HOME`, `HUGGINGFACE_HUB_CACHE`, `HF_HUB_CACHE`, or `download_root` anywhere in the repo, so the
worker uses the Hugging Face default cache and downloads on first use. `list_whisper_models()`
returns the static catalogue whether or not any weights exist.

Displayed defaults disagree with backend defaults: `index.html:202` renders value 30 with
"30s default" while `app.py:1348` has `adv_chunk_length: int = Form(20)`; `min_silence` appears as
0.7 at `app.py:469` and as a Form default at `app.py:1354`, `min_turn_duration` as 1.5 in
`_merge_short_turns` (`app.py:633`) and as 1.2 in the Form default (`app.py:1353`).

`requirements-mcp.txt` states the proxy is an HTTP client that does not need the model runtime.
That boundary is preserved: the proxy never inspects disk.

`compute_settings.py` already models the pattern worth copying: schema version, validation, atomic
save, env-var path override, and tests in `tests/test_compute_settings.py`.

## 2. Authority model

The transcriber is the sole runtime authority for model identity, availability, and validation.

- `config/models.json` is a packaged **catalogue** (Whisper-only in v1), parsed by
  `model_registry.py`. Exactly one authority serves live availability from it.
- The installer's `--list-models` reuses the same parser to print what is *catalogued*, before any
  service exists. It is not a second authority: it makes no claim about what is present on disk or
  usable on this worker.
- The MCP proxy holds no catalogue of its own. It calls the transcriber.

Catalogue entry fields (v1): `id`, `engine` (`whisper`), `label`, `source` (HF repo id),
`revision` (the revision the loader requests), `aliases` (other public IDs mapping to this same
source), `languages`, `language_hint` (optional, replaces the name-substring hack),
`estimated_vram_gb`, `default` (at most one true).

Existing model IDs are preserved verbatim so previously submitted jobs and saved settings keep
working.

Canonical IDs and aliases share one global namespace. At catalogue load time, reject duplicate
canonical IDs, duplicate aliases, aliases that collide with any canonical ID, and self-aliases. Each
accepted identifier resolves directly to exactly one canonical entry; alias chains are not
supported. Selection through an alias uses that entry's source, revision, and language metadata.

## 3. API contract: `GET /api/models`

Response carries, per entry:

- `catalogued`: always true for listed entries.
- `present`: `true`, `false`, or `null`. `true` when the resolved snapshot directory exists and
  `model.bin` and `config.json` resolve through it to real bytes — directory presence alone does not
  qualify. Demonstrably missing files, broken symlinks, and partial snapshots report `false` with a
  `reason` string. `null` when inventory cannot determine presence at all — missing worker
  interpreter, cache helper failure, or permissions/`I/O` errors that prevent inspection (an
  unreadable file is unknown inventory, not an absent model) — accompanied by a machine-readable
  `inventory_error`. "Couldn't determine" is never reported as absent, so a permission problem
  never surfaces as "download required".
- `verified_usable`: `true` or `null` in v1 — "last smoke test passed for this configuration",
  keyed to (model id, snapshot revision/hash, resolved worker interpreter path, device, compute
  type). Not persisted in v1. `null` before any test, after a restart, or after any change to a key
  input. Never `false`: absence of a test is not evidence of unsuitability. A failed smoke test
  clears `verified_usable` back to `null` and records `last_test_status: "failed"` plus the error in
  `last_test_error` — a previous pass must not remain the headline result after a newer failure.
  Failures are never encoded in the `verified_usable` field itself.
- `download_required`: true only when absence is established (`catalogued && present === false`);
  `false` when `present` is `true`; `null` when presence is unknown.

Top level also carries `effective_default` (resolved, may be null), `configuration_error`
(populated when `WHISPER_MODEL` is invalid), and `catalogue_version`.

A 200 response always returns the full catalogue with per-entry state; unavailable entries are
labelled, not omitted. Because `present` may be `null`, the endpoint still serves the catalogue when
the worker environment is not installed.

Inventory resolves each public model `id` to its configured Hugging Face repository (`source`) at
the revision the loader will request, and inspects *that* resolved snapshot — not an arbitrary
complete snapshot elsewhere in the repository cache. Where existing public IDs share one source, the
catalogue preserves them as explicit `aliases` of a single entry, so their identity cannot silently
re-point. Without this rule, inventory could certify one cached revision while production loads
another.

Presence check is deliberately a *presence* check. The supported loader is CTranslate2 via
faster-whisper, where `model.bin` and `config.json` are load-bearing; `tokenizer.json` appears in
some converted repos and not others, so it is not in the checklist. Proof that a snapshot can
decode offline comes only from the offline decode test (section 10, M3).

## 4. Cache resolution: follow the worker

Inventory, prefetch, and production must all read the same location the worker will read.

- `worker_runtime.py:38` maps `ROLE_WHISPER` to `WHISPER_WORKER_PYTHON`; `:42` makes `.venv` a
  *fallback*, not a pin. Never assume `.venv`.
- `worker_runtime.py:138-144` copies `os.environ` into the child and forces `HOME`. Therefore a
  cache variable set in the app process propagates to the worker — and inventory must be computed
  from the same env dict `build_worker_env` would produce, not from the app's own `Path.home()`.

Do not reimplement Hub precedence. Use a lightweight helper that, under the selected worker
interpreter and the env the worker will receive, imports `huggingface_hub.constants` and reads
`HF_HUB_CACHE`, without loading a model or importing torch.

Documented precedence, to be matched exactly (verified empirically against
`huggingface_hub` 2.6.0 in a scratch venv):

```
HF_HUB_CACHE                     # modern override, wins outright
HUGGINGFACE_HUB_CACHE            # legacy override
$HF_HOME/hub                     # HF_HOME is a base dir, not a cache override
$XDG_CACHE_HOME/huggingface/hub  # when HF_HOME unset
~/.cache/huggingface/hub         # final fallback
```

Empirical results: all three vars set → `HF_HUB_CACHE` wins; `HF_HOME` + legacy → legacy wins;
`HF_HOME` alone → `$HF_HOME/hub`; `XDG_CACHE_HOME` alone → `$XDG_CACHE_HOME/huggingface/hub`;
none → `~/.cache/huggingface/hub`.

The helper's fallback is provisional and must not be over-read. This container's `.venv` does not
have `huggingface_hub` installed (verified: `ModuleNotFoundError`), though the real deployment gets
it transitively via faster-whisper, so the helper must degrade to the documented precedence above
and report which mode produced the path (module-derived vs. fallback).

Catalogue-only operations do not resolve a worker or inspect its cache. `--list-models` prints
metadata only, so it never invokes cache resolution and never requires the fallback. For live
inventory, a fallback-derived path is reported diagnostically and does not establish worker
readiness: a path that the worker's own `huggingface_hub` could not confirm proves nothing about
whether that worker can run. Helper failures other than a missing Hub dependency are reported
distinctly through `inventory_error` rather than silently treated as import failures.

## 5. Selection, precedence, and validation

Two resolutions, never conflated:

```
effective_default:      WHISPER_MODEL        ->  packaged default
per-submission model:   explicit selection   ->  effective_default
```

Both use the same validation and resolution helpers. `effective_default` is what `/api/models`
reports, what the browser selects, and what the smoke probe uses unless explicitly overridden. A
per-submission resolution is what is passed to the worker as `model_size`.

Validation happens in the transcriber before enqueue:

- Unknown explicit model id → 400, no job created.
- Invalid `WHISPER_MODEL` → configuration error. Log it at startup, keep the service up, return the
  catalogue with `effective_default: null` and a populated `configuration_error`. Submissions that
  omit the model are rejected; explicit valid selections still proceed. A bad default is visible
  and blocking for default-driven submissions, without disabling otherwise usable models.

## 6. Language fallback (Thai)

Regression test first, pinning current semantics before anything moves:

1. Language unset and a Thai-catalogue model → worker runs with `th`.
2. Explicit `language='th'` or any explicit language → always wins, unchanged.
3. Language unset and a non-Thai model → unaffected.

The backend rule (`app.py:958`) applies only when the parsed language is `None`. The browser
heuristic (`static/js/app.js:480-484`) fires on `languageSelect === 'auto'` *plus* a substring match
for `-th-` or `/whisper-th` in the model name — different trigger conditions, and pure naming
coincidence. It is **removed**, not migrated: the substring heuristic would auto-select `th` in cases
where the backend does not. `language_hint` in catalogue metadata becomes the only copy, and the
regression test above constrains it.

## 7. MCP proxy behaviour

`list_whisper_models` calls `GET /api/models` and returns the existing MCP response shape through an
explicit response adapter: legacy fields and their types are retained, and new fields (availability
state, `stale`, `age_seconds`, reason strings) are surfaced additively. The adapter is deliberate,
not a passthrough — "proxy the endpoint" does not mean returning the new API payload verbatim.

Degraded modes, per upstream, in-memory:

- Timeout or connection failure: serve the last successful response from that upstream, marked
  `stale` with its age in seconds. A failed refresh does not reset the clock. After 300 s
  (5 minute v1 default, configurable) return "catalogue unavailable".
- 404 from the models endpoint: report "upstream needs upgrade" immediately. Do not serve stale.
- No previous success and upstream down: "catalogue unavailable".

No static list ships in the proxy. A static fallback would make removed or renamed models look
valid again, which is exactly the drift this work removes. Degraded metadata is additive; a test
asserts an existing client tolerates the extra field.

The proxy lists models; it does not download them. Prefetch is not an MCP concern.

## 8. UI changes (deliberately narrow)

- `index.html:157-164`: keep the `<select>` element and its id, empty it; populate from
  `/api/models`. Selection reflects `effective_default`.
- Loading and error contract: the selector renders disabled with "Loading models..." until
  `/api/models` returns. On failure it shows an actionable error and submission without a valid
  model is blocked. When `effective_default` is null it shows "Select a model" rather than letting
  the browser silently select the first entry; an explicit valid selection remains usable when the
  configured default is invalid (section 5).
- `app.js:480-484`: delete the name-based language heuristic.
- Numeric defaults (`index.html:202` and the `advChunkLength` value): render from backend-owned
  values so the 30-vs-20 and min_silence/min_turn_duration discrepancies cannot recur. The backend
  Form defaults (`app.py:1348-1354`) stay the single source. This covers both the HTML input
  `value` attributes and the JavaScript initialization that runs on load — displayed values and
  submitted values must agree.
- `index.html:211`: replace the deployment-specific placeholder (Suphanburi aquaculture tilapia)
  with a neutral one.
- Ordinary English labels, hints, and engine-neutral text stay in the template. Engine names baked
  into labels (e.g. "Transcription (Whisper)") become neutral wording.

Not doing: `ui_hints.json`, full i18n, `presets.json`, moving diarization presets out of
`app.py:1397-1400`. Those add configuration without addressing the drift, and each would need its
own justification.

## 9. Installer and prefetch

Sequenced last, after server-side selection works.

- `--list-models`: print the catalogue (id, label, languages, source) by reusing the registry
  parser. Works offline, before the service starts, before worker deps are installed, and never
  resolves a cache (section 4).
- `--model <id>`: validate against the catalogue, write `WHISPER_MODEL` into `.env`. No interactive
  prompt without the flag (existing behaviour preserved).
- `--prefetch`: opt-in. Download into the *worker-resolved* cache (section 4) using the worker's
  env, without loading a model on a GPU.

Not doing in this change: consolidating `setup.sh` and `install.py`, resolving the cu128
(`setup.sh:36`) vs cu126 (`install.py`, `scripts/setup_worker_envs.py`) discrepancy, or unifying
`.hftoken` / `.hf_token`.

`.env` correctness is verified through the actual service launch path, not by reading back the file
the installer wrote.

## 10. Milestones and acceptance

**M1 — Runtime contract and catalogue.**
`config/models.json`, `model_registry.py` (imports no torch), cache helper, `GET /api/models`,
fixture tests: complete snapshot, partial snapshot, broken symlink, non-default cache path,
worker-interpreter override via `WHISPER_WORKER_PYTHON`, the three-variable precedence fixture
(`HF_HOME`, `HUGGINGFACE_HUB_CACHE`, `HF_HUB_CACHE` set to three different dirs; modern wins), the
unknown-inventory cases (missing interpreter, inaccessible cache, permission/`I/O` inspection
failure → `present: null` with `inventory_error`, not `false`), and the alias-namespace cases:
duplicate canonical ID, duplicate alias, alias colliding with a canonical ID, self-alias are each
rejected at load; alias chains are not resolved. One acceptance case proves a previously supported
alias still works both as an explicit submission and as `WHISPER_MODEL`, with `/api/models`
returning the canonical `effective_default`.
Acceptance: every currently supported ID resolves with correct state against a real host cache —
not a row count.

**M2 — Clients switch to the API.**
Browser and MCP both read `/api/models`; validation before enqueue. Stale/404/unavailable proxy
modes implemented and tested.
Acceptance: identical IDs and states in both clients; omitted model resolves to configured default;
unknown ID rejected pre-queue with no job created; `present: null` renders as its own state and is
never shown as "download required"; `tests/ui_behavior` gains behaviour checks for selector
population, disabled-until-loaded state, the "Select a model" case, and displayed-versus-submitted
numeric agreement (`test_ui_static.py` only regexes element ids and endpoints, so it can see that
the select exists but not that it is populated). The M2 review inspects both the HTML input values
and the JavaScript initialization.

**M3 — Installer controls.**
`--list-models`, `--model small`, `--prefetch`; launch through the normal service path; worker
decodes a fixture with networking disabled.
Acceptance: with network disabled the job succeeds from cache alone. If the acceptance job enables
diarization, pyannote assets are pre-staged separately; otherwise the test runs Whisper-only and
tests only the Whisper prefetch feature.

**Headline acceptance test (the drift this work exists to eliminate):**
change `WHISPER_MODEL` once, restart the service through its normal launch path (hot reload is out
of scope) — the browser's selected default, an MCP submission that omits the model, and the
production smoke probe all resolve to the same id. Paired with the Thai regression test covering
both automatic fallback to `th` and an explicit override.

## 11. Decisions closed in v1

- MCP stale response: in-memory, per-upstream, up to 5 minutes; age reported; clock not reset by a
  failed refresh; expiry → "catalogue unavailable"; 404 → "upstream needs upgrade".
- Smoke-test state: session-only, in memory, `verified_usable` is `true` or `null`. Described as
  "last smoke test passed for this configuration", never as a durable property of the model.
  Revisit persistence only if restart-to-restart history becomes an operational requirement.
- Local model directories: deferred. v1 supports only an operator-configured HF cache. If local
  artifacts are needed later, start with explicit catalogue entries mapping stable ids to
  operator-configured directories, never by auto-publishing everything under a root.
