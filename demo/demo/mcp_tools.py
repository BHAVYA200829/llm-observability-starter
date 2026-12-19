
"""Local MCP-style tools for the Customer Support demo.

These endpoints simulate a separate tool service. The agent will call
them over HTTP so attendees can implement traceparent propagation.
"""
import uuid
from typing import Any

from fastapi import APIRouter, Header
from opentelemetry import trace
from opentelemetry.propagate import extract
from opentelemetry.trace import SpanKind
from pydantic import BaseModel, Field

from .observability import emit_log, redact_pii

tracer = trace.get_tracer("customer-support-demo.mcp")

router = APIRouter(prefix="/mcp/tools", tags=["MCP Tools"])


# -------------------------------------------------------------------
# Customer Support Knowledge Base
# -------------------------------------------------------------------

POLICIES = {
    "refund": {
        "title": "Refund Policy",
        "content": (
            "Customers can request a refund within 30 days of purchase. "
            "Refund requests must include the order ID. Approved refunds "
            "are returned to the original payment method within 5-7 business days."
        ),
    },
    "billing": {
        "title": "Billing Support SLA",
        "content": (
            "Billing queries receive an initial response within 24 business "
            "hours. Duplicate charges and failed payments are treated as "
            "high-priority billing incidents."
        ),
    },
    "escalation": {
        "title": "Ticket Escalation",
        "content": (
            "Customers can request escalation when an issue remains "
            "unresolved after the initial support response. Critical "
            "account access and payment issues should be marked urgent."
        ),
    },
}

PRICING = {
    "basic": {
        "name": "Basic",
        "monthly_price": 19,
        "currency": "USD",
        "features": ["1 user"],
    },
    "pro": {
        "name": "Pro",
        "monthly_price": 49,
        "currency": "USD",
        "features": ["5 users"],
    },
    "enterprise": {
        "name": "Enterprise",
        "monthly_price": None,
        "currency": "USD",
        "features": ["Custom pricing", "Dedicated support"],
    },
}

class PolicyRequest(BaseModel):
    topic: str = Field(min_length=1)


class PricingRequest(BaseModel):
    tier: str = Field(min_length=1)


class TicketRequest(BaseModel):
    customer_email: str
    issue: str = Field(min_length=1)
    priority: str = "normal"


@router.post("/lookup_policy")
async def lookup_policy(
    request: PolicyRequest, traceparent: str | None = Header(default=None)
) -> dict[str, Any]:
    """Look up a Customer Support policy."""
    ctx = extract({"traceparent": traceparent}) if traceparent else None
    with tracer.start_as_current_span(
        "mcp.tool lookup_policy", context=ctx, kind=SpanKind.SERVER
    ) as span:
        span.set_attribute("mcp.tool.name", "lookup_policy")
        topic = request.topic.lower().strip()
        for key, policy in POLICIES.items():
            if key in topic or topic in key:
                span.set_attribute("mcp.tool.found", True)
                return {"found": True, **policy}
        span.set_attribute("mcp.tool.found", False)
        return {"found": False, "message": "No matching policy was found."}


@router.post("/lookup_pricing")
async def lookup_pricing(
    request: PricingRequest, traceparent: str | None = Header(default=None)
) -> dict[str, Any]:
    """Look up a subscription plan."""
    ctx = extract({"traceparent": traceparent}) if traceparent else None
    with tracer.start_as_current_span(
        "mcp.tool lookup_pricing", context=ctx, kind=SpanKind.SERVER
    ) as span:
        span.set_attribute("mcp.tool.name", "lookup_pricing")
        tier = request.tier.lower().strip()
        span.set_attribute("mcp.pricing.tier", tier if tier in PRICING else "other")
        pricing = PRICING.get(tier)
        if not pricing:
            span.set_attribute("mcp.tool.found", False)
            return {
                "found": False,
                "message": "Pricing tier not found.",
                "available_tiers": list(PRICING.keys()),
            }
        span.set_attribute("mcp.tool.found", True)
        return {"found": True, **pricing}


@router.post("/create_ticket")
async def create_ticket(
    request: TicketRequest, traceparent: str | None = Header(default=None)
) -> dict[str, Any]:
    """Create a simulated support ticket. PII never reaches telemetry."""
    ctx = extract({"traceparent": traceparent}) if traceparent else None
    with tracer.start_as_current_span(
        "mcp.tool create_ticket", context=ctx, kind=SpanKind.SERVER
    ) as span:
        span.set_attribute("mcp.tool.name", "create_ticket")
        span.set_attribute("ticket.priority", request.priority)
        ticket_id = f"TKT-{uuid.uuid4().hex[:8].upper()}"
        span.set_attribute("ticket.id", ticket_id)
        emit_log(
            "support ticket created",
            "INFO",
            **{"mcp.tool.name": "create_ticket", "ticket.id": ticket_id},
        )
        redacted_email, _ = redact_pii(request.customer_email)
        redacted_issue, _ = redact_pii(request.issue)
        return {
            "created": True,
            "ticket_id": ticket_id,
            "customer_email": redacted_email,
            "issue": redacted_issue,
            "priority": request.priority,
            "status": "open",
            "message": "Your support ticket has been created.",
        }
