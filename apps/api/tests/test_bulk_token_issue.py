"""POST /v1/auth/tokens/bulk — 부서원 일괄 발급 (no DB needed)."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.auth.principal as principal_mod
from app.routers.auth_tokens import router as tokens_router
from app.settings import get_settings

ADMIN = {"Authorization": "Bearer boot-admin"}
BOOT = '{"boot-admin": {"sub": "boot", "name": "boot-admin", "roles": ["admin"]}, "tok-a": {"sub": "a", "name": "plain-author", "roles": ["author"]}}'
URL = "/v1/auth/tokens/bulk"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    cfg, data = tmp_path / "config", tmp_path / "data"
    cfg.mkdir()
    data.mkdir()
    monkeypatch.setenv("AUTH_MODE", "apikey")
    monkeypatch.setenv("AUTH_TOKENS_JSON", BOOT)
    monkeypatch.setenv("DATA_DIR", str(data))
    get_settings.cache_clear()
    get_settings().config_dir = cfg
    monkeypatch.setattr(principal_mod, "_token_cache", None)
    app = FastAPI()
    app.include_router(tokens_router)
    yield TestClient(app), tmp_path
    get_settings.cache_clear()


def _by_name(resp):
    return {r["name"]: r for r in resp.json()["results"]}


def test_bulk_issues_distinct_working_tokens_hash_only(env):
    c, tmp = env
    r = c.post(URL, json={"entries": [{"name": "hong.gildong"}, {"name": "kim.cs", "note": "인프라파트"}]}, headers=ADMIN)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert (body["issued"], body["failed"], body["rotated"]) == (2, 0, 0)
    res = _by_name(r)
    assert res["hong.gildong"]["token"] != res["kim.cs"]["token"]
    assert res["hong.gildong"]["roles"] == ["author"] and res["hong.gildong"]["status"] == "issued"
    stored = (tmp / "data" / "auth_tokens.json").read_text()
    assert res["hong.gildong"]["token"] not in stored and "sha256:" in stored
    # the issued token authenticates (author → 403 on an admin-only listing, not 401)
    h = {"Authorization": "Bearer " + res["hong.gildong"]["token"]}
    assert c.get("/v1/auth/tokens", headers=h).status_code == 403
    listing = {t["name"]: t for t in c.get("/v1/auth/tokens", headers=ADMIN).json()["tokens"]}
    assert listing["kim.cs"]["note"] == "인프라파트" and listing["kim.cs"]["created_by"] == "boot-admin"


def test_bulk_partial_failures_do_not_block_others(env):
    c, _ = env
    r = c.post(URL, json={"entries": [
        {"name": "ok.one"}, {"name": "홍길동"}, {"name": "ok.one"}, {"name": "plain-author"}, {"name": "ok.two"},
    ]}, headers=ADMIN)
    assert r.status_code == 200
    rows = r.json()["results"]
    assert [x["status"] for x in rows] == ["issued", "error", "error", "error", "issued"]
    assert "token" not in rows[1] and "영문" in rows[1]["detail"]
    assert "중복" in rows[2]["detail"]            # same name twice in one request
    assert "config" in rows[3]["detail"]           # collides with host-managed token
    assert r.json()["issued"] == 2 and r.json()["failed"] == 3


def test_bulk_existing_needs_rotate(env):
    c, _ = env
    first = c.post(URL, json={"entries": [{"name": "re.peat"}]}, headers=ADMIN).json()["results"][0]["token"]
    again = c.post(URL, json={"entries": [{"name": "re.peat"}]}, headers=ADMIN)
    assert again.json()["results"][0]["status"] == "error"
    rot = c.post(URL, json={"entries": [{"name": "re.peat"}], "rotate": True}, headers=ADMIN)
    row = rot.json()["results"][0]
    assert row["status"] == "rotated" and rot.json()["rotated"] == 1 and row["token"] != first
    from app.auth.principal import lookup_token, _load_token_table
    assert lookup_token(_load_token_table(), first) is None


def test_bulk_privileged_rules(env):
    c, _ = env
    rows = c.post(URL, json={"entries": [{"name": "sen.ior", "role": "senior"}]}, headers=ADMIN).json()["results"]
    assert rows[0]["status"] == "error" and "allow_privileged" in rows[0]["detail"]
    ok = c.post(URL, json={"entries": [{"name": "sen.ior", "role": "senior"}, {"name": "sys@v1", "role": "admin"}],
                           "allow_privileged": True}, headers=ADMIN).json()["results"]
    assert ok[0]["status"] == "issued" and ok[0]["roles"] == ["senior"]
    assert ok[1]["status"] == "error" and "@" in ok[1]["detail"]
    bad_role = c.post(URL, json={"entries": [{"name": "x.y", "role": "root"}]}, headers=ADMIN).json()["results"][0]
    assert bad_role["status"] == "error"


def test_bulk_dry_run_writes_nothing(env):
    c, tmp = env
    r = c.post(URL, json={"entries": [{"name": "dry.run"}, {"name": "홍"}], "dry_run": True}, headers=ADMIN)
    body = r.json()
    assert body["dry_run"] is True and [x["status"] for x in body["results"]] == ["ok", "error"]
    assert all("token" not in x for x in body["results"])
    assert not (tmp / "data" / "auth_tokens.json").exists()


def test_bulk_guards(env, monkeypatch):
    c, tmp = env
    assert c.post(URL, json={"entries": [{"name": "a.b"}]}).status_code == 401
    assert c.post(URL, json={"entries": [{"name": "a.b"}]}, headers={"Authorization": "Bearer tok-a"}).status_code == 403
    assert c.post(URL, json={"entries": []}, headers=ADMIN).status_code == 422
    big = {"entries": [{"name": f"u{i}"} for i in range(201)]}
    assert c.post(URL, json=big, headers=ADMIN).status_code == 422
    monkeypatch.setenv("AUTH_MODE", "off")
    get_settings.cache_clear()
    get_settings().config_dir = tmp / "config"
    assert c.post(URL, json={"entries": [{"name": "a.b"}]}).status_code == 409
