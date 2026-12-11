# Hosting the reference checker

The same checker that runs locally in Claude Code can be served over HTTP so citation-check verifies references on Claude.ai too. `servers/reference_lookup/remote.py` wraps the checker in MCP's Streamable HTTP transport (stateless: one JSON-RPC message per POST to `/mcp`).

- Standard library only; one process; nothing stored.
- `GET /health` for the platform's health check; `GET /` describes the service.
- A per-address rate limit (240 messages a minute, bursts of 80) protects Crossref, OpenAlex and arXiv; a client over it gets `429` with `Retry-After`.
- Hard ceilings for the whole service, whoever is calling: 120 tool calls a minute (bursts of 60), 6,000 tool calls per UTC day, and 3,000 messages a minute of any kind (handshakes do no outside work, and every Claude session that loads the plugin sends a few); past them the server answers `429` with a plain message and does no work. So the bill is the machine price plus a few cents of traffic, whatever happens. Override with `CHECKER_GLOBAL_PER_MINUTE`, `CHECKER_GLOBAL_BURST`, `CHECKER_TOOLS_PER_MINUTE`, `CHECKER_TOOLS_BURST`, `CHECKER_DAILY_TOOL_CALLS` (`fly secrets set` or `[env]` in fly.toml). `GET /health` shows today's count.
- Title searches go to Crossref (free, no daily budget), then arXiv; an OpenAlex search runs only when neither found the paper. OpenAlex charges searches against a free daily budget (DOI and id lookups are free): 100 a day for the server's address, or 1,000 with a free key (`fly secrets set OPENALEX_API_KEY=...`, optional). `CROSSREF_MAILTO` (optional) puts Crossref calls in its polite pool. The checker counts its searches and stops at `OPENALEX_DAILY_SEARCHES` (default 900 with a key, 90 without): past it a search is skipped and the verdict says so (`unchecked`, never a false `not_found`). `GET /health` shows the count.
- A rate-limited answer that asks for a long wait (OpenAlex under load says 'retry in 39s') is reported at once, never waited out, so a chat never hangs; answers are cached for 12 hours.
- The log carries the method and tool name, the status and the time; never the reference text.

## Run it anywhere

```
python3 servers/reference_lookup/remote.py --port 8080
docker build -f hosting/Dockerfile -t research-desk-checker . && docker run -p 8080:8080 research-desk-checker
```

## Fly.io (the hosted copy)

```
fly apps create research-desk-checker   # once
fly deploy -c hosting/fly.toml          # from the repo root
curl https://research-desk-checker.fly.dev/health
```

`hosting/fly.toml` keeps one shared-CPU machine running (no cold starts). Logs: `fly logs`.

## Point the plugin at it

`.mcp.json` lists the hosted server beside the local one:

```json
"reference-lookup-hosted": { "type": "http", "url": "https://research-desk-checker.fly.dev/mcp" }
```

The directory asks for a remote server to be submitted as an MCP connector as well, even when a plugin references it.
