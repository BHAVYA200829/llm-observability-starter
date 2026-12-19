# LLM Observability Starter Kit

## PAKAD Track 4 solution

HTTP 200 is not success. Every answer is scored for groundedness, priced in
rupees, checked for PII, and tied to one trace across API, retrieval, prompt,
LLM and MCP tool.

What was built on the starter:

- One connected Tempo waterfall per request (`/ask`, `/rag`, `/agent`),
  W3C `traceparent` propagated into MCP tool calls, `gen_ai.*` attributes.
- PII redaction (email, phone, PAN) in the app before emit, and again in
  the collector before Tempo/Loki.
- Bounded-cardinality Prometheus metrics at `/metrics`: RED, TTFT, tokens,
  USD/INR cost, groundedness, retrieval score, quality breaches, MCP
  retries, PII redactions. Trace IDs ride as histogram exemplars, never labels.
- Quality judge: empty, generic or ungrounded HTTP 200 answers are recorded
  as silent failures with alerts, not successes.
- Quality-aware tail sampling: 100% of error, slow, quality-breach,
  silent-failure and high-cost traces kept, healthy sampled at 10%.
- Grafana dashboard (folder **PAKAD Track 4**) in the workshop style: top
  stat panels for latency, errors, tokens and cost, groundedness gauge,
  time series, v1 vs v2 table, Loki + Tempo drilldown. Six unified alerts
  with noise guards. See `docs/demo-script.md` and `docs/mcp-grafana.md`.

Verify live, all chaos profiles:

```bash
docker compose up --build -d
python3 demo/demo/verify.py
uv run python demo/demo/traffic.py --requests 100 --interval 0.2
```


A lightweight, self-hosted observability starter kit for LLM applications. Monitor traces, model usage, latency, errors, and AI workflows locally using OpenTelemetry and Grafana.

The project helps developers understand what happens inside their AI applications, troubleshoot issues, and explore LLM observability without depending on external monitoring platforms.

## The Problem

Teams building AI applications often lack visibility into their systems:

- **Limited visibility:** It is difficult to understand what happens inside LLM calls, chains, and tool executions.
- **Debugging challenges:** Slow responses, failed requests, and unexpected model behavior are difficult to investigate.
- **Usage and cost tracking:** Developers need visibility into token usage and estimated model costs.
- **Lack of centralized monitoring:** Teams need a shared place to inspect traces, metrics, and logs.
- **Vendor dependency:** Teams may prefer to keep their observability data within their own infrastructure.

## Architecture

The starter kit uses OpenTelemetry and the lightweight `grafana/otel-lgtm` stack.

```mermaid
flowchart LR
    A["FastAPI Support AI<br/>/ask · /rag · /agent · MCP"] --> B["OpenTelemetry + llm_obs SDK"]
    B --> C["OTLP<br/>4317 / 4318"]
    C --> D["Grafana OTel LGTM"]
    D --> E["Grafana<br/>Dashboards and Exploration"]
    F["Developers"] --> E
```

The `grafana/otel-lgtm` container provides a local observability stack with Grafana, Tempo, Loki, Prometheus, and an OpenTelemetry Collector.

## Quick Start

### Prerequisites

- Docker Desktop
- Python 3.11+
- Git

### 1. Clone the repository

```bash
git clone https://github.com/grafanamumbai/llm-observability-starter.git
cd llm-observability-starter
```

### 2. Configure environment variables (optional)

`LLM_MODE=mock` is enabled by default so no OpenAI API key is required. Optionally copy `.env.example`:

```bash
cp .env.example .env
```

### 3. Start the stack

```bash
docker compose up --build -d
```

*(If local Docker hits a TLS proxy during build, run `DOCKER_BUILDKIT=0 docker compose build`.)*

This starts the lightweight `grafana/otel-lgtm` stack and the offline `demo-app` (`http://localhost:8000`).

### 4. Generate traffic & explore Grafana

```bash
uv run python demo/demo/traffic.py --requests 100 --interval 0.2
```

Open Grafana at **http://localhost:3000** (`admin` / `admin`) or Swagger API docs at **http://localhost:8000/docs**. For a detailed walkthrough, see [docs/demo-guide.md](docs/demo-guide.md).

## Instrumentation

The SDK provides a callback handler for instrumenting LangChain applications.

Example:

```python
from llm_obs import configure, LlmObsCallbackHandler

tracer = configure(
    service_name="my-app",
    otlp_endpoint="http://localhost:4317",
)

handler = LlmObsCallbackHandler(
    tracer=tracer,
    route="/chat",
)

answer = chain.invoke(
    {"question": "What is LLM observability?"},
    config={"callbacks": [handler]},
)
```

The handler captures telemetry from supported LLM, chain, and tool execution events.

See [docs/instrumentation.md](docs/instrumentation.md) for setup instructions and examples.

## Grafana MCP Setup

This project supports integration with the Grafana MCP server (`mcp-grafana`) so AI assistants and MCP-compatible clients can interact with Grafana.

Teams are expected to configure `mcp-grafana` to connect to their local Grafana instance:

```text
http://localhost:3000
```

Make sure the Grafana stack is running before configuring the MCP server. Follow the official [Grafana MCP documentation](https://github.com/grafana/mcp-grafana) for installation, authentication, and client configuration.

## Configuration

Environment variables and local configuration are documented in `.env.example`.

The OpenTelemetry endpoints exposed by the local stack are:

| Component        | Endpoint                |
| ---------------- | ----------------------- |
| Grafana          | `http://localhost:3000` |
| OTLP gRPC        | `localhost:4317`        |
| OTLP HTTP        | `http://localhost:4318` |
| Demo application | `http://localhost:8000` |

## Project Structure

```text
llm-observability-starter/
│
├── sdk/
│   ├── llm_obs/
│   │   ├── handler.py
│   │   ├── pricing.py
│   │   ├── tracer.py
│   │   └── attributes.py
│   └── tests/
│
├── demo/
│   └── demo/
│       ├── server.py
│       ├── mcp_tools.py
│       └── traffic.py
│
├── dashboards/
│   └── provisioning/
│
├── docs/
│   ├── demo-guide.md
│   └── instrumentation.md
│
├── docker-compose.yml
├── .env.example
├── PROBLEM_STATEMENT.md
└── README.md
```

## Running Tests

Install the project dependencies:

```bash
uv sync
```

Run the test suite:

```bash
uv run pytest
```

## Problem Statement

For the project's goals, expected functionality, and contribution context, see [PROBLEM_STATEMENT.md](PROBLEM_STATEMENT.md).

## Ground Rules for Participants

- **Work locally or in your own private copy/fork.** Do **not** push finished dashboards, instrumentation solutions, or pull requests back to this starter repository.
- Review [PROBLEM_STATEMENT.md](PROBLEM_STATEMENT.md) for mandatory Track 4 deliverables and judging criteria.

## License

See the repository for license information.
