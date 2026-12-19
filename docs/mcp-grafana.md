# mcp-grafana: live fault investigation for Track 4

Official server: `grafana/mcp-grafana`. It lets an MCP client (Claude
Desktop, Cursor, VS Code, etc.) search dashboards, run PromQL / LogQL /
TraceQL, and read alert rules against your Grafana. Grafana 9.0 or later is
required; the local `grafana/otel-lgtm` stack is far newer than that.

Local target for this repo:

- Grafana: http://localhost:3000 (admin / admin in the otel-lgtm stack)
- Dashboard: `PAKAD Track 4: LLM Observability`, uid `pakad-track4`
- Datasources: `prometheus`, `tempo`, `loki` (provisioned by uid)

## 1. Create a service account token

Do not put the admin password in the MCP config. Create a token instead:

1. Start the stack: `docker compose up --build -d`, then send some traffic.
2. Open http://localhost:3000 and sign in as `admin` / `admin`.
3. Go to **Administration -> Users and access -> Service accounts**.
4. **Add service account**, name it `mcp-grafana`, role **Editor**
   (simplest for the hackathon; Viewer is enough for read-only triage if
   your client only queries, but Editor also lets it inspect dashboards
   and alert rules without permission surprises).
5. Open the service account, **Add service account token**, name it
   `mcp-local`, copy the token once. Grafana will not show it again.
6. Never commit the token. The example config in this repo only has a
   placeholder.

## 2. Configure the MCP client (stdio, uvx)

Requires `uv` so `uvx` is on PATH. This is the official recommended
install: `uvx mcp-grafana` downloads and runs the server, no global
install. Copy `mcp-grafana.example.json` from the repo root into your
client's MCP config and replace the token placeholder:

```json
{
  "mcpServers": {
    "grafana": {
      "command": "uvx",
      "args": ["mcp-grafana"],
      "env": {
        "GRAFANA_URL": "http://localhost:3000",
        "GRAFANA_SERVICE_ACCOUNT_TOKEN": "<paste service account token, never commit the real one>"
      }
    }
  }
}
```

Notes:

- `GRAFANA_API_KEY` is deprecated. Use `GRAFANA_SERVICE_ACCOUNT_TOKEN`.
- Docker alternative (stdio mode must be explicit, the image defaults to
  SSE): `docker run --rm -i -e GRAFANA_URL=http://host.docker.internal:3000 -e GRAFANA_SERVICE_ACCOUNT_TOKEN=<token> grafana/mcp-grafana -t stdio`.
  Inside a container, `localhost` is the container itself, so use
  `host.docker.internal` (or your host IP) to reach the compose Grafana.
- Restart the MCP client after editing its config, then ask it to list
  Grafana tools or search dashboards for `pakad-track4` as a smoke test.

## 3. Triage prompts for the mystery faults

Paste one prompt at a time. Each one forces the same loop judges want:
alert -> metrics -> traces -> logs -> root cause. Keep the time range at
last 30-60 minutes and make sure traffic is flowing first, otherwise rate
panels are empty and the agent will chase ghosts.

### Generic opener

> Using Grafana MCP, open dashboard uid `pakad-track4`. Check firing
> alerts first, then the top stat panels (latency p95, error rate,
> tokens/min, cost/hour INR, groundedness). Tell me which SLO is breached,
> since when, and which panel proves it. Do not guess; cite the query
> result for every claim.

### slow_rag

> Latency is up. Query Prometheus for p95 of
> `llm_request_duration_seconds` and `llm_ttft_seconds`, and average
> `llm_retrieval_score`, last 30m. Then find the slowest Tempo traces for
> service `customer-support-demo` and tell me which span owns the time:
> retrieval, LLM call, or MCP tool. Cross-check Loki logs for those
> trace IDs.

Expected story: retrieval span grows, TTFT follows, groundedness may dip.
Root cause is the RAG path, not the model.

### rate_limit

> Error rate is up. Break down `llm_requests_total` by `outcome` and
> `prompt_version`, last 30m. How much is `rate_limited` vs `error`?
> Find Tempo traces with provider errors and the matching Loki lines.
> Is this our traffic spike or the provider saying no?

Expected story: `outcome="rate_limited"` dominates, HTTP errors are real
(429), silent failures stay flat.

### mcp_retry_loop

> Check `llm_mcp_calls_total` by tool/outcome and
> `llm_mcp_retries_total` by tool, last 30m. Which tool is retrying, what
> is retries per call, and do Tempo spans with `mcp.tool.name` for that
> tool show repeated child spans in one trace? Estimate the extra latency
> and cost the loop caused.

Expected story: one tool, retries/call above 0.5, same trace contains the
repeated tool spans. Alert `MCP retry loop` should be firing.

### silent_bad

> HTTP looks healthy but answers may be wrong. Query
> `llm_requests_total{outcome="silent_failure"}` rate and ratio, average
> `llm_groundedness`, and `llm_quality_breaches_total` by `reason`, last
> 30m. Then pull Tempo traces where `llm.quality.breach` is true and show
> groundedness, cost INR and token attributes for the worst three.

Expected story: success ratio stays green while silent_failure ratio and
quality breaches climb. This is the alert uptime monitoring cannot see.

### v2_regression

> Compare prompt_version v1 vs v2 for the last 30m: requests, p95
> latency, average groundedness, cost per answer INR, breach rate and
> silent failure rate. Use the dashboard v1 vs v2 table values. If v2 is
> worse, say by how much, whether traffic is high enough to trust it
> (at least 20 requests each), and whether we should roll back.

Expected story: v2 groundedness drops more than 0.10 under v1 or cost per
answer jumps, with enough traffic on both. Alert
`v2 prompt regression vs v1` should be firing.

## 4. Useful raw queries

PromQL:

```promql
sum by (outcome) (rate(llm_requests_total[5m]))
histogram_quantile(0.95, sum by (le) (rate(llm_request_duration_seconds_bucket[5m])))
sum by (prompt_version) (rate(llm_cost_total{currency="INR"}[5m])) * 3600
sum by (reason) (rate(llm_quality_breaches_total[5m]))
sum by (tool) (rate(llm_mcp_retries_total[5m]))
sum by (kind) (rate(llm_pii_redactions_total[5m]))
```

LogQL:

```logql
{service_name="customer-support-demo"} |~ "(?i)error|breach|silent|rate_limited|retry"
```

TraceQL:

```traceql
{resource.service.name="customer-support-demo" && span.llm.quality.breach=true}
{resource.service.name="customer-support-demo" && span.mcp.tool.name!=""}
```

## 5. Safety rules for the demo

- Token stays on your machine, never in git, never in chat, never on a
  slide. Rotate it after the event.
- The otel-lgtm Grafana here is a local demo stack. Do not expose
  localhost:3000 through a public tunnel with default admin credentials.
- If the agent edits a dashboard in the UI, export the JSON back into
  `dashboards/json/` afterwards. Provisioned dashboards come from files;
  container recreation can wipe UI-only edits.
