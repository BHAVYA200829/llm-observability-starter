# Grafana Cloud final setup

The end state is Grafana Cloud: dashboard, alerts, traces, logs and metrics
live in your cloud stack at `https://yourname.grafana.net`. The app and
collector still run on your laptop and forward telemetry to the cloud.

## 1. Create the account and stack (PDF steps 1 and 2)

1. Open https://grafana.com/auth/sign-up/create-user and sign up with
   Google or email. Free plan, no card.
2. Create a stack, pick a name. It becomes `https://yourname.grafana.net`.
3. Pick the region closest to you and click Launch.

## 2. Get the OTLP endpoint and a token

In your stack: **Connections -> Add new connection -> OpenTelemetry (OTLP)**.
Grafana shows your OTLP gateway endpoint, instance ID, and lets you create
an API token. Copy:

- Endpoint, like `https://otlp-gateway-prod-ap-south-1.grafana.net/otlp`
- Instance ID, a number
- API token, shown once

Also create a service account token for the dashboard import:
**Administration -> Users and access -> Service accounts -> Add**, role
Admin, then **Add service account token**.

Tokens go in `.env` on your laptop only. Never paste them in chat.

## 3. Fill .env

```bash
cp .env.example .env
```

Add:

```bash
GRAFANA_CLOUD_URL=https://yourname.grafana.net
GRAFANA_CLOUD_OTLP_ENDPOINT=https://otlp-gateway-prod-ap-south-1.grafana.net/otlp
# base64 of "instanceID:apiToken"
GRAFANA_CLOUD_AUTH=Basic <base64>
GRAFANA_CLOUD_TOKEN=glsa_...
```

Make the base64 value:

```bash
printf 'INSTANCE_ID:API_TOKEN' | base64 -w0
```

## 4. Run in cloud mode and send traffic

```bash
docker compose -f docker-compose.cloud.yml up --build -d
python3 demo/demo/verify.py
uv run python demo/demo/traffic.py --requests 100 --interval 0.2
```

Wait about a minute, then in Grafana Cloud open **Explore** and check
Prometheus for `llm_requests_total`, Loki for
`{service_name="customer-support-demo"}`, and Tempo for service
`customer-support-demo`.

## 5. Import the dashboard

```bash
export GRAFANA_CLOUD_URL=https://yourname.grafana.net
export GRAFANA_CLOUD_TOKEN=glsa_...
python3 scripts/import_to_grafana_cloud.py
```

It prints the dashboard URL. The dashboard is the PDF-style one: stat
panels for latency, errors, tokens and cost, groundedness gauge, time
series, v1 vs v2 table, Loki and Tempo drilldown.

## 6. Alerts in cloud

Local mode provisions alerts from file. In Grafana Cloud, recreate the six
rules from `dashboards/provisioning/alerting/alerts.yaml` in
**Alerting -> Alert rules -> New alert rule**, same PromQL, same thresholds
and noise guards, or ask Muse to walk through them one by one from a
screenshot.

## Local vs cloud

| | Local | Grafana Cloud |
|---|---|---|
| Compose file | `docker-compose.yml` | `docker-compose.cloud.yml` |
| Grafana | localhost:3000 | yourname.grafana.net |
| Dashboard | auto-provisioned | import script |
| Alerts | auto-provisioned | recreate in UI |
| Data | otel-lgtm container | Grafana Cloud free tier |


## Alerts and same-look page

After the dashboard import, create the six alert rules with the same
service-account token session:

```powershell
python scripts/import_alerts_to_grafana_cloud.py
```

The app also serves a mockup-look live page at
`http://localhost:8000/dashboard`, fed by `/metrics`. The Grafana
dashboard stays the judging proof; the page is for demo display.

Note: collector image is pinned to `0.116.1`. The `latest` contrib
image crashed on startup (exit 139) on the demo laptop on 2026-12-19.
