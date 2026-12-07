# whisper-mcp proxy

An MCP (Streamable HTTP) tool server that lets a LLM (via Open WebUI)
transcribe large audio files by driving your already-running **Interview
Transcriber** app (FastAPI on `:8765`). It owns no models and does no GPU work —
it discovers files, submits jobs through the app's existing queue, polls status,
and returns transcript content. Outputs land in `outputs/<group>/<job_id>/` exactly
as the web UI produces them.

This is a standard Streamable HTTP MCP server at `/mcp`, so any Streamable HTTP
MCP client can connect. **Note:** with `mcp >= 1.28` the endpoint is
`/mcp` (NO trailing slash) — `/mcp/` 307-redirects to `/mcp` and drops the POST
body.

## Files

| File | Purpose |
|------|---------|
| `mcp_proxy.py` | FastMCP server, `httpx` client to `:8765` |
| `requirements-mcp.txt` | `mcp` + `httpx` + `uvicorn` (installed into the app's `.venv`) |
| `whisper-mcp.service` | systemd service unit (user or system) |

## Tools exposed to MCP clients

- **`list_whisper_models()`** — model table with VRAM/speed/accuracy (int8/CUDA
  footprints). The transcribe tool enforces choosing one.
- **`list_audio_files()`** — scans the app's `uploads/` dir; returns name, path,
  size, duration, whether already transcribed, and timestamped JSON availability.
- **`transcribe_audio(audio_path, whisper_model, language?, num_speakers?, group?)`**
  — **required** `whisper_model`. If empty/invalid, returns the model list and
  tells the LLM client to ask you first. Pre-flight VRAM warn (non-blocking). Submits via
  the app's multipart `/api/transcribe`; returns `{job_id, status:"queued"}`.
- **`get_job(job_id, include_preview=false)`** — poll until `done`; by default,
  returns status and metadata only, without fetching transcript content. Use
  `read_transcript_segments` for timed transcript text. Set `include_preview`
  to `true` for the legacy bounded plaintext and timestamped previews, plus
  `txt/srt/json` paths.
- **`read_transcript_segments(job_id, start_s?, end_s?, cursor?, max_segments?, include_words?)`**
  — preferred read-only, timestamp-aware transcript retrieval. It fetches the
  app's `/api/preview/{job_id}/json` response over HTTP, returns bounded whole
  segments with stored seconds-based timestamps and speaker labels, and includes
  provenance, coverage, stable segment IDs, and pagination metadata. Windows
  use half-open `[start_s, end_s)` filtering; any overlapping segment is
  returned whole and marked if it crosses a boundary. The app stores word
  records rather than timed segment records, so segments are deterministically
  grouped at speaker changes, pauses over 1.5 seconds, 5-second duration, 80
  words, or 240 joined text characters. Thai/CJK tokens use the app's
  script-aware joining behavior; token text and punctuation are not normalized.
  Pages are limited to 100 segments and 64 KiB. A single source token is not
  split; if a segment exceeds the response limit it is reported explicitly
  without truncation or skipped tokens.
  `include_words` defaults to false. For every continuation call, repeat the
  original `start_s`, `end_s`, `max_segments`, and `include_words` values and
  pass `next_cursor` unchanged; cursors are tied to the source JSON content and
  those options. Restart retrieval if a cursor is rejected as stale or
  incompatible. Missing or malformed timed JSON is reported explicitly;
  timing is never estimated from plaintext.
- **`read_transcript_chunk(job_id, start_char, max_chars?)`** — legacy plaintext
  retrieval by zero-based character offsets, not audio time. Keep it for
  compatibility; use `read_transcript_segments` for timed retrieval.
- **`list_jobs(group?, filename_contains?, limit=5, cursor?)`** — lightweight
  job metadata only, including whether timestamped JSON is listed. Results are
  ordered by `created_at` then `id`, ascending. Limits are clamped to 1–20 and
  each response is capped at 8192 UTF-8 bytes. Continue with the opaque
  `next_cursor` unchanged; a cursor is valid only for the same filters.
- **`search_transcripts(query, group?, job_ids?, all_groups?, max_results?, context_chars?, snippets_per_hit?, cursor?)`**
  — searches transcript text only; use `list_jobs()` for filename or
  identifier lookups. A group or non-empty `job_ids` list is required unless
  `all_groups=true` is deliberately supplied. Pages default to 5 jobs (maximum
  10), with one snippet per job (maximum 2) and 160 characters per snippet
  (maximum 300). The serialized response is limited to 12,288 bytes; snippets
  label truncation explicitly and never include estimated timing. Each call
  scans at most 50 transcripts and reads approximately 50 MiB of source text.
  Check `search_complete`, `stop_reason`, and `has_more`, and pass
  `next_cursor` unchanged to continue a partial or paginated search.

`list_audio_files`, `search_transcripts`, and `get_job` also direct callers to
`read_transcript_segments` for the preferred timed route. Transcript search is
still plaintext-based; it does not calculate time ranges. Use `list_groups()`
or `list_jobs()` to discover a narrow search scope before searching.

## Install dependencies (operator-managed host)

```bash
cd ~/interview-transcriber
./.venv/bin/pip install -r requirements-mcp.txt
```

## Example deployment (private research network)

As an example, a private deployment may use the repository `.venv` and bind MCP
on `172.21.0.1:8002`; that address is an example bind address, not a
requirement — choose any address and port that your clients can reach. An
operator deploying proxy changes in that deployment should update the
operator-managed service code and restart **only** `whisper-mcp-private.service`
(the operator's own deployment unit name; yours may differ); the transcription
app does not need restarting. See [Deploying timestamped retrieval](#deploying-timestamped-retrieval) for the
restart command and read-only smoke test.

## Connecting an MCP client

Point your MCP client at `http://HOST_IP:8002/mcp` (no trailing slash; `HOST_IP`
is the address of the machine running the proxy). Clients typically ask for a
transport type (Streamable HTTP), the server URL, and authentication (none for
this server).

### Example: Open WebUI

1. Open `http://HOST_IP:3000`, log in as admin.
2. **Admin Panel → Settings → External Tools → +**.
3. Add a tool server:
   - **Type:** MCP (Streamable HTTP)
   - **URL:** `http://HOST_IP:8002/mcp` (NO trailing slash with
     `mcp >= 1.28`; `/mcp/` 307-redirects and drops the POST body)
   - **Auth:** None
   - **ID:** `whisper`
   - **Name:** Whisper Transcription
4. Save. Then **Admin Panel → Settings → Models**, edit your model, enable the
   Whisper Transcription tool.

**If your MCP client runs in Docker** and cannot reach the host process
directly, use `http://host.docker.internal:8002/mcp` and add to that client's
service in its compose file:

```yaml
    extra_hosts:
      - "host.docker.internal:host-gateway"
```

## Verify the handshake

```bash
curl -i -X POST http://localhost:8002/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}},"id":1}'
```

You should get `200` with a JSON-RPC `result` whose `serverInfo.name` is
`"interview-transcriber"` (SSE-framed, plus an `mcp-session-id` header). If you
get a `307`, you used `/mcp/` (trailing slash) — drop it and use `/mcp`.

## Using it from an MCP client chat

Drop a file into the app's uploads dir:

```bash
cp /path/to/interview.mp3 ~/interview-transcriber/uploads/
```

Then in Open WebUI, with the Whisper tool enabled, ask the LLM client:

> Transcribe `20260401_ARINT003.mp3` (Thai, 2 speakers) and summarize the themes.

The LLM client will: ask which model (or you tell it `large-v3-turbo`), call
`transcribe_audio`, poll `get_job` until done, then read the returned transcript.
The `.txt`/`.srt`/`.json` also land on disk at
`~/interview-transcriber/outputs/MCP/<job_id>/`.

## Hardware notes (co-resident LLM inference on the same GPU)

- The app already serializes GPU jobs via its async `_job_queue` and releases
  VRAM after each job (whisper + pyannote run as subprocesses that exit per job).
  **The proxy adds no GPU work and no second lock** — it only enqueues. Safe
  alongside a co-resident LLM on the same GPU by design.
- `transcribe_audio` returns the live VRAM reading (via `/api/vram`) and, if free
  VRAM < `VRAM_WARN_MB` (default 2048 MiB), a non-blocking warning suggesting a
  lighter model or waiting for the co-resident LLM to idle.
- Default `large-v3-turbo` (int8 ~1.5–2.5 GB) is the right co-resident choice.
  Use `large-v3` (int8 ~2.5–3.5 GB) for max accuracy when the co-resident LLM is idle.

## Configuration (env vars)

| Var | Default | Notes |
|-----|---------|-------|
| `TRANSCRIBER_URL` | `http://localhost:8765` | The transcriber app base URL |
| `TRANSCRIBER_DIR` | script dir | Repo root (where `uploads/` + `outputs/` live) |
| `UPLOADS_DIR` | `<TRANSCRIBER_DIR>/uploads` | Scanned by `list_audio_files` |
| `OUTPUTS_DIR` | `<TRANSCRIBER_DIR>/outputs` | Read `jobs.json` for transcribed-flag |
| `PORT` | `8002` | MCP listen port |
| `HOST` | `0.0.0.0` | Bind address; choose an interface reachable from your clients |
| `MCP_ALLOWED_HOSTS` | `whisper-mcp:*`, `host.docker.internal:*`, `localhost:*`, `127.0.0.1:*`, `[::1]:*` | Comma-separated `host[:port]` entries for the Streamable HTTP Host-header allowlist (DNS-rebinding protection). Setting it REPLACES the default list entirely, so include every host header your clients may send (for example your LAN or VPN address or a DNS name). |
| `VRAM_WARN_MB` | `2048` | Free-VRAM threshold for the non-blocking warning |
| `MAX_TRANSCRIPT_CHARS` | `4000` | Truncate plaintext preview in `get_job` response |

## Optional streamlining (not implemented)

Multipart submission re-uploads each file over loopback and duplicates it in
`uploads/` (the app prefixes the name with `<job_id>_`). For very large files you
could add a ~20-line `POST /api/transcribe-path` endpoint to `app.py` that
accepts a path already in `uploads/` and skips the copy, then point the proxy at
it. Not needed for correctness — loopback copy is fast.

## Deploying timestamped retrieval

This repository change does not deploy or restart services. The tracked
`whisper-mcp.service` is documented as a systemd **user** unit, but this does not
establish which manager installs the separately named
`whisper-mcp-private.service`; verify its installation scope on the operator's
deployment. Restart **only** that private MCP service with the manager where it
is installed; do not restart the transcription app. Its configured command
should use the repository `.venv` and bind MCP on `172.21.0.1:8002`:

```ini
ExecStart=/path/to/interview-transcriber/.venv/bin/uvicorn mcp_proxy:mcp.streamable_http_app --factory --host 172.21.0.1 --port 8002
```

Use exactly one of these commands, matching the manager where the unit is
installed:

```bash
# If installed as a user unit:
systemctl --user restart whisper-mcp-private.service
# If installed as a system unit:
sudo systemctl restart whisper-mcp-private.service
```

After restarting, refresh tool discovery in the private MCP client if it does
not show `read_transcript_segments`.

Read-only post-deployment smoke test (replace the job ID with one supplied by
the operator; this does not submit or modify a transcription job):

```text
read_transcript_segments(
  job_id="<operator-supplied-job-id>",
  start_s=0,
  end_s=600,
  max_segments=50,
  include_words=false
)
```

If the first call returns `has_more=true`, continue with the returned cursor and
repeat every original option (replace the cursor placeholder with the returned
`next_cursor`):

```text
read_transcript_segments(
  job_id="<same-operator-supplied-job-id>",
  start_s=0,
  end_s=600,
  cursor="<returned-next-cursor>",
  max_segments=50,
  include_words=false
)
```
