# Security Policy

## Supported versions

| Version | Supported |
| :--- | :--- |
| 0.5.x | Yes (AstrBot 4.30.5+, dashboard-only) |
| 0.4.x and older | No (please upgrade; 0.2.x and older are provider-sync versions) |

## Reporting a vulnerability

Please open a private security advisory on GitHub or contact the maintainer
before disclosing details publicly. Include:

- plugin version and AstrBot version,
- a minimal reproduction or the affected code path,
- impact assessment (key exposure, unexpected egress, config loss, …).

We aim to acknowledge reports within 7 days.

## Security model and boundaries

- The plugin is **dashboard-only**: it registers no provider adapter, creates no
  provider sources/models and forwards no inference requests. Model access is
  handled entirely by AstrBot 4.30.5+'s native OpenCode Go provider.
- Network access is limited to the fixed origin `https://opencode.ai` (HTTPS)
  for the documented usage / Console API endpoints; requests do not follow
  redirects and enforce a response size cap. The only third-party runtime
  dependency is `httpx`.
- API keys are read from either the plugin's optional `api_key` config or the
  native OpenCode Go provider entries in AstrBot's own config
  (`provider_sources` / `provider` with type `opencode_go_chat_completion`,
  plus the OpenCode Go Embedding/System One templates as fallback). The plugin
  never writes keys to its own storage, logs, responses or the dashboard page.
  AstrBot's `secret: true` only masks the value in the WebUI; the on-disk config
  is plaintext. Use a dedicated, revocable key.
- Error messages include only status codes and fixed hints; upstream response
  bodies and keys are never included. Key material is redacted in debug logs.
- No subprocesses, `eval`/`exec`, or reads outside the keys/config supplied by
  AstrBot and the optional legacy state file (only checked/deleted during
  one-time migration).
- One-time migration on `initialize`: provider sources/model rows marked as
  created by older provider-sync versions of this plugin (legacy adapter type
  `iomoyu_opencode_provider_chat` and `oc_provider_owner` marker) and the old
  `native-models.json` state file are removed, so the removed adapter type
  cannot leave invalid providers. Native and user-created provider rows are not
  touched. The cleanup is best-effort: failures are logged and never block the
  plugin.
- The optional WebUI quota page calls authenticated plugin Web APIs
  (`/usage`, `/dashboard`). Server-side it may read the Go usage windows,
  `/api/v2/me` and the workspace usage export CSV (90 days: requests/tokens/
  costs, aggregated into totals/top models/daily series) when the configured key
  has the matching scopes. The API key, raw CSV and raw upstream bodies are
  never exposed to the browser; only aggregated numbers and reasons for
  unavailable sections are returned. Only the resolved scopes and permission
  preset from `/api/v2/me` are read server-side for scope hints; workspace,
  credential, key-owner and role details are discarded and never returned.
  Responses are cached (30 s quota, 5 min access/export) and the page ships no
  third-party scripts or CDN assets.
- The dashboard honours the OpenCode key's scopes: without `usage:read` (or when
  the key belongs to a regular workspace member) the usage overview is skipped
  and reports the reason instead of attempting a privileged call.
- The dashboard routes are protected by AstrBot's `plugin` scope: only a
  logged-in Dashboard session or an admin-created AstrBot API key with the
  `plugin` scope can call them, and handlers reject requests without an
  authenticated AstrBot caller identity. AstrBot 4.30's Dashboard has a single
  configured administrator account (no per-user roles), so any authenticated
  Dashboard user is effectively an admin; the page therefore treats them as
  authorized to view workspace-aggregated usage and member display names.
  Deployments that share Dashboard access or plugin-scoped API
  keys with other people should restrict access accordingly. Responses never
  include the OpenCode key, key-owner email, key prefix, workspace ID,
  per-request prompts, raw CSV or raw upstream bodies.
- The plugin's Web API routes (`/usage`, `/dashboard`) are removed from
  `context.registered_web_apis` only when the handler is bound to the
  terminating instance: a hot reload keeps the replacement instance's handlers,
  while disable/uninstall leaves no stale route. A partial registration failure
  rolls back this attempt's routes and restores handlers it replaced.
- Usage exports are streamed and rejected as soon as the 16 MB cap is exceeded
  (including a declared `Content-Length` over the cap), and CSV bodies are
  schema-validated; empty/HTML/malformed exports are reported as unavailable
  instead of being cached as zero usage. Dashboard caches are generation- and
  key-checked so key rotation or overlapping in-flight fetches cannot publish
  stale workspace data. One credential is pinned for the whole dashboard
  aggregation: if the key changes mid-request the snapshot is discarded and
  retried once with the new key (a second change returns 409), so rows from one
  workspace can never be combined with another workspace's account.
- CPU-heavy aggregation (CSV parsing and usage summary) runs in worker threads
  so large workspaces do not block AstrBot's event loop. Summaries are cached by
  the pinned credential + the unique export snapshot + range + UTC date (not by
  second-resolution timestamps or mutable generation counters), bounded to 8
  entries (the map is cleared when full) and invalidated whenever a new export
  snapshot is stored; explicit refresh bypasses them. A superseded worker still
  returns its own result to its caller but never publishes it, so an old
  workspace's aggregate cannot replace the current one.

## Known limitations

- Requires AstrBot `>=4.30.5,<5` (the release that ships the native OpenCode Go
  provider). Reading the native provider's key relies on AstrBot's documented
  provider-source config layout (`provider_sources` / `provider` elements with
  `type: opencode_go_chat_completion`, `key`); if that layout changes in a future
  AstrBot release the dashboard may fall back to the plugin's `api_key` config
  or report "未找到 OpenCode Go API Key".
- OpenCode Zen and provider/model management were intentionally removed in
  0.4.0. OpenCode Go quota data is subject to OpenCode's own API availability,
  scopes and abuse monitoring; account balance/invoices and per-model estimated
  call counts have no public API and are not shown.
