#!/usr/bin/env python3
"""Import the PAKAD dashboard into a Grafana Cloud stack.

Standard library only. Token stays in your environment, never in chat:

    export GRAFANA_CLOUD_URL=https://yourname.grafana.net
    export GRAFANA_CLOUD_TOKEN=glsa_...        # service account token, Admin
    python3 scripts/import_to_grafana_cloud.py

The script discovers the stack's Prometheus, Loki and Tempo datasource UIDs
and rewrites the dashboard to use them, creates the PAKAD Track 4 folder,
and imports the dashboard with overwrite.
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "dashboards" / "json" / "llm-observability.json"


def api(method, path, body=None):
    url = os.environ["GRAFANA_CLOUD_URL"].rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {os.environ['GRAFANA_CLOUD_TOKEN']}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode() or "{}")


def rewrite_datasources(node, uid_by_type):
    """Point every panel/target at the cloud stack's datasource UIDs."""
    if isinstance(node, dict):
        ds = node.get("datasource")
        if isinstance(ds, dict) and ds.get("type") in uid_by_type:
            ds["uid"] = uid_by_type[ds["type"]]
        for value in node.values():
            rewrite_datasources(value, uid_by_type)
    elif isinstance(node, list):
        for item in node:
            rewrite_datasources(item, uid_by_type)
    return node


def main():
    for var in ("GRAFANA_CLOUD_URL", "GRAFANA_CLOUD_TOKEN"):
        if not os.environ.get(var):
            sys.exit(f"Set {var} first. See docs/grafana-cloud.md")

    datasources = api("GET", "/api/datasources")
    # Prefer the stack's main datasources, never the usage-insights ones.
    preferred = {
        "prometheus": "grafanacloud-prom",
        "loki": "grafanacloud-logs",
        "tempo": "grafanacloud-traces",
    }
    uid_by_type = {}
    for ds in datasources:
        if ds["type"] not in preferred or "usage" in ds["uid"]:
            continue
        if ds["uid"] == preferred[ds["type"]] or ds["type"] not in uid_by_type:
            uid_by_type[ds["type"]] = ds["uid"]
    print("datasources:", uid_by_type)
    missing = {"prometheus", "loki", "tempo"} - set(uid_by_type)
    if missing:
        sys.exit(f"Stack is missing datasources: {sorted(missing)}")

    try:
        folder = api("POST", "/api/folders", {"title": "PAKAD Track 4"})
        folder_uid = folder["uid"]
    except Exception:
        folders = api("GET", "/api/folders")
        folder_uid = next(f["uid"] for f in folders if f["title"] == "PAKAD Track 4")
    print("folder:", folder_uid)

    dashboard = rewrite_datasources(json.loads(DASHBOARD.read_text()), uid_by_type)
    dashboard.pop("id", None)
    result = api(
        "POST",
        "/api/dashboards/db",
        {"dashboard": dashboard, "folderUid": folder_uid, "overwrite": True},
    )
    print("imported:", os.environ["GRAFANA_CLOUD_URL"].rstrip("/") + result["url"])


if __name__ == "__main__":
    main()
