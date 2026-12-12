# 0.2.5 — Choose your Google account with a login link

- `start_google_login` (also available as `gtm_authenticate`) returns a short-lived
  Google account-selection link without opening a browser. Open it on the MCP host
  and check `google_login_status` with the returned ID.
- CLI login prints the link before waiting; read-only permissions, local token
  storage and the existing status tools are unchanged.

# 0.2.4 — Consistent desktop setup and local connection status

- Add `connection_status`: actual server version, configured/incomplete, local auth
  state, `live_access: not_checked` and a concrete next step. No refresh, browser,
  API call or filesystem writes. Tokens imply `unknown`, never live authentication.
  Existing `gtm_auth_status` and all GTM tools remain backward compatible (35 total).
- Keep direct OAuth client ID/secret settings, sensitive secret and legacy JSON.
  Same client ID preserves tokens across server updates and bundle migration.
- Bound this launcher to stable `>=0.2.4,<0.3.0`, preserving the 0.2 interfaces;
  unchanged installations are tested against successive versions, out-of-range
  releases and prereleases with real uv. Updates apply on restart only.
- Add the byte-identical `flin-gtm-mcp.mcpb` alias and SHA-256 alongside versioned
  packages; PyPI publication and public-package checks still precede GitHub release.
- Simplify Apple Silicon onboarding, add privacy/security/support pages and document
  an explicit installed-environment fallback when PyPI is unreachable.

Import this bundle once for the compatibility boundary. Subsequent compatible server
updates need only a restart. The bundle remains unsigned. macOS arm64 and Linux
checks do not substitute for real Claude import/browser consent/customer-account tests.

# 0.2.3 — Enter OAuth client ID and secret directly

- Claude extension settings now show **OAuth client ID** and **OAuth client secret**,
  matching the other flin Google extensions. No JSON file is needed in the new form.
- The secret is marked as a sensitive setting. Login retains PKCE, loopback-only
  callback, fixed Google endpoints and the GTM read-only scope.
- Existing JSON/service-account configuration remains supported by the server.
  Both inline values must be supplied together and take precedence over a file.
- Reusing the same client ID preserves the token cache. Snapshot identity also works
  without a credentials file and remains isolated by client/account/token.
- Automatic PyPI server updates and the combined PyPI/GitHub release remain enabled.

Install the 0.2.3 MCPB once to get the new settings fields, enter credentials for a
Google OAuth **Desktop app**, then request authentication in Claude. This manifest
change requires updating the extension; later ordinary server updates still arrive
from PyPI on restart. The bundle remains unsigned. Live Google consent and Claude's
settings UI require a user account and are not covered by the automated tests.

# 0.2.2 — Automatic PyPI updates for Claude Desktop

- A small Claude launcher loads the newest stable flin-gtm-mcp version from PyPI
  on each server start. Ordinary server updates no longer need a new MCPB install.
- One release workflow now runs automatically for new versions on main: macOS/Linux
  tests and security checks → PyPI → verify public package and file hashes → GitHub
  release with a matching macOS MCPB, checksum, wheel and source archive.
- `gtm_auth_status` includes `server_version`; the desktop extension's own version
  identifies the launcher, not the currently running server.
- A regression test verifies two consecutive stable versions through the same installed
  launcher and ensures a newer prerelease is not selected.

**One-time migration:** install the 0.2.2 MCPB if using 0.2.1 or older. Afterwards,
restart Claude/the server to activate future PyPI updates. Credentials and the local
token location stay the same. Internet is needed for startup checks. Changes to the
extension settings or launcher itself can still require a new MCPB. The bundle is
unsigned; live Google consent and Claude's installation UI are not automated tests.

# 0.2.1 — Security review and macOS installer

Download **flin-gtm-mcp-0.2.1-macos.mcpb** below for Claude Desktop on Mac
(Apple Silicon and Intel; current Claude with MCPB v0.4 / uv support).
In Claude settings, open Extensions → Advanced settings → Install Extension,
then select your Google Desktop app OAuth JSON and request authentication.
The first launch requires internet for Python/dependencies. The bundle is unsigned.

- Updated oauthlib to 4.0.1 to remove a known dependency advisory; its affected
  device-grant server flow is not used by this application.
- Hardened OAuth token transport, explicitly enabled PKCE and checked refreshed scopes.
- Hardened local token cache permissions and rejected symlinks/hardlinks.
- Reproducible, allowlisted bundle with SHA-256; pinned CI actions and added
  dependency auditing and static security checks before releases.
- All 34 tools retain read-only GTM access. No GTM data is modified.

See [setup](https://github.com/flin-agency/flin-gtm-mcp/blob/v0.2.1/docs/claude-desktop.md)
and [security review](https://github.com/flin-agency/flin-gtm-mcp/blob/v0.2.1/docs/security-review.md)
for findings, verification and remaining limits. Live Google access and the Claude
installation UI need user credentials and were not tested in this review.

# 0.2.0 — Read-only audits and snapshots

- 34 tools, including public-ID lookup, workspace status, folder contents, templates,
  Google tag configs, server-side clients and transformations.
- Complete version snapshots with credential-bound, bounded memory caching,
  paginated detail reads, dependency candidates and structured version diffs.
- Process-wide throttling, selective bounded retries and optional multi-page reads.
- Compact list/status responses, three audit/documentation prompts and four resource
  registrations (two fixed resources and two URI templates).
- Strict readonly OAuth and method/path allowlist; the only POST reads folder contents.

Migration: version tools now return snapshot IDs and counts. Use
`gtm_read_snapshot` for entities and `full=true` for parameters/template source.
Lists retain continuation tokens and default to compact output. Individual entity
get tools still return full data. Workspace status describes base-version changes.

Install the generated macOS `.mcpb` in a Claude Desktop version supporting MCPB
v0.4 / uv extensions, then select your Google Desktop OAuth JSON. Dependencies need
internet on first launch. The extension is unsigned. Live OAuth/API reads and
installation through Claude's UI require a separate authorized-account check.

# 0.1.0

Initial release with 20 read-only authentication and GTM configuration tools.
