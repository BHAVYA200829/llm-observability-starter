#!/usr/bin/env python3
"""Live verification for judges. Standard library only.

Run after `docker compose up --build -d`:
    python3 demo/demo/verify.py
Exercises every chaos profile, checks quality verdicts, bounded metrics,
exemplars, and that no raw PII appears in /metrics. Resets chaos at the end.
"""

import json
import os
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
PAYLOAD = {
    "question": "Can I get a refund for my recent purchase?",
    "user_id": "verify-user",
    "session_id": "verify-session",
    "email": "alex.sharma@example.com",
    "phone": "+91-9876543210",
    "pan": "ABCDE1234F",
    "prompt_version": "v1",
}


def call(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        headers={"content-type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.startswith("{") else raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw


def check(name, condition, detail=""):
    print(("PASS" if condition else "FAIL") + f"  {name}" + (f"  {detail}" if detail else ""))
    if not condition:
        raise SystemExit(1)


def chaos(profile):
    call("/admin/chaos", {"profile": profile})


def main():
    status, health = call("/health")
    check("health", status == 200 and health["status"] == "healthy")

    chaos(None)
    status, body = call("/rag", PAYLOAD)
    check("grounded answer", status == 200 and not body["quality"]["breach"],
          body["quality"])
    check("trace id returned", bool(body.get("trace_id")), body.get("trace_id", "")[:16])
    check("cost in INR", body["cost"]["inr"] > 0, body["cost"])

    chaos("silent_bad")
    status, body = call("/ask", PAYLOAD)
    check("silent HTTP 200 caught", status == 200
          and body["quality"]["reason"] == "empty_answer")

    chaos("poor_retrieval")
    status, body = call("/rag", PAYLOAD)
    check("poor retrieval caught", body["quality"]["reason"] == "poor_retrieval")

    chaos("v2_regression")
    status, body = call("/ask", PAYLOAD)
    check("v2 regression caught", body["prompt_version"] == "v2"
          and body["quality"]["breach"])

    chaos("rate_limit")
    status, _ = call("/ask", PAYLOAD)
    check("rate limit visible", status == 429)

    chaos("mcp_retry_loop")
    status, body = call("/agent", {**PAYLOAD, "question": "What is the Pro pricing?"})
    check("mcp retry loop counted", status == 200 and body["mcp_calls"] == 3)

    chaos("slow_rag")
    status, body = call("/rag", PAYLOAD)
    check("slow rag still answers", status == 200 and bool(body["answer"]))

    chaos(None)
    status, metrics = call("/metrics")
    check("metrics endpoint", status == 200)
    for name in ("llm_requests_total", "llm_ttft_seconds_bucket", "llm_tokens_total",
                 "llm_cost_total", "llm_groundedness_bucket",
                 "llm_quality_breaches_total", "llm_mcp_retries_total",
                 "llm_pii_redactions_total"):
        check(f"metric {name}", name in metrics)
    check("exemplar trace_id present", '# {trace_id="' in metrics)
    check("no raw PII in metrics",
          "alex.sharma" not in metrics and "ABCDE1234F" not in metrics
          and "9876543210" not in metrics)
    check("no unbounded labels",
          "user_id=" not in metrics and "session_id=" not in metrics)
    print("\nAll Track 4 verification checks passed.")


if __name__ == "__main__":
    main()
