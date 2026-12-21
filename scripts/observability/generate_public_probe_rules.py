#!/usr/bin/env python3
"""Generate observed-success and calendar-coverage metrics; no invented SLA target."""
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "infra/public-probes"


def generate():
    settings = json.loads((CHART / "settings.json").read_text())
    offset = settings["utcOffsetHours"] * 3600
    clock = f"(hour(vector(time() + {offset}))*60 + minute(vector(time() + {offset})))"

    def window(start):
        return f"(({clock} >= bool {start}) * ({clock} < bool {settings['businessEndMinute']}))"

    active = window(settings["businessStartMinute"])
    alert_window = window(settings["alertStartMinute"])
    job = 'job="barofit-public-probes"'
    recordings = [
        {"record": "barofit:public_probe_business_window", "expr": active},
        {"record": "barofit:public_probe_alert_window", "expr": alert_window},
        {
            "record": "barofit:public_probe_expected_samples24h",
            "expr": f"vector({(settings['businessEndMinute'] - settings['businessStartMinute']) * 60 / int(settings['scrapeInterval'][:-1]):g})",
        },
        {
            "record": "barofit:public_probe_success_active",
            "expr": f"probe_success{{{job}}} and on() (barofit:public_probe_business_window == 1)",
        },
        {
            "record": "barofit:public_probe_duration_success_active",
            "expr": f"(probe_duration_seconds{{{job}}} and on(target, instance) (probe_success{{{job}}} == 1)) and on() (barofit:public_probe_business_window == 1)",
        },
        {
            "record": "barofit:public_probe_samples24h",
            "expr": "sum by(target, application) (count_over_time(barofit:public_probe_success_active[24h]))",
        },
        {
            "record": "barofit:public_probe_success_percent24h",
            "expr": "100 * sum by(target, application) (sum_over_time(barofit:public_probe_success_active[24h])) / barofit:public_probe_samples24h",
        },
        {
            "record": "barofit:public_probe_coverage_percent24h",
            "expr": "clamp_max(100 * barofit:public_probe_samples24h / scalar(barofit:public_probe_expected_samples24h), 100)",
        },
        {
            "record": "barofit:public_probe_p95_seconds24h",
            "expr": "max by(target, application) (quantile_over_time(0.95, barofit:public_probe_duration_success_active[24h]))",
        },
    ]
    for target in settings["targets"]:
        recordings.append(
            {
                "record": "barofit:public_probe_expected",
                "expr": "vector(1)",
                "labels": {
                    "target": target["name"],
                    "application": target["application"],
                },
            }
        )
    url = "https://grafana.barofit.cloud/d/barofit-services"
    alerts = [
        {
            "alert": "BarofitPublicPathFailed",
            "expr": f"(probe_success{{{job}}} == 0) and on() (barofit:public_probe_alert_window == 1)",
            "for": "3m",
            "labels": {"severity": "critical", "team": "barofit"},
            "annotations": {
                "summary": "공개 HTTPS 경로 점검 실패",
                "description": "{{ $labels.target }}의 DNS·TLS·ALB·응답코드·응답본문을 확인하세요. up=1이어도 probe_success=0이면 사용자 경로가 실패한 것입니다.",
                "observed_value": "공개 경로 probe_success=0, 3분 이상",
                "dashboard_url": url,
            },
        },
        {
            "alert": "BarofitPublicProbeScrapeFailed",
            "expr": f"(up{{{job}}} == 0) and on() (barofit:public_probe_alert_window == 1)",
            "for": "3m",
            "labels": {"severity": "warning", "team": "barofit"},
            "annotations": {
                "summary": "공개 경로 탐침 수집 실패",
                "description": "{{ $labels.target }}의 exporter Pod·ServiceMonitor·NetworkPolicy를 확인하세요. 대상 API 장애와 수집기 장애를 구분해야 합니다.",
                "observed_value": "탐침 scrape up=0",
                "dashboard_url": url,
            },
        },
        {
            "alert": "BarofitPublicProbeMissing",
            "expr": f"((barofit:public_probe_expected unless on(target) probe_success{{{job}}}) unless on(target) (up{{{job}}} == 0)) and on() (barofit:public_probe_alert_window == 1)",
            "for": "5m",
            "labels": {"severity": "warning", "team": "barofit"},
            "annotations": {
                "summary": "공개 경로 관측 데이터 없음",
                "description": "{{ $labels.target }}의 ServiceMonitor 선택자와 Prometheus targets를 확인하세요. 데이터 부재를 성공으로 취급하지 않습니다.",
                "observed_value": "필수 대상의 probe_success 시계열 부재",
                "dashboard_url": url,
            },
        },
        {
            "alert": "BarofitPublicCertificateExpiring",
            "expr": f"((probe_ssl_earliest_cert_expiry{{{job}}} - time()) < 14*86400) and on() (barofit:public_probe_alert_window == 1)",
            "for": "30m",
            "labels": {"severity": "warning", "team": "barofit"},
            "annotations": {
                "summary": "공개 HTTPS 인증서 만료 임박",
                "description": "{{ $labels.target }}의 ACM 갱신·DNS 검증·ALB 인증서 연결을 확인하세요.",
                "observed_value": "인증서 만료까지 {{ $value | humanizeDuration }}",
                "dashboard_url": url,
            },
        },
    ]
    return {
        "recording.json": {
            "groups": [
                {
                    "name": "barofit.public_path.recording",
                    "interval": settings["scrapeInterval"],
                    "rules": recordings,
                }
            ]
        },
        "alerts.json": {
            "groups": [
                {
                    "name": "barofit.public_path.alerts",
                    "interval": settings["scrapeInterval"],
                    "rules": alerts,
                }
            ]
        },
    }


if __name__ == "__main__":
    for name, content in generate().items():
        (CHART / "rules" / name).write_text(
            json.dumps(content, indent=2, ensure_ascii=False) + "\n"
        )
