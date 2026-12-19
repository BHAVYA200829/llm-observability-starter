# PAKAD Track 4 live demo script

## Run order

```bash
cp .env.example .env
docker compose up --build -d
python3 demo/demo/verify.py
uv run python demo/demo/traffic.py --requests 100 --interval 0.2
```

Grafana: http://localhost:3000 (admin / admin), folder **PAKAD Track 4**,
dashboard **PAKAD · LLM Observability**. API docs: http://localhost:8000/docs.
Metrics: http://localhost:8000/metrics.

## The story in one line

HTTP 200 is not success. Every answer is scored for groundedness, priced in
rupees, checked for PII, and tied to one trace. Silent failures alert like
hard failures.

## Mystery fault playbook

For each fault: set it with `POST /admin/chaos {"profile": "..."}`, send
traffic, then drill down. Reset with `{"profile": null}`.

| Fault | First panel that moves | Drilldown | Root cause sentence |
|---|---|---|---|
| `slow_rag` | Latency p95 crosses 2.5s | Tempo: longest span is `retrieval.search` | Retrieval, not the model, ate the budget |
| `poor_retrieval` | Retrieval score drops to 0, quality breaches `poor_retrieval` | Tempo span `retrieval.search`, document id `irrelevant-document` | The retriever returned off-topic evidence, so the answer was withheld |
| `rate_limit` | Error rate, outcome `rate_limited` | Loki: `request rate limited by provider` | Provider returned 429, requests never reached the model |
| `mcp_retry_loop` | MCP retries panel, retries per call > 0.5 | Tempo: three `agent.tool_attempt` spans, one trace | The agent retried the same MCP tool three times |
| `silent_bad` | Silent failure stat, HTTP still 200 | Loki: `silent HTTP 200 failure detected`, Tempo root span status ERROR | Empty answer passed HTTP checks, quality judge caught it |
| `v2_regression` | v1 vs v2 table: cost up ~3x, groundedness down | Filter prompt_version=v2, exemplar to Tempo | Prompt v2 tripled tokens and produced generic answers |

## Queries judges can run

PromQL:

```promql
sum(rate(llm_requests_total{outcome="silent_failure"}[5m]))
  / clamp_min(sum(rate(llm_requests_total[5m])), 1)
histogram_quantile(0.95, sum by (le) (rate(llm_request_duration_seconds_bucket[5m])))
sum by (prompt_version) (rate(llm_cost_total{currency="INR"}[5m]))
```

LogQL:

```logql
{service_name="customer-support-demo"} |= "silent"
{service_name="customer-support-demo"} | json | trace_id != ""
```

TraceQL:

```traceql
{ resource.service.name = "customer-support-demo" && span.llm.quality.breach = true }
{ resource.service.name = "customer-support-demo" && span.mcp.tool.name = "create_ticket" }
```

PII proof: send a request with email, phone and PAN, then search Loki and
Tempo for the raw values. Zero hits. `llm_pii_redactions_total` shows the
redactions counted by kind.

## Tail sampling proof

Collector keeps 100% of error, slow (>2s), quality-breach, silent-failure
and high-cost traces, and samples healthy traces at 10%. Compare received
vs exported spans in Grafana Explore (Prometheus):

```promql
sum(rate(otelcol_receiver_accepted_spans_total[5m]))
sum(rate(otelcol_exporter_sent_spans_total[5m]))
```

Under healthy traffic the exported rate is roughly a tenth of received;
inject any chaos profile and its traces are all kept.

## Cardinality proof

Metric labels are bounded enums only: route, prompt_version, model, outcome,
kind, currency, reason, tool. No user_id, session_id, prompt or trace_id
labels. Trace IDs travel as histogram exemplars, click one in the latency
panel to land in Tempo.
