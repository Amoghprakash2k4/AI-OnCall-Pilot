"""Generate one Grafana dashboard per service into infra/grafana/dashboards/.

Dashboards are JSON. Writing three near-identical 500-line files by hand is error-prone,
so this script builds them from a short panel list. Run it after changing panels:

    uv run python -m scripts.generate_dashboards
"""

import json
from pathlib import Path

OUT = Path("infra/grafana/dashboards")
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}

# (service, outbound dependency or None, has database)
SERVICES = [
    ("gateway-service", "order-service", False),
    ("order-service", "payment-service", True),
    ("payment-service", None, False),
]

APP = 'job="services", service="{s}", uri!~"/actuator.*"'


def ts(title: str, targets: list[tuple[str, str]], unit: str, x: int, y: int, w: int = 12):
    """A time-series panel. targets = [(PromQL, legend), ...]"""
    return {
        "type": "timeseries",
        "title": title,
        "datasource": PROM,
        "gridPos": {"x": x, "y": y, "w": w, "h": 8},
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "targets": [
            {"refId": chr(65 + i), "expr": expr, "legendFormat": legend, "datasource": PROM}
            for i, (expr, legend) in enumerate(targets)
        ],
    }


def dashboard(service: str, dependency: str | None, has_db: bool) -> dict:
    sel = APP.format(s=service)
    panels = [
        ts(
            "Request rate",
            [
                (
                    f"sum by (uri, status) (rate(http_server_requests_seconds_count{{{sel}}}[1m]))",
                    "{{uri}} {{status}}",
                )
            ],
            "reqps",
            0,
            0,
        ),
        ts(
            "Error rate (5xx share)",
            [
                (
                    f'sum(rate(http_server_requests_seconds_count{{{sel}, status=~"5.."}}[1m]))'
                    f" / sum(rate(http_server_requests_seconds_count{{{sel}}}[1m]))",
                    "5xx",
                )
            ],
            "percentunit",
            12,
            0,
        ),
        ts(
            "Latency p50 / p95 / p99",
            [
                (
                    f"histogram_quantile({q}, sum by (le) (rate(http_server_requests_seconds_bucket{{{sel}}}[1m])))",
                    f"p{int(q * 100)}",
                )
                for q in (0.5, 0.95, 0.99)
            ],
            "s",
            0,
            8,
        ),
        ts(
            "JVM heap",
            [
                (f'sum(jvm_memory_used_bytes{{service="{service}", area="heap"}})', "used"),
                (f'sum(jvm_memory_max_bytes{{service="{service}", area="heap"}})', "max"),
            ],
            "bytes",
            12,
            8,
        ),
        ts(
            "Tomcat threads",
            [
                (f'tomcat_threads_busy_threads{{service="{service}"}}', "busy"),
                (f'tomcat_threads_config_max_threads{{service="{service}"}}', "max"),
            ],
            "short",
            0,
            16,
        ),
        ts(
            "Process CPU",
            [(f'process_cpu_usage{{service="{service}"}}', "cpu")],
            "percentunit",
            12,
            16,
        ),
    ]
    y = 24
    if dependency:
        panels += [
            ts(
                f"Calls to {dependency}: p99 latency by status",
                [
                    (
                        f'histogram_quantile(0.99, sum by (le, status) (rate(http_client_requests_seconds_bucket{{service="{service}"}}[1m])))',
                        "{{status}}",
                    )
                ],
                "s",
                0,
                y,
            ),
            ts(
                f"Circuit breaker '{dependency}'",
                [
                    (
                        f'resilience4j_circuitbreaker_state{{service="{service}", name="{dependency}"}} == 1',
                        "{{state}}",
                    )
                ],
                "short",
                12,
                y,
            ),
        ]
        y += 8
    if has_db:
        panels.append(
            ts(
                "DB connection pool (Hikari)",
                [
                    (f'hikaricp_connections_active{{service="{service}"}}', "active"),
                    (f'hikaricp_connections_pending{{service="{service}"}}', "pending (waiting)"),
                    (f'hikaricp_connections_max{{service="{service}"}}', "max"),
                ],
                "short",
                0,
                y,
                24,
            )
        )
        y += 8
    panels.append(
        {
            "type": "logs",
            "title": "Logs",
            "datasource": LOKI,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 12},
            "options": {"showTime": True, "sortOrder": "Descending", "enableLogDetails": True},
            "targets": [
                {"refId": "A", "datasource": LOKI, "expr": f'{{service_name="{service}"}}'}
            ],
        }
    )
    for i, p in enumerate(panels, start=1):
        p["id"] = i
    return {
        "uid": service,
        "title": service,
        "tags": ["oncall-copilot"],
        "timezone": "browser",
        "refresh": "10s",
        "time": {"from": "now-30m", "to": "now"},
        "schemaVersion": 39,
        "panels": panels,
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for service, dependency, has_db in SERVICES:
        path = OUT / f"{service}.json"
        path.write_text(json.dumps(dashboard(service, dependency, has_db), indent=2) + "\n")
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
