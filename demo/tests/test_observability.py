from fastapi.testclient import TestClient

from demo.observability import METRICS, assess_quality, redact_pii
from demo.server import app


def test_redact_pii_email_phone_pan():
    clean, counts = redact_pii(
        "mail alex.sharma@example.com, call +91-9876543210, PAN ABCDE1234F"
    )
    assert "alex.sharma@example.com" not in clean
    assert "9876543210" not in clean
    assert "ABCDE1234F" not in clean
    assert counts == {"email": 1, "pan": 1, "phone": 1}


def test_quality_empty_answer_is_silent_failure():
    quality = assess_quality("", [{"title": "Refund", "content": "30 days", "score": 0.8}])
    assert quality["breach"] is True
    assert quality["reason"] == "empty_answer"
    assert quality["silent_failure"] is True


def test_quality_grounded_answer_passes():
    quality = assess_quality(
        "Refund requests can be submitted within 30 days of purchase.",
        [
            {
                "title": "Refund Policy",
                "content": "Customers can request a refund within 30 days of purchase.",
                "score": 0.8,
            }
        ],
    )
    assert quality["groundedness"] > 0.35
    assert quality["breach"] is False


def test_quality_poor_retrieval_flagged():
    quality = assess_quality(
        "I could not find relevant information.",
        [{"title": "Unrelated", "content": "The weather forecast is sunny.", "score": 0.0}],
    )
    assert quality["reason"] == "poor_retrieval"


def test_metrics_bounded_labels_and_exemplar():
    METRICS.observe(
        "llm_request_duration_seconds",
        {"route": "/ask", "prompt_version": "v1", "model": "mock", "outcome": "success"},
        0.42,
    )
    rendered = METRICS.render()
    assert "llm_request_duration_seconds_bucket" in rendered
    assert "user_id" not in rendered
    assert "session_id" not in rendered


def test_ask_returns_quality_cost_and_trace():
    with TestClient(app) as client:
        client.post("/admin/chaos", json={"profile": None})
        response = client.post(
            "/ask",
            json={
                "question": "Can I get a refund for my recent purchase?",
                "email": "alex.sharma@example.com",
                "phone": "+91-9876543210",
                "pan": "ABCDE1234F",
                "prompt_version": "v1",
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["trace_id"]
        assert "groundedness" in body["quality"]
        assert body["cost"]["inr"] > 0
        assert body["usage"]["input_tokens"] > 0

        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert "llm_requests_total" in metrics.text
        assert "llm_cost_total" in metrics.text
        assert "alex.sharma" not in metrics.text
        assert "ABCDE1234F" not in metrics.text


def test_silent_bad_recorded_as_quality_breach():
    with TestClient(app) as client:
        client.post("/admin/chaos", json={"profile": "silent_bad"})
        response = client.post(
            "/rag", json={"question": "Can I get a refund?", "prompt_version": "v1"}
        )
        assert response.status_code == 200
        assert response.json()["quality"]["reason"] == "empty_answer"
        metrics = client.get("/metrics").text
        assert 'reason="empty_answer"' in metrics
        client.post("/admin/chaos", json={"profile": None})
