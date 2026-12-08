# SQLite task 10: editor, exports and MCP compatibility

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-10-transcript-integration
Dependencies: approved contracts plus task 03 artifact utilities (PR #19), task 05 transcript repositories (PR #21), and task 08 application storage seam (PR #24), including transitive prerequisites. Coordinate with task 09 (PR #25); integrate after it when app.py ownership overlaps.

## Agent instructions

Read docs/sqlite-migration-plan.md, approved audit/contracts and prerequisite interfaces. Update from feature/sqlite after prerequisites are integrated. Implement only transcript/editor/export/MCP storage integration. Keep draft and coordinate application wiring rather than creating a second authority.

## Scope

- Connect transcript viewing/editing, speaker rename/merge and correction dictionaries to revision-backed storage.
- Preserve original machine results, honest legacy provenance, timing precision, Thai/Unicode and agreed edit-concurrency checks.
- Generate TXT/SRT/JSON exports from an explicit revision using shared staging/publication and artifact metadata interfaces. Keep revision/artifact association and refresh/failure states clear.
- Preserve API/browser behavior and synchronized audio navigation unless an intentional contract change is reviewed.
- Preserve MCP explicit group/job/all-groups scope, search semantics, segment retrieval, chunk character offsets, next-position behavior and content fingerprints.
- Audit direct filesystem reads in mcp_proxy.py; keep the backend the storage authority and avoid replicating SQL/cache state in the proxy.
- Define whether manual edits to exported files are supported; exports must not silently compete with authoritative DB revisions.
- Avoid loading all transcripts for list endpoints or polling.

## Ownership and exclusions

Own agreed transcript/editor/dictionary/export routes and minimal client/MCP changes with contract tests. Coordinate app.py edits with task 09; declare any additional dependency instead of copying its implementation. Use shared repositories and file-lifecycle primitives.

No FTS/vector indexing, changed search scope semantics, schema redesign, importer/cutover, queue recovery, automatic legacy relocation, model/GPU changes, live-data access or unrelated UI redesign.

## Acceptance

- Existing editor/speaker/dictionary behavior passes agreed contract tests against synthetic data.
- Edits create traceable revisions; stale saves cannot silently overwrite newer edits.
- Exports correspond to the intended revision and failures cannot advertise stale content as current.
- Thai text, speaker labels, timestamps and word payloads survive view/edit/export.
- MCP scoped search, segment reads, offsets and fingerprints retain documented semantics; revision changes are detectable.
- Audio synchronization and safe artifact download references remain valid.
- No competing proxy persistence authority, fallback JSON writes or unbounded transcript loads.
- Tests use temporary databases/files and fake runtime services, with actual results and platform limits reported.

## Handoff

Report head SHA, wired routes/client contracts, export/revision consistency decisions, manual-file-edit policy, actual tests/skips, limitations and cutover blockers. Do not merge, deploy, migrate live data, restart services, or claim complete offline/GPU/deployment validation from mocked tests.
