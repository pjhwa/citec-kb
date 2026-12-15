"""scripts/verify/ontology_audit.py — 가짜 driver로 CLI 전체 흐름 검증(DB 없음)."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "verify" / "ontology_audit.py"


def _load_cli():
    spec = importlib.util.spec_from_file_location("ontology_audit", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _Rec:
    def __init__(self, row):
        self._row = row

    def __getitem__(self, key):
        return self._row[key]

    def data(self):
        return dict(self._row)


class _Result:
    def __init__(self, rows):
        self._rows = [_Rec(r) for r in rows]

    def single(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _Session:
    def __init__(self, driver):
        self._driver = driver

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, query, params=None, **kwargs):
        text = getattr(query, "text", query)
        self._driver.queries.append((query, dict(params or {})))
        return _Result(self._driver.responder(text, params or {}))


class _FakeDriver:
    def __init__(self, responder):
        self.responder = responder
        self.closed = False
        self.queries = []

    def session(self, **kwargs):
        return _Session(self)

    def close(self):
        self.closed = True


def _responder(text, params):
    if "GraphMeta {key" in text:
        return [{"v": "gen-7"}]
    if "NOT l IN $declared" in text and "RETURN count(n)" in text:
        return [{"c": 2}]
    if "NOT l IN $declared" in text:
        return [{"labels": ["Weird"], "id": "w-1"}]
    return [{"c": 0}]


def test_main_writes_json_and_markdown_and_keeps_injected_driver_open(tmp_path, capsys):
    cli = _load_cli()
    out = tmp_path / "audit.json"
    driver = _FakeDriver(_responder)

    code = cli.main(["--out", str(out)], driver=driver)

    assert code == 0
    assert driver.closed is False  # 주입된 driver는 CLI가 닫지 않는다
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["graph_generation"] == "gen-7"
    assert report["schema_version"] == 2
    by_id = {r["id"]: r for r in report["rules"]}
    assert by_id["UNDECLARED_LABEL"]["count"] == 2
    assert by_id["UNDECLARED_LABEL"]["samples"] == [{"labels": ["Weird"], "id": "w-1"}]
    assert report["summary"]["error"] == 2
    md = (tmp_path / "audit.md").read_text(encoding="utf-8")
    assert "UNDECLARED_LABEL" in md and "w-1" in md
    assert "UNDECLARED_LABEL" in capsys.readouterr().out


def test_main_returns_1_when_schema_is_invalid(tmp_path, capsys):
    cli = _load_cli()
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: 1\nclasses: {}\n", encoding="utf-8")
    code = cli.main(["--schema", str(bad), "--out", str(tmp_path / "o.json")],
                    driver=_FakeDriver(_responder))
    assert code == 1
    assert "no classes" in capsys.readouterr().err
    assert not (tmp_path / "o.json").exists()


def test_main_returns_1_when_schema_file_is_missing(tmp_path, capsys):
    cli = _load_cli()
    code = cli.main(["--schema", str(tmp_path / "nope.yaml"), "--out", str(tmp_path / "o.json")],
                    driver=_FakeDriver(_responder))
    assert code == 1
    assert "스키마" in capsys.readouterr().err
    assert not (tmp_path / "o.json").exists()


def test_main_returns_1_when_every_rule_errors(tmp_path):
    cli = _load_cli()

    def broken(text, params):
        raise RuntimeError("neo4j down")

    code = cli.main(["--out", str(tmp_path / "o.json")], driver=_FakeDriver(broken))
    assert code == 1
    assert (tmp_path / "o.json").exists()  # 오류 리포트는 그래도 남긴다


def test_partial_rule_errors_still_exit_0(tmp_path, capsys):
    cli = _load_cli()

    def flaky(text, params):
        if "NOT type(r) IN $declared" in text:
            raise RuntimeError("boom")
        return _responder(text, params)

    out = tmp_path / "o.json"
    code = cli.main(["--out", str(out)], driver=_FakeDriver(flaky))
    assert code == 0
    assert json.loads(out.read_text(encoding="utf-8"))["errored_rules"] == ["UNDECLARED_REL"]
    assert "UNDECLARED_REL" in capsys.readouterr().err


def test_non_json_serialisable_sample_values_do_not_crash(tmp_path):
    cli = _load_cli()
    stamp = datetime(2026, 12, 15, 1, 2, 3, tzinfo=timezone.utc)

    def responder(text, params):
        if "NOT l IN $declared" in text and "RETURN count(n)" not in text:
            return [{"labels": ["Weird"], "id": "w-1", "seen": stamp}]
        return _responder(text, params)

    out = tmp_path / "o.json"
    assert cli.main(["--out", str(out)], driver=_FakeDriver(responder)) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    by_id = {r["id"]: r for r in report["rules"]}
    assert str(stamp) in by_id["UNDECLARED_LABEL"]["samples"][0]["seen"]
    assert (tmp_path / "o.md").exists()


def test_md_lands_next_to_json_with_same_stem(tmp_path):
    cli = _load_cli()
    out = tmp_path / "sub" / "dir" / "my.report.json"
    assert cli.main(["--out", str(out)], driver=_FakeDriver(_responder)) == 0
    assert out.exists()
    assert (tmp_path / "sub" / "dir" / "my.report.md").exists()


def test_default_out_is_under_artifacts_relative_to_cwd(tmp_path, monkeypatch):
    cli = _load_cli()
    monkeypatch.chdir(tmp_path)
    assert cli.main([], driver=_FakeDriver(_responder)) == 0
    jsons = list((tmp_path / "artifacts").glob("ontology_audit_*.json"))
    mds = list((tmp_path / "artifacts").glob("ontology_audit_*.md"))
    assert len(jsons) == 1 and len(mds) == 1
    assert jsons[0].stem == mds[0].stem


def test_sample_limit_is_passed_to_sample_queries(tmp_path):
    cli = _load_cli()
    driver = _FakeDriver(_responder)
    assert cli.main(["--out", str(tmp_path / "o.json"), "--sample-limit", "3"],
                    driver=driver) == 0
    sample_params = [
        p for q, p in driver.queries
        if "NOT l IN $declared" in getattr(q, "text", q) and "RETURN labels(n)" in getattr(q, "text", q)
    ]
    assert sample_params and all(p["limit"] == 3 for p in sample_params)


def test_timeout_is_passed_to_neo4j_query(tmp_path, monkeypatch):
    cli = _load_cli()

    class _Query:
        def __init__(self, text, timeout=None):
            self.text = text
            self.timeout = timeout

    fake = types.ModuleType("neo4j")
    fake.Query = _Query
    monkeypatch.setitem(sys.modules, "neo4j", fake)
    driver = _FakeDriver(_responder)
    assert cli.main(["--out", str(tmp_path / "o.json"), "--timeout", "7.5"], driver=driver) == 0
    wrapped = [q for q, _ in driver.queries if isinstance(q, _Query)]
    assert wrapped and all(q.timeout == 7.5 for q in wrapped)


def test_owned_driver_is_closed(tmp_path, monkeypatch):
    cli = _load_cli()
    driver = _FakeDriver(_responder)
    monkeypatch.setattr(cli, "_connect", lambda: driver)
    assert cli.main(["--out", str(tmp_path / "o.json")]) == 0
    assert driver.closed is True


def test_owned_driver_is_closed_even_when_rules_blow_up(tmp_path, monkeypatch):
    cli = _load_cli()
    driver = _FakeDriver(_responder)
    monkeypatch.setattr(cli, "_connect", lambda: driver)
    monkeypatch.setattr(cli, "run_rules", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    try:
        cli.main(["--out", str(tmp_path / "o.json")])
    except ValueError:
        pass
    assert driver.closed is True


class _VerifiableDrv:
    def __init__(self, verify_exc=None):
        self.verify_exc = verify_exc
        self.closed = False

    def verify_connectivity(self):
        if self.verify_exc:
            raise self.verify_exc

    def close(self):
        self.closed = True


def _clear_neo4j_env(monkeypatch):
    for name in ("GRAPH_NEO4J_TEST_URI", "GRAPH_NEO4J_TEST_USER", "GRAPH_NEO4J_TEST_PASSWORD",
                 "NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD"):
        monkeypatch.delenv(name, raising=False)


def test_connect_returns_none_when_neo4j_package_is_missing(tmp_path, monkeypatch, capsys):
    cli = _load_cli()
    monkeypatch.setitem(sys.modules, "neo4j", None)  # import → ImportError
    monkeypatch.setenv("NEO4J_URI", "bolt://x:7687")
    monkeypatch.setenv("NEO4J_PASSWORD", "s3cret-pw")
    assert cli._connect() is None
    assert cli.main(["--out", str(tmp_path / "o.json")]) == 1
    captured = capsys.readouterr()
    assert "neo4j" in captured.err
    assert "s3cret-pw" not in captured.out + captured.err
    assert not (tmp_path / "o.json").exists()


def test_connect_returns_none_when_env_is_missing(tmp_path, monkeypatch, capsys):
    cli = _load_cli()
    _clear_neo4j_env(monkeypatch)
    fake = types.ModuleType("neo4j")
    fake.GraphDatabase = types.SimpleNamespace(
        driver=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not connect"))
    )
    monkeypatch.setitem(sys.modules, "neo4j", fake)
    assert cli._connect() is None
    assert cli.main(["--out", str(tmp_path / "o.json")]) == 1
    assert "NEO4J" in capsys.readouterr().err
    assert not (tmp_path / "o.json").exists()


def test_connect_requires_password_even_when_uri_is_set(monkeypatch, capsys):
    cli = _load_cli()
    _clear_neo4j_env(monkeypatch)
    monkeypatch.setenv("GRAPH_NEO4J_TEST_URI", "bolt://x:7687")
    fake = types.ModuleType("neo4j")
    fake.GraphDatabase = types.SimpleNamespace(driver=lambda *a, **k: _VerifiableDrv())
    monkeypatch.setitem(sys.modules, "neo4j", fake)
    assert cli._connect() is None
    assert "NEO4J" in capsys.readouterr().err


def test_connect_uses_env_and_never_prints_password(monkeypatch, capsys):
    cli = _load_cli()
    _clear_neo4j_env(monkeypatch)
    monkeypatch.setenv("GRAPH_NEO4J_TEST_URI", "bolt://scratch:7687")
    monkeypatch.setenv("GRAPH_NEO4J_TEST_PASSWORD", "s3cret-pw")
    seen = {}
    fake = types.ModuleType("neo4j")
    fake.GraphDatabase = types.SimpleNamespace(
        driver=lambda uri, auth, **kw: seen.update(uri=uri, auth=auth, kw=kw) or _VerifiableDrv()
    )
    monkeypatch.setitem(sys.modules, "neo4j", fake)
    assert isinstance(cli._connect(), _VerifiableDrv)
    assert seen["uri"] == "bolt://scratch:7687"
    assert seen["auth"] == ("neo4j", "s3cret-pw")
    assert seen["kw"] == {"notifications_disabled_categories": ["UNRECOGNIZED"]}
    captured = capsys.readouterr()
    assert "s3cret-pw" not in captured.out + captured.err


def test_connect_failure_returns_none_without_leaking_password(monkeypatch, capsys):
    cli = _load_cli()
    _clear_neo4j_env(monkeypatch)
    monkeypatch.setenv("NEO4J_URI", "bolt://x:7687")
    monkeypatch.setenv("NEO4J_PASSWORD", "s3cret-pw")

    def boom(uri, auth, **kw):
        raise RuntimeError(f"bad auth {auth}")

    fake = types.ModuleType("neo4j")
    fake.GraphDatabase = types.SimpleNamespace(driver=boom)
    monkeypatch.setitem(sys.modules, "neo4j", fake)
    assert cli._connect() is None
    captured = capsys.readouterr()
    assert "s3cret-pw" not in captured.out + captured.err


def test_loading_repeatedly_does_not_grow_sys_path():
    _load_cli()
    before = list(sys.path)
    _load_cli()
    assert sys.path == before


def _fake_neo4j(monkeypatch, driver_fn):
    fake = types.ModuleType("neo4j")
    fake.GraphDatabase = types.SimpleNamespace(driver=driver_fn)
    monkeypatch.setitem(sys.modules, "neo4j", fake)


def test_out_with_md_suffix_is_rejected_before_connecting(tmp_path, monkeypatch, capsys):
    cli = _load_cli()
    monkeypatch.setattr(cli, "_connect", lambda: (_ for _ in ()).throw(AssertionError("no")))
    driver = _FakeDriver(_responder)
    out = tmp_path / "x.md"
    assert cli.main(["--out", str(out)], driver=driver) == 1
    assert ".md" in capsys.readouterr().err
    assert not out.exists()
    assert driver.queries == []


def test_verify_connectivity_failure_returns_none_closes_and_hides_secrets(monkeypatch, capsys):
    cli = _load_cli()
    _clear_neo4j_env(monkeypatch)
    monkeypatch.setenv("NEO4J_URI", "bolt://x:7687")
    monkeypatch.setenv("NEO4J_PASSWORD", "s3cret-pw")
    drv = _VerifiableDrv(verify_exc=RuntimeError("auth ('neo4j', 's3cret-pw') bolt://x:7687"))
    _fake_neo4j(monkeypatch, lambda uri, auth, **kw: drv)
    assert cli._connect() is None
    captured = capsys.readouterr()
    assert drv.closed is True
    assert "RuntimeError" in captured.err and "비밀번호" in captured.err
    assert "s3cret-pw" not in captured.out + captured.err
    assert "bolt://x" not in captured.out + captured.err


def test_all_rules_errored_does_not_print_clean_summary(tmp_path, capsys):
    cli = _load_cli()

    def broken(text, params):
        raise RuntimeError("down")

    assert cli.main(["--out", str(tmp_path / "o.json")], driver=_FakeDriver(broken)) == 1
    out = capsys.readouterr().out
    assert "모두 실행 실패" in out
    assert "위반 error 0" not in out


def test_zero_rules_is_not_all_errored(tmp_path, monkeypatch):
    cli = _load_cli()
    monkeypatch.setattr(cli, "build_rules", lambda schema: [])
    assert cli.main(["--out", str(tmp_path / "o.json")], driver=_FakeDriver(_responder)) == 0


def test_password_only_env_is_not_printed(monkeypatch, capsys):
    cli = _load_cli()
    _clear_neo4j_env(monkeypatch)
    monkeypatch.setenv("NEO4J_PASSWORD", "s3cret-pw")
    _fake_neo4j(monkeypatch, lambda *a, **k: _VerifiableDrv())
    assert cli._connect() is None
    captured = capsys.readouterr()
    assert "s3cret-pw" not in captured.out + captured.err


def test_username_env_and_test_user_precedence(monkeypatch):
    cli = _load_cli()
    _clear_neo4j_env(monkeypatch)
    seen = {}
    _fake_neo4j(monkeypatch, lambda uri, auth, **kw: seen.update(auth=auth) or _VerifiableDrv())
    monkeypatch.setenv("NEO4J_URI", "bolt://x:7687")
    monkeypatch.setenv("NEO4J_PASSWORD", "pw")
    monkeypatch.setenv("NEO4J_USERNAME", "alice")
    assert cli._connect() is not None
    assert seen["auth"] == ("alice", "pw")
    monkeypatch.setenv("GRAPH_NEO4J_TEST_USER", "scratch")
    assert cli._connect() is not None
    assert seen["auth"] == ("scratch", "pw")


def test_test_uri_beats_prod_uri(monkeypatch):
    cli = _load_cli()
    _clear_neo4j_env(monkeypatch)
    seen = {}
    _fake_neo4j(monkeypatch, lambda uri, auth, **kw: seen.update(uri=uri) or _VerifiableDrv())
    monkeypatch.setenv("NEO4J_URI", "bolt://prod:7687")
    monkeypatch.setenv("GRAPH_NEO4J_TEST_URI", "bolt://scratch:7687")
    monkeypatch.setenv("NEO4J_PASSWORD", "pw")
    assert cli._connect() is not None
    assert seen["uri"] == "bolt://scratch:7687"


def test_korean_samples_are_written_unescaped(tmp_path):
    cli = _load_cli()

    def responder(text, params):
        if "NOT l IN $declared" in text and "RETURN count(n)" not in text:
            return [{"labels": ["Weird"], "id": "한글-노드"}]
        return _responder(text, params)

    out = tmp_path / "o.json"
    assert cli.main(["--out", str(out)], driver=_FakeDriver(responder)) == 0
    raw = out.read_text(encoding="utf-8")
    assert "한글-노드" in raw and "\\u" not in raw


# ---- 저장소 구조 밖에서 실행 (컨테이너에 스크립트만 복사하는 운영 절차) ---------------------
# 회귀: 스크립트가 <repo>/scripts/verify/ 안에 있다고 가정하고 parents[2]를 계산해서,
# /tmp/ontology_audit.py 처럼 얕은 경로에 두면 IndexError로 죽었다.

import os  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

_API_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_copy(path: Path):
    spec = importlib.util.spec_from_file_location("ontology_audit_copy", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_find_repo_root_returns_none_when_path_is_too_shallow():
    cli = _load_cli()
    # 상위 디렉터리가 루트 하나뿐인 경로 — 예전에는 parents[2]에서 IndexError
    assert cli._find_repo_root(Path("/ontology_audit.py")) is None


def test_find_repo_root_finds_the_nearest_ancestor_with_schema(tmp_path):
    cli = _load_cli()
    (tmp_path / "ontology").mkdir()
    (tmp_path / "ontology" / "schema.yaml").write_text("version: 1\n", encoding="utf-8")
    script = tmp_path / "scripts" / "verify" / "ontology_audit.py"
    script.parent.mkdir(parents=True)
    script.write_text("", encoding="utf-8")
    assert cli._find_repo_root(script) == tmp_path
    # 구조가 달라도(더 깊거나 얕아도) 조상 중 ontology/schema.yaml이 있는 곳을 찾는다
    shallow = tmp_path / "x.py"
    shallow.write_text("", encoding="utf-8")
    assert cli._find_repo_root(shallow) == tmp_path


def test_real_script_resolves_the_repo_root():
    cli = _load_cli()
    assert cli._REPO == _REPO_ROOT


def test_standalone_copy_requires_explicit_schema(tmp_path, capsys):
    solo = tmp_path / "solo" / "ontology_audit.py"
    solo.parent.mkdir()
    shutil.copy(_SCRIPT, solo)
    cli = _load_copy(solo)
    assert cli._REPO is None

    driver = _FakeDriver(_responder)
    code = cli.main(["--out", str(tmp_path / "o.json")], driver=driver)

    assert code == 1
    assert "--schema" in capsys.readouterr().err
    assert not (tmp_path / "o.json").exists()


def test_standalone_copy_works_with_explicit_schema(tmp_path):
    solo = tmp_path / "solo" / "ontology_audit.py"
    solo.parent.mkdir()
    shutil.copy(_SCRIPT, solo)
    cli = _load_copy(solo)

    out = tmp_path / "o.json"
    code = cli.main(["--schema", str(_REPO_ROOT / "ontology" / "schema.yaml"), "--out", str(out)],
                    driver=_FakeDriver(_responder))

    assert code == 0
    assert json.loads(out.read_text(encoding="utf-8"))["schema_version"] == 2


def test_mirrored_layout_copy_uses_its_own_default_schema(tmp_path):
    # 운영 절차: <tmp>/oa/scripts/verify/ontology_audit.py + <tmp>/oa/ontology/schema.yaml
    root = tmp_path / "oa"
    script = root / "scripts" / "verify" / "ontology_audit.py"
    script.parent.mkdir(parents=True)
    (root / "ontology").mkdir()
    shutil.copy(_SCRIPT, script)
    shutil.copy(_REPO_ROOT / "ontology" / "schema.yaml", root / "ontology" / "schema.yaml")
    cli = _load_copy(script)
    assert cli._REPO == root

    out = tmp_path / "o.json"
    assert cli.main(["--out", str(out)], driver=_FakeDriver(_responder)) == 0
    assert out.exists()


def test_standalone_copy_without_app_on_path_prints_a_hint(tmp_path):
    solo = tmp_path / "solo" / "ontology_audit.py"
    solo.parent.mkdir()
    shutil.copy(_SCRIPT, solo)
    # -I: PYTHONPATH와 cwd를 무시 → app 패키지를 못 찾는 상황을 재현
    proc = subprocess.run([sys.executable, "-I", str(solo)], capture_output=True, text=True,
                          cwd=tmp_path, timeout=60)
    assert proc.returncode == 1
    assert "PYTHONPATH" in proc.stderr
    assert "Traceback" not in proc.stderr


def test_standalone_copy_runs_with_pythonpath(tmp_path):
    solo = tmp_path / "solo" / "ontology_audit.py"
    solo.parent.mkdir()
    shutil.copy(_SCRIPT, solo)
    env = {**os.environ, "PYTHONPATH": str(_API_DIR)}
    proc = subprocess.run([sys.executable, str(solo), "--help"], capture_output=True, text=True,
                          cwd=tmp_path, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "--schema" in proc.stdout
