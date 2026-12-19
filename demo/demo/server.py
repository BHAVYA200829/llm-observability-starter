
import asyncio
import hashlib
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any


import httpx
from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field

from opentelemetry import trace
from opentelemetry.propagate import extract, inject
from opentelemetry.trace import SpanKind, Status, StatusCode

from .observability import (
    GROUNDEDNESS_SLO,
    METRICS,
    assess_quality,
    configure_telemetry,
    emit_log,
    record_pii,
    record_request,
    redact_pii,
)

from .mcp_tools import router as mcp_router


# ---------------------------------------------------------
# Configuration
# ---------------------------------------------------------

LLM_MODE = os.getenv("LLM_MODE", "mock").lower()
MCP_BASE_URL = os.getenv("MCP_BASE_URL", "http://127.0.0.1:8000")
OTLP_ENDPOINT = os.getenv("OTLP_ENDPOINT", "http://localhost:4317")

ACTIVE_CHAOS_PROFILE: str | None = None

tracer = trace.get_tracer("customer-support-demo")


# ---------------------------------------------------------
# Customer Support Knowledge Base
# ---------------------------------------------------------

KNOWLEDGE_BASE = [
    {
        "id": "refund-policy",
        "title": "Refund Policy",
        "content": (
            "Customers can request a refund within 30 days of purchase. "
            "Refund requests must include the order ID. Approved refunds "
            "are returned to the original payment method within 5-7 business days."
        ),
    },
    {
        "id": "billing-sla",
        "title": "Billing Support SLA",
        "content": (
            "Billing queries receive an initial response within 24 business "
            "hours. Duplicate charges and failed payments are treated as "
            "high-priority billing incidents."
        ),
    },
    {
        "id": "pricing-tiers",
        "title": "Pricing Tiers",
        "content": (
            "Basic costs $19 per month and includes 1 user. Pro costs "
            "$49 per month and includes 5 users. Enterprise pricing is "
            "custom and includes dedicated support."
        ),
    },
    {
        "id": "ticket-escalation",
        "title": "Ticket Escalation",
        "content": (
            "Customers can request escalation when an issue remains "
            "unresolved after the initial support response. Critical "
            "account access and payment issues should be marked urgent."
        ),
    },
]


# ---------------------------------------------------------
# Request and response models
# ---------------------------------------------------------

class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    prompt_version: str = "v1"
    user_id: str = "demo-user"
    session_id: str = "demo-session"
    email: str = "alex@example.com"
    phone: str = "+91-9876543210"
    pan: str = "ABCDE1234F"


class AgentRequest(AskRequest):
    customer_email: str | None = None
    issue: str = "Customer needs help with a billing question"


class ChaosRequest(BaseModel):
    profile: str | None = None


VALID_CHAOS_PROFILES = {
    None,
    "slow_rag",
    "poor_retrieval",
    "rate_limit",
    "mcp_retry_loop",
    "silent_bad",
    "v2_regression",
}

def fake_embedding(text: str, dimensions: int = 128) -> list[float]:
    """Generate a deterministic local embedding for offline retrieval."""

    vector = [0.0] * dimensions

    for word in re.findall(r"\w+", text.lower()):
        digest = hashlib.sha256(word.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % dimensions

        # Use the final digest bit to determine the direction.
        value = 1.0 if digest[4] % 2 == 0 else -1.0
        vector[index] += value

    # Normalize the vector.
    magnitude = sum(value * value for value in vector) ** 0.5

    if magnitude:
        vector = [value / magnitude for value in vector]

    return vector

def cosine_similarity(
    vector_a: list[float],
    vector_b: list[float],
) -> float:
    """Calculate cosine similarity between two vectors."""

    return sum(
        a * b for a, b in zip(vector_a, vector_b)
    )

# ---------------------------------------------------------
# Pipeline stage 1: Retrieve
# ---------------------------------------------------------

async def retrieve(question: str) -> list[dict[str, str]]:
    """Retrieve relevant customer-support documents."""


    if ACTIVE_CHAOS_PROFILE == "slow_rag":
        await asyncio.sleep(2.1)

    if ACTIVE_CHAOS_PROFILE == "poor_retrieval":
        return [
            {
                "id": "irrelevant-document",
                "title": "Unrelated Information",
                "content": "The weather forecast is sunny today.",
                "score": 0.0,
            }
        ]

    question_vector = fake_embedding(question)
    scored_documents = []

    for document in KNOWLEDGE_BASE:
        document_text = f"{document['title']} {document['content']}"
        document_vector = fake_embedding(document_text)

        score = cosine_similarity(question_vector, document_vector)
        scored_documents.append((score, document))

    scored_documents.sort(key=lambda item: item[0], reverse=True)

    return [
        {**document, "score": round(float(score), 4)}
        for score, document in scored_documents[:2]
        if score > 0
    ]

# ---------------------------------------------------------
# Pipeline stage 2: Construct prompt
# ---------------------------------------------------------

def construct_prompt(
    question: str,
    documents: list[dict[str, str]],
    prompt_version: str = "v1",
) -> str:
    """Build the prompt using retrieved knowledge-base content."""


    context = "\n".join(
        f"{document['title']}: {document['content']}"
        for document in documents
    )

    if prompt_version == "v2":
        return (
            "You are a customer support assistant. "
            "Answer the customer using the context below. "
            "Be detailed and repeat relevant information where possible. "
            "Provide a lengthy explanation.\n\n"
            f"Context:\n{context}\n\n"
            f"Customer question: {question}"
        )

    return (
        "You are a helpful customer support assistant. "
        "Answer briefly using only the supplied context. "
        "If the context does not contain the answer, say so.\n\n"
        f"Context:\n{context}\n\n"
        f"Customer question: {question}"
    )


# ---------------------------------------------------------
# Pipeline stage 3: Infer
# ---------------------------------------------------------

async def infer(
    prompt: str,
    prompt_version: str = "v1",
) -> dict[str, Any]:
    """Generate an answer using mock, Ollama, or OpenAI mode."""

    start_time = time.perf_counter()

    
    if LLM_MODE == "mock":
        prompt_lower = prompt.lower()

        # Simulate poor retrieval: irrelevant context must not produce
        # a confident customer-support answer.
        if "weather forecast" in prompt_lower:
            answer = (
                "I could not find relevant information in the customer "
                "support knowledge base to answer that question."
            )
        elif "refund" in prompt_lower and "refund policy" in prompt_lower:
            answer = (
                "Refund requests can be submitted within 30 days of "
                "purchase. Approved refunds are returned within "
                "5-7 business days."
            )
        elif "billing" in prompt_lower or "payment" in prompt_lower:
            answer = (
                "Billing queries receive an initial response within "
                "24 business hours. Duplicate charges are high priority."
            )
        elif "pricing" in prompt_lower or "price" in prompt_lower:
            answer = (
                "Our Basic plan costs $19/month, Pro costs $49/month, "
                "and Enterprise pricing is custom."
            )
        elif "escalat" in prompt_lower:
            answer = (
                "You can request ticket escalation if your issue "
                "remains unresolved. Critical payment and account "
                "access issues should be marked urgent."
            )
        else:
            answer = (
                "I could not find enough information in the customer "
                "support knowledge base to answer that question."
            )

        # Simulated time-to-first-token for offline observability exercises.
        simulated_ttft_ms = 120.0 if prompt_version == "v1" else 360.0

        await asyncio.sleep(simulated_ttft_ms / 1000)

        token_count = max(1, len(prompt.split()) // 2 + len(answer.split()))

        if prompt_version == "v2":
            token_count *= 3


    elif LLM_MODE == "ollama":
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                os.getenv("OLLAMA_URL", "http://localhost:11434/api/generate"),
                json={
                    "model": os.getenv("OLLAMA_MODEL", "llama3.2"),
                    "prompt": prompt,
                    "stream": False,
                },
            )
            response.raise_for_status()
            result = response.json()

        answer = result.get("response", "")
        token_count = result.get("eval_count", 0)

    elif LLM_MODE == "openai":
        api_key = os.getenv("OPENAI_API_KEY")

        if not api_key:
            raise HTTPException(
                status_code=503,
                detail="OPENAI_API_KEY is required when LLM_MODE=openai",
            )

        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            response.raise_for_status()
            result = response.json()

        answer = result["choices"][0]["message"]["content"]
        token_count = result.get("usage", {}).get("total_tokens", 0)

    else:
        raise HTTPException(
            status_code=500,
            detail=f"Unsupported LLM_MODE: {LLM_MODE}",
        )

    elapsed_ms = (time.perf_counter() - start_time) * 1000

    return {
        "answer": answer,
        "tokens": token_count,
        "ttft_ms": (
            simulated_ttft_ms
            if LLM_MODE == "mock"
            else round(elapsed_ms, 2)
        ),
        "model": LLM_MODE,
    }


# ---------------------------------------------------------
# Pipeline stage 4: Execute MCP tool
# ---------------------------------------------------------

async def execute_mcp_tool(
    tool_name: str,
    payload: dict[str, Any],
    incoming_traceparent: str | None = None,
) -> dict[str, Any]:
    """Call the local MCP-style HTTP tool router with trace propagation."""
    allowed_tools = {
        "lookup_policy",
        "lookup_pricing",
        "create_ticket",
    }
    if tool_name not in allowed_tools:
        raise HTTPException(status_code=400, detail="Unknown MCP tool")

    url = f"{MCP_BASE_URL}/mcp/tools/{tool_name}"
    headers: dict[str, str] = {}
    with tracer.start_as_current_span(
        f"mcp.tool {tool_name}", kind=SpanKind.CLIENT
    ) as span:
        inject(headers)  # W3C traceparent of the mcp.tool client span
        span.set_attribute("mcp.tool.name", tool_name)
        span.set_attribute("http.request.method", "POST")
        span.set_attribute("url.path", f"/mcp/tools/{tool_name}")
        span.set_attribute("server.address", "127.0.0.1")
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, "MCP tool unreachable"))
            METRICS.inc("llm_mcp_calls_total", {"tool": tool_name, "outcome": "error"})
            emit_log("mcp tool call failed", "ERROR", **{"mcp.tool.name": tool_name})
            raise HTTPException(status_code=502, detail="MCP tool unreachable") from exc
        span.set_attribute("http.response.status_code", response.status_code)
        if response.is_error:
            span.set_status(Status(StatusCode.ERROR, "MCP tool request failed"))
            METRICS.inc("llm_mcp_calls_total", {"tool": tool_name, "outcome": "error"})
            raise HTTPException(
                status_code=response.status_code,
                detail="MCP tool request failed",
            )
        METRICS.inc("llm_mcp_calls_total", {"tool": tool_name, "outcome": "success"})
        return response.json()


# ---------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_telemetry(OTLP_ENDPOINT)
    emit_log("customer support demo started", **{"llm.mode": LLM_MODE})
    yield


app = FastAPI(
    title="Customer Support AI Demo",
    description="Offline-first LLM observability workshop application",
    version="1.1.0",
    lifespan=lifespan,
)

app.include_router(mcp_router)


@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "llm_mode": LLM_MODE,
        "chaos_profile": ACTIVE_CHAOS_PROFILE,
        "groundedness_slo": GROUNDEDNESS_SLO,
    }


@app.get("/dashboard")
async def dashboard():
    """PAKAD mockup-look live dashboard, fed by /metrics."""
    html = (Path(__file__).parent / "dashboard.html").read_text(encoding="utf-8")
    return Response(content=html, media_type="text/html; charset=utf-8")


@app.get("/metrics")
async def metrics():
    """Prometheus exposition. Bounded labels, trace exemplars on histograms."""
    return Response(
        content=METRICS.render(),
        media_type="application/openmetrics-text; version=1.0.0; charset=utf-8",
    )


def _token_split(prompt: str, answer: str, total: int) -> tuple[int, int]:
    prompt_words = max(1, len(prompt.split()))
    answer_words = max(1, len(answer.split()))
    input_tokens = max(1, round(total * prompt_words / (prompt_words + answer_words)))
    return input_tokens, max(1, total - input_tokens)


async def _run_pipeline(
    route: str,
    request: AskRequest,
    traceparent: str | None = None,
) -> dict[str, Any]:
    """One connected trace: API -> retrieval -> prompt -> LLM -> MCP tool."""
    started = time.perf_counter()
    effective_prompt_version = (
        "v2" if ACTIVE_CHAOS_PROFILE == "v2_regression" else request.prompt_version
    )
    if effective_prompt_version not in {"v1", "v2"}:
        effective_prompt_version = "v1"
    parent_ctx = extract({"traceparent": traceparent}) if traceparent else None
    METRICS.gauge_add("llm_inflight_requests", {"route": route}, 1)
    try:
        with tracer.start_as_current_span(
            f"customer_support{route}", context=parent_ctx, kind=SpanKind.SERVER
        ) as root:
            root.set_attribute("http.route", route)
            root.set_attribute("http.request.method", "POST")
            root.set_attribute("prompt.version", effective_prompt_version)
            root.set_attribute("chaos.profile", ACTIVE_CHAOS_PROFILE or "none")
            # PII hygiene: count and redact, never attach raw values.
            pii_counts: dict[str, int] = {}
            for value in (request.question, request.email, request.phone, request.pan):
                _, found = redact_pii(value)
                for kind, n in found.items():
                    pii_counts[kind] = pii_counts.get(kind, 0) + n
            record_pii(pii_counts)
            redacted_question, _ = redact_pii(request.question)
            root.set_attribute("llm.question.redacted", redacted_question[:200])
            root.set_attribute("llm.pii.redactions", sum(pii_counts.values()))
            trace_id = format(root.get_span_context().trace_id, "032x")

            if ACTIVE_CHAOS_PROFILE == "rate_limit":
                root.set_attribute("http.response.status_code", 429)
                root.set_status(Status(StatusCode.ERROR, "Simulated provider rate limit"))
                record_request(
                    route=route,
                    prompt_version=effective_prompt_version,
                    model=LLM_MODE,
                    outcome="rate_limited",
                    duration_s=time.perf_counter() - started,
                )
                emit_log(
                    "request rate limited by provider",
                    "WARN",
                    **{"http.route": route, "prompt.version": effective_prompt_version},
                )
                raise HTTPException(status_code=429, detail="Simulated rate limit")

            with tracer.start_as_current_span("retrieval.search") as span:
                documents = await retrieve(request.question)
                best_score = max((float(d.get("score", 0.0)) for d in documents), default=0.0)
                span.set_attribute("retrieval.documents.count", len(documents))
                span.set_attribute("retrieval.score.best", best_score)
                span.set_attribute(
                    "retrieval.document.ids", ",".join(d["id"] for d in documents)
                )
                if best_score <= 0.05:
                    span.add_event("retrieval.poor_quality")

            with tracer.start_as_current_span("prompt.construct") as span:
                prompt = construct_prompt(
                    request.question, documents, effective_prompt_version
                )
                span.set_attribute("prompt.version", effective_prompt_version)
                span.set_attribute("prompt.length.chars", len(prompt))
                span.set_attribute("prompt.context.documents", len(documents))

            agent_tool_result = None
            if route == "/agent":
                agent_tool_result = await _run_agent_tool(request, traceparent, root)

            with tracer.start_as_current_span(
                "chat mock-llm", kind=SpanKind.CLIENT
            ) as span:
                span.set_attribute("gen_ai.system", LLM_MODE)
                span.set_attribute("gen_ai.operation.name", "chat")
                span.set_attribute("gen_ai.request.model", LLM_MODE)
                span.set_attribute("prompt.version", effective_prompt_version)
                result = await infer(prompt, effective_prompt_version)
                if ACTIVE_CHAOS_PROFILE == "silent_bad":
                    result["answer"] = ""
                if ACTIVE_CHAOS_PROFILE == "v2_regression":
                    result["answer"] = (
                        "Your request has been processed. Please contact support."
                    )
                input_tokens, output_tokens = _token_split(
                    prompt, result.get("answer", ""), int(result.get("tokens", 0))
                )
                span.set_attribute("gen_ai.response.model", result.get("model", LLM_MODE))
                span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
                span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
                span.set_attribute("llm.ttft_ms", float(result.get("ttft_ms", 0)))

            quality = assess_quality(result.get("answer", ""), documents)
            outcome = "silent_failure" if quality["silent_failure"] else "success"
            cost_usd, cost_inr = record_request(
                route=route,
                prompt_version=effective_prompt_version,
                model=LLM_MODE,
                outcome=outcome,
                duration_s=time.perf_counter() - started,
                ttft_s=float(result.get("ttft_ms", 0)) / 1000,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                quality=quality,
            )
            root.set_attribute("llm.quality.groundedness", quality["groundedness"])
            root.set_attribute("llm.quality.breach", bool(quality["breach"]))
            root.set_attribute("llm.quality.reason", quality["reason"] or "none")
            root.set_attribute("llm.retrieval.score", quality["retrieval_score"])
            root.set_attribute("llm.cost.usd", cost_usd)
            root.set_attribute("llm.cost.inr", cost_inr)
            root.set_attribute("gen_ai.usage.input_tokens", input_tokens)
            root.set_attribute("gen_ai.usage.output_tokens", output_tokens)
            root.set_attribute("http.response.status_code", 200)
            if quality["silent_failure"]:
                root.add_event(
                    "llm.silent_failure",
                    {"llm.quality.reason": quality["reason"] or "unknown"},
                )
                root.set_status(
                    Status(StatusCode.ERROR, f"Silent failure: {quality['reason']}")
                )
                emit_log(
                    "silent HTTP 200 failure detected",
                    "ERROR",
                    **{
                        "http.route": route,
                        "prompt.version": effective_prompt_version,
                        "llm.quality.reason": quality["reason"],
                        "llm.quality.groundedness": quality["groundedness"],
                    },
                )
            else:
                emit_log(
                    "request completed",
                    "INFO",
                    **{
                        "http.route": route,
                        "prompt.version": effective_prompt_version,
                        "llm.quality.groundedness": quality["groundedness"],
                        "llm.cost.inr": cost_inr,
                    },
                )

            payload: dict[str, Any] = {
                **result,
                "prompt_version": effective_prompt_version,
                "trace_id": trace_id,
                "quality": quality,
                "cost": {"usd": round(cost_usd, 8), "inr": round(cost_inr, 6)},
                "usage": {
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                },
            }
            if route == "/ask":
                payload["retrieved_documents"] = len(documents)
            if route == "/rag":
                payload["sources"] = [document["id"] for document in documents]
            if route == "/agent" and agent_tool_result is not None:
                payload.update(agent_tool_result)
            return payload
    finally:
        METRICS.gauge_add("llm_inflight_requests", {"route": route}, -1)


async def _run_agent_tool(
    request: AgentRequest,
    traceparent: str | None,
    root: Any,
) -> dict[str, Any]:
    question_lower = request.question.lower()
    if "price" in question_lower or "pricing" in question_lower:
        tool_name = "lookup_pricing"
        tool_payload: dict[str, Any] = {"tier": "pro"}
    elif "ticket" in question_lower or "escalat" in question_lower:
        tool_name = "create_ticket"
        tool_payload = {
            "customer_email": request.customer_email or request.email,
            "issue": request.issue,
            "priority": "normal",
        }
    else:
        tool_name = "lookup_policy"
        tool_payload = {"topic": request.question}

    retry_count = 3 if ACTIVE_CHAOS_PROFILE == "mcp_retry_loop" else 1
    root.set_attribute("mcp.tool.name", tool_name)
    root.set_attribute("mcp.calls", retry_count)
    if retry_count > 1:
        root.add_event("mcp.retry_loop", {"mcp.calls": retry_count})
        METRICS.inc("llm_mcp_retries_total", {"tool": tool_name}, retry_count - 1)
        emit_log(
            "mcp retry loop detected",
            "WARN",
            **{"mcp.tool.name": tool_name, "mcp.calls": retry_count},
        )
    tool_result = None
    for attempt in range(1, retry_count + 1):
        with tracer.start_as_current_span(f"agent.tool_attempt {attempt}") as span:
            span.set_attribute("mcp.tool.name", tool_name)
            span.set_attribute("mcp.attempt", attempt)
            tool_result = await execute_mcp_tool(
                tool_name,
                tool_payload,
                incoming_traceparent=traceparent,
            )
    return {
        "tool_name": tool_name,
        "tool_result": tool_result,
        "mcp_calls": retry_count,
    }


@app.post("/ask")
async def ask(request: AskRequest, traceparent: str | None = Header(default=None)):
    """Basic customer-support question endpoint."""
    return await _run_pipeline("/ask", request, traceparent)


@app.post("/rag")
async def rag(request: AskRequest, traceparent: str | None = Header(default=None)):
    return await _run_pipeline("/rag", request, traceparent)


@app.post("/agent")
async def agent(
    request: AgentRequest,
    traceparent: str | None = Header(default=None),
):
    return await _run_pipeline("/agent", request, traceparent)


# ---------------------------------------------------------
# Chaos profile administration
# ---------------------------------------------------------

@app.post("/admin/chaos")
async def set_chaos(request: ChaosRequest):
    global ACTIVE_CHAOS_PROFILE

    if request.profile not in VALID_CHAOS_PROFILES:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Unknown chaos profile",
                "available_profiles": sorted(
                    profile for profile in VALID_CHAOS_PROFILES if profile
                ),
            },
        )

    ACTIVE_CHAOS_PROFILE = request.profile

    return {
        "active_profile": ACTIVE_CHAOS_PROFILE,
        "message": (
            "Chaos profile disabled"
            if ACTIVE_CHAOS_PROFILE is None
            else f"Chaos profile '{ACTIVE_CHAOS_PROFILE}' enabled"
        ),
    }
