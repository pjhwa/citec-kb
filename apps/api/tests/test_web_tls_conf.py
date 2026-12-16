"""nginx.conf(기본)와 nginx-tls.conf(HTTPS 옵션)가 서로 어긋나지 않는지 정적으로 검사한다.

TLS 설정은 기본 설정의 location을 복제하므로, 한쪽만 고치면 HTTPS 쪽에서 경로가 사라질 수 있다.
"""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[3] / "apps" / "web"
LOC = re.compile(r"location\s+(?:[=~^*]+\s+)?(\S+)\s*\{")


def _locations(name: str) -> set[str]:
    return set(LOC.findall((WEB / name).read_text(encoding="utf-8")))


def test_tls_conf_keeps_every_default_location():
    assert _locations("nginx.conf") <= _locations("nginx-tls.conf")


def test_tls_conf_only_adds_mcp():
    assert _locations("nginx-tls.conf") - _locations("nginx.conf") == {"/mcp"}


def test_tls_conf_serves_tls_and_streams_mcp():
    s = (WEB / "nginx-tls.conf").read_text(encoding="utf-8")
    assert "listen 443 ssl" in s
    assert "ssl_protocols TLSv1.2 TLSv1.3" in s
    assert "proxy_buffering off" in s  # MCP SSE
    assert "X-Forwarded-Proto" in s
