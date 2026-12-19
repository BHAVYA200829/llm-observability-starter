"""PAKAD observability layer for the Track 4 customer-support demo.

Design rules that map straight to the judging sheet:
- One connected trace per request: API -> retrieval -> prompt -> LLM -> MCP.
- gen_ai.* semantic-convention attributes on the model span.
- PII is redacted before it can reach a span, a log, or a metric label.
- Prometheus labels are bounded enums only. No user_id, session_id, prompt,
  or trace_id labels. Trace IDs travel as histogram exemplars instead.
- Quality is a first-class signal: an HTTP 200 with an empty, generic, or
  ungrounded answer is recorded as a silent failure, not a success.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import defaultdict
from typing import Any

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
try:  # opentelemetry >= 1.46 renamed the private log modules
    from opentelemetry.exporter.otlp.proto.grpc.log_exporter import OTLPLogExporter
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
except ImportError:  # pragma: no cover - older SDKs
    from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

SERVICE = os.getenv("LLM_OBS_SERVICE_NAME", "customer-support-demo")
USD_TO_INR = float(os.getenv("USD_TO_INR", "88"))
# Nominal price table so mock mode still shows a cost signal. These are the
# gpt-4o-mini list prices per 1M tokens, labelled as estimates everywhere.
PRICE_IN_PER_1M = float(os.getenv("PRICE_IN_PER_1M", "0.15"))
PRICE_OUT_PER_1M = float(os.getenv("PRICE_OUT_PER_1M", "0.60"))
GROUNDEDNESS_SLO = float(os.getenv("GROUNDEDNESS_SLO", "0.35"))

tracer = trace.get_tracer("customer-support-demo")
_logger = None
_configured = False


def configure_telemetry(otlp_endpoint: str) -> None:
    """Set up trace + log export to the collector. Safe to call once."""
    global _logger, _configured
    if _configured:
        return
    _configured = True
    resource = Resource.create(
        {
            SERVICE_NAME: SERVICE,
            SERVICE_VERSION: "1.1.0",
            "deployment.environment": os.getenv("APP_ENV", "hackathon"),
        }
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True))
    )
    trace.set_tracer_provider(provider)

    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=otlp_endpoint, insecure=True))
    )
    _logger = logger_provider.get_logger("customer-support-demo")


def emit_log(message: str, severity: str = "INFO", **attributes: Any) -> None:
    """Emit one structured, PII-redacted log record correlated to the trace."""
    clean, _ = redact_pii(message)
    attrs = {k: v for k, v in attributes.items() if v is not None}
    for key, value in list(attrs.items()):
        if isinstance(value, str):
            attrs[key], _ = redact_pii(value)
    span = trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx and ctx.is_valid:
        attrs.setdefault("trace_id", format(ctx.trace_id, "032x"))
        attrs.setdefault("span_id", format(ctx.span_id, "016x"))
    if _logger is None:
        return
    try:
        from opentelemetry.logs import LogRecord, SeverityNumber
    except ImportError:  # pragma: no cover
        from opentelemetry._logs import LogRecord, SeverityNumber

    sev = {
        "INFO": SeverityNumber.INFO,
        "WARN": SeverityNumber.WARN,
        "ERROR": SeverityNumber.ERROR,
    }.get(severity, SeverityNumber.INFO)
    _logger.emit(
        LogRecord(
            timestamp=time.time_ns(),
            severity_number=sev,
            severity_text=severity,
            body=clean,
            attributes=attrs,
        )
    )


# ---------------------------------------------------------------------------
# PII redaction
# ---------------------------------------------------------------------------

_PATTERNS = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
    ("pan", re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b"), "[REDACTED_PAN]"),
    (
        "phone",
        re.compile(r"(?:\+?\d{1,3}[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)\d{3,5}[-.\s]?\d{4}\b"),
        "[REDACTED_PHONE]",
    ),
]


def redact_pii(text: str | None) -> tuple[str, dict[str, int]]:
    if not text:
        return "", {}
    counts: dict[str, int] = {}
    out = text
    for kind, pattern, replacement in _PATTERNS:
        out, n = pattern.subn(replacement, out)
        if n:
            counts[kind] = counts.get(kind, 0) + n
    return out, counts


def record_pii(counts: dict[str, int]) -> None:
    for kind, n in counts.items():
        METRICS.inc("llm_pii_redactions_total", {"kind": kind}, n)


# ---------------------------------------------------------------------------
# Quality judge: groundedness + silent-failure classification
# ---------------------------------------------------------------------------

_STOP = set(
    "the a an and or of to in for on is are was were be been it its this that "
    "with as at by from you your we our can will would should i me my".split()
)


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP and len(w) > 2}


def assess_quality(answer: str, documents: list[dict[str, Any]]) -> dict[str, Any]:
    """Score how much of the answer is supported by retrieved evidence."""
    retrieval_score = max((float(d.get("score", 0.0)) for d in documents), default=0.0)
    if not answer or not answer.strip():
        return {
            "groundedness": 0.0,
            "retrieval_score": retrieval_score,
            "breach": True,
            "reason": "empty_answer",
            "silent_failure": True,
        }
    answer_terms = _terms(answer)
    evidence_terms: set[str] = set()
    for doc in documents:
        evidence_terms |= _terms(f"{doc.get('title', '')} {doc.get('content', '')}")
    groundedness = (
        len(answer_terms & evidence_terms) / len(answer_terms) if answer_terms else 0.0
    )
    generic = "please contact support" in answer.lower() and len(answer_terms) <= 8
    if retrieval_score <= 0.05:
        reason = "poor_retrieval"
    elif generic:
        reason = "generic_answer"
    elif groundedness < GROUNDEDNESS_SLO:
        reason = "low_groundedness"
    else:
        reason = None
    return {
        "groundedness": round(groundedness, 4),
        "retrieval_score": round(retrieval_score, 4),
        "breach": reason is not None,
        "reason": reason,
        "silent_failure": reason in {"empty_answer", "generic_answer", "low_groundedness"},
    }


def estimate_cost(input_tokens: int, output_tokens: int) -> tuple[float, float]:
    usd = (input_tokens * PRICE_IN_PER_1M + output_tokens * PRICE_OUT_PER_1M) / 1_000_000
    return usd, usd * USD_TO_INR


# ---------------------------------------------------------------------------
# Bounded-cardinality Prometheus metrics with exemplars
# ---------------------------------------------------------------------------

_ALLOWED = {
    "route": {"/ask", "/rag", "/agent"},
    "prompt_version": {"v1", "v2"},
    "model": {"mock", "ollama", "openai"},
    "outcome": {"success", "error", "rate_limited", "silent_failure"},
    "kind": {"input", "output", "email", "phone", "pan"},
    "currency": {"USD", "INR"},
    "reason": {"empty_answer", "low_groundedness", "poor_retrieval", "generic_answer"},
    "tool": {"lookup_policy", "lookup_pricing", "create_ticket"},
}


def _clean_labels(labels: dict[str, str]) -> dict[str, str]:
    clean = {}
    for key, value in labels.items():
        allowed = _ALLOWED.get(key)
        clean[key] = value if allowed is None or value in allowed else "other"
    return clean


class Metrics:
    """Tiny thread-safe registry. Exact names, bounded labels, exemplars."""

    HISTOGRAMS = {
        "llm_request_duration_seconds": (
            "End-to-end request duration in seconds",
            [0.05, 0.1, 0.25, 0.5, 1, 2, 2.5, 5, 10],
        ),
        "llm_ttft_seconds": (
            "Time to first token in seconds",
            [0.05, 0.1, 0.25, 0.5, 1, 2, 5],
        ),
        "llm_groundedness": (
            "Groundedness score 0..1, share of answer supported by evidence",
            [0.1, 0.2, 0.35, 0.5, 0.7, 0.9, 1.0],
        ),
        "llm_retrieval_score": (
            "Best retrieval cosine score 0..1",
            [0.05, 0.1, 0.25, 0.5, 0.75, 1.0],
        ),
    }
    COUNTERS = {
        "llm_requests_total": "Requests by route, prompt version, model and outcome",
        "llm_tokens_total": "Tokens consumed by kind",
        "llm_cost_total": "Estimated inference cost by currency",
        "llm_quality_breaches_total": "Quality SLO breaches by reason",
        "llm_mcp_calls_total": "MCP tool calls by tool and outcome",
        "llm_mcp_retries_total": "Extra MCP tool calls beyond the first, by tool",
        "llm_pii_redactions_total": "PII values redacted before telemetry, by kind",
    }
    GAUGES = {"llm_inflight_requests": "Requests currently in flight by route"}

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple, float] = defaultdict(float)
        self._gauges: dict[tuple, float] = defaultdict(float)
        self._hist: dict[tuple, dict[str, Any]] = {}

    @staticmethod
    def _key(name: str, labels: dict[str, str]) -> tuple:
        return (name, tuple(sorted(_clean_labels(labels).items())))

    def inc(self, name: str, labels: dict[str, str], amount: float = 1.0) -> None:
        with self._lock:
            self._counters[self._key(name, labels)] += amount

    def gauge_add(self, name: str, labels: dict[str, str], delta: float) -> None:
        with self._lock:
            self._gauges[self._key(name, labels)] += delta

    def observe(self, name: str, labels: dict[str, str], value: float) -> None:
        key = self._key(name, labels)
        buckets = self.HISTOGRAMS[name][1]
        span = trace.get_current_span()
        ctx = span.get_span_context() if span else None
        trace_id = format(ctx.trace_id, "032x") if ctx and ctx.is_valid else None
        with self._lock:
            entry = self._hist.setdefault(
                key,
                {"counts": [0] * (len(buckets) + 1), "sum": 0.0, "count": 0, "exemplars": {}},
            )
            for i, bound in enumerate(buckets):
                if value <= bound:
                    entry["counts"][i] += 1
                    if trace_id:
                        entry["exemplars"][i] = (trace_id, value)
            entry["counts"][-1] += 1
            if trace_id:
                entry["exemplars"][len(buckets)] = (trace_id, value)
            entry["sum"] += value
            entry["count"] += 1

    @staticmethod
    def _fmt_labels(items: tuple) -> str:
        if not items:
            return ""
        inner = ",".join(f'{k}="{v}"' for k, v in items)
        return "{" + inner + "}"

    def render(self) -> str:
        lines: list[str] = []
        with self._lock:
            counters = dict(self._counters)
            gauges = dict(self._gauges)
            hist = {k: dict(v) for k, v in self._hist.items()}
        for name, help_text in self.COUNTERS.items():
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} counter")
            for (metric, labels), value in sorted(counters.items()):
                if metric == name:
                    lines.append(f"{name}{self._fmt_labels(labels)} {value}")
        for name, help_text in self.GAUGES.items():
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} gauge")
            for (metric, labels), value in sorted(gauges.items()):
                if metric == name:
                    lines.append(f"{name}{self._fmt_labels(labels)} {value}")
        for name, (help_text, buckets) in self.HISTOGRAMS.items():
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} histogram")
            for (metric, labels), entry in sorted(hist.items()):
                if metric != name:
                    continue
                for i, bound in enumerate(buckets):
                    bucket_labels = tuple(sorted(labels + (("le", str(bound)),)))
                    line = f"{name}_bucket{self._fmt_labels(bucket_labels)} {entry['counts'][i]}"
                    exemplar = entry["exemplars"].get(i)
                    if exemplar:
                        line += f' # {{trace_id="{exemplar[0]}"}} {exemplar[1]}'
                    lines.append(line)
                inf_labels = tuple(sorted(labels + (("le", "+Inf"),)))
                line = f"{name}_bucket{self._fmt_labels(inf_labels)} {entry['counts'][-1]}"
                exemplar = entry["exemplars"].get(len(buckets))
                if exemplar:
                    line += f' # {{trace_id="{exemplar[0]}"}} {exemplar[1]}'
                lines.append(line)
                lines.append(f"{name}_sum{self._fmt_labels(labels)} {entry['sum']}")
                lines.append(f"{name}_count{self._fmt_labels(labels)} {entry['count']}")
        return "\n".join(lines) + "\n# EOF\n"


METRICS = Metrics()


def record_request(
    *,
    route: str,
    prompt_version: str,
    model: str,
    outcome: str,
    duration_s: float,
    ttft_s: float | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    quality: dict[str, Any] | None = None,
) -> tuple[float, float]:
    """Record one finished request across every metric family. Returns cost."""
    base = {"route": route, "prompt_version": prompt_version, "model": model}
    METRICS.inc("llm_requests_total", {**base, "outcome": outcome})
    METRICS.observe(
        "llm_request_duration_seconds", {**base, "outcome": outcome}, duration_s
    )
    if ttft_s is not None:
        METRICS.observe("llm_ttft_seconds", base, ttft_s)
    if input_tokens:
        METRICS.inc("llm_tokens_total", {**base, "kind": "input"}, input_tokens)
    if output_tokens:
        METRICS.inc("llm_tokens_total", {**base, "kind": "output"}, output_tokens)
    cost_usd, cost_inr = estimate_cost(input_tokens, output_tokens)
    if cost_usd:
        METRICS.inc("llm_cost_total", {**base, "currency": "USD"}, cost_usd)
        METRICS.inc("llm_cost_total", {**base, "currency": "INR"}, cost_inr)
    if quality is not None:
        METRICS.observe("llm_groundedness", base, float(quality["groundedness"]))
        METRICS.observe(
            "llm_retrieval_score",
            {"route": route, "prompt_version": prompt_version},
            float(quality["retrieval_score"]),
        )
        if quality.get("breach") and quality.get("reason"):
            METRICS.inc(
                "llm_quality_breaches_total",
                {"route": route, "prompt_version": prompt_version, "reason": quality["reason"]},
            )
    return cost_usd, cost_inr
