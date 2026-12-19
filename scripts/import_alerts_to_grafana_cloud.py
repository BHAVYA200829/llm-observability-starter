#!/usr/bin/env python3
"""Create the six PAKAD Track 4 alert rules in Grafana Cloud via API."""
import json, os, urllib.request, urllib.error
BASE=os.environ["GRAFANA_CLOUD_URL"].rstrip("/")
TOKEN=os.environ["GRAFANA_CLOUD_TOKEN"]
RULES=[
 {
  "uid": "pakad-silent-http200",
  "title": "Silent HTTP 200 failures",
  "expr": "(sum(rate(llm_requests_total{outcome=\"silent_failure\"}[10m])) / clamp_min(sum(rate(llm_requests_total[10m])), 0.001)) and (sum(increase(llm_requests_total[10m])) > 20)",
  "threshold": 0.05,
  "for_": "2m",
  "summary": "Silent failure ratio above 5% with real traffic. HTTP is green, answers are wrong.",
  "runbook": "Open dashboard Request rate by outcome, then Tempo traces with llm.quality.breach=true, then Loki logs for the same trace_id.",
  "severity": "critical"
 },
 {
  "uid": "pakad-error-429",
  "title": "High error / rate-limit rate",
  "expr": "(sum(rate(llm_requests_total{outcome=~\"error|rate_limited\"}[5m])) / clamp_min(sum(rate(llm_requests_total[5m])), 0.001)) and (sum(increase(llm_requests_total[5m])) > 20)",
  "threshold": 0.05,
  "for_": "2m",
  "summary": "Error + 429 ratio above 5% with real traffic.",
  "runbook": "Check outcome split on the dashboard, then Tempo spans for provider status, then Loki around the spike.",
  "severity": "warning"
 },
 {
  "uid": "pakad-p95-latency",
  "title": "p95 latency SLO breach",
  "expr": "histogram_quantile(0.95, sum by (le) (rate(llm_request_duration_seconds_bucket[5m]))) and (sum(increase(llm_requests_total[5m])) > 20)",
  "threshold": 2.5,
  "for_": "5m",
  "summary": "p95 latency above 2.5s with real traffic.",
  "runbook": "Click a latency exemplar into Tempo. Longest span wins: retrieval, LLM call, or MCP tool.",
  "severity": "warning"
 },
 {
  "uid": "pakad-mcp-retry-loop",
  "title": "MCP retry loop",
  "expr": "(sum(rate(llm_mcp_retries_total[5m])) / clamp_min(sum(rate(llm_mcp_calls_total[5m])), 0.001)) and (sum(increase(llm_mcp_calls_total[5m])) > 20)",
  "threshold": 0.5,
  "for_": "2m",
  "summary": "More than 0.5 retries per MCP call with real MCP traffic.",
  "runbook": "Dashboard MCP retries by tool names the tool. Tempo spans with mcp.tool.name show the loop.",
  "severity": "warning"
 },
 {
  "uid": "pakad-v2-regression",
  "title": "v2 prompt regression vs v1",
  "expr": "((sum(rate(llm_groundedness_sum{prompt_version=\"v1\"}[15m])) / clamp_min(sum(rate(llm_groundedness_count{prompt_version=\"v1\"}[15m])), 0.001)) - (sum(rate(llm_groundedness_sum{prompt_version=\"v2\"}[15m])) / clamp_min(sum(rate(llm_groundedness_count{prompt_version=\"v2\"}[15m])), 0.001))) and (sum(increase(llm_requests_total{prompt_version=\"v2\"}[15m])) > 20) and (sum(increase(llm_requests_total{prompt_version=\"v1\"}[15m])) > 20)",
  "threshold": 0.1,
  "for_": "5m",
  "summary": "v2 groundedness is more than 0.10 below v1, both with real traffic.",
  "runbook": "Read the v1 vs v2 table, then Tempo traces filtered prompt_version=v2 and llm.quality.breach=true. Roll back prompt if cost also rose.",
  "severity": "critical"
 },
 {
  "uid": "pakad-poor-retrieval",
  "title": "Poor retrieval score",
  "expr": "-(sum(rate(llm_retrieval_score_sum[10m])) / clamp_min(sum(rate(llm_retrieval_score_count[10m])), 0.001)) and (sum(increase(llm_retrieval_score_count[10m])) > 20)",
  "threshold": -0.05,
  "for_": "5m",
  "summary": "Average retrieval score below 0.05 with real traffic. Negated so one threshold expression works.",
  "runbook": "Check quality breaches by reason for poor_retrieval, then retrieval spans in Tempo and evidence in logs.",
  "severity": "warning"
 }
]
def req(method,path,payload=None):
    r=urllib.request.Request(BASE+path,method=method,data=json.dumps(payload).encode() if payload else None,
      headers={"Authorization":"Bearer "+TOKEN,"Content-Type":"application/json","X-Disable-Provenance":"true"})
    try:
        with urllib.request.urlopen(r) as resp: return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
_,folders=req("GET","/api/folders?limit=100")
folder=next((f["uid"] for f in folders if f["title"]=="PAKAD Track 4"),None)
if not folder:
    _,f=req("POST","/api/folders",{"title":"PAKAD Track 4"}); folder=f["uid"]
print("folder:",folder)
for rule in RULES:
    payload={"uid":rule["uid"],"title":rule["title"],"ruleGroup":"pakad-track4","folderUID":folder,
      "condition":"C","noDataState":"OK","execErrState":"OK","for":rule["for_"],
      "annotations":{"summary":rule["summary"],"runbook":rule["runbook"]},
      "labels":{"team":"pakad","track":"track4","severity":rule["severity"]},
      "data":[
        {"refId":"A","relativeTimeRange":{"from":900,"to":0},"datasourceUid":"grafanacloud-prom",
         "model":{"datasource":{"type":"prometheus","uid":"grafanacloud-prom"},"editorMode":"code","expr":rule["expr"],"instant":True,"range":False,"refId":"A"}},
        {"refId":"C","relativeTimeRange":{"from":0,"to":0},"datasourceUid":"__expr__",
         "model":{"datasource":{"type":"__expr__","uid":"__expr__"},"type":"threshold","expression":"A",
          "conditions":[{"evaluator":{"type":"gt","params":[rule["threshold"]]},"operator":{"type":"and"},"query":{"params":["C"]},"reducer":{"type":"last"}}],"refId":"C"}}]}
    status,body=req("POST","/api/v1/provisioning/alert-rules",payload)
    if status==409:
        status,body=req("PUT","/api/v1/provisioning/alert-rules/"+rule["uid"],payload)
    print(rule["uid"],status,body if status>=400 else "ok")
print("alerts:",BASE+"/alerting/list")
