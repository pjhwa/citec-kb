"""스키마 → 읽기 전용 Cypher 감사 규칙.

모든 쿼리는 count_query(위반 건수, 별칭 `c`)와 sample_query(`$limit`까지의
위반 샘플)를 한 쌍으로 가진다. 라벨/관계/속성 이름은 loader가 식별자 형태를
검증한 값만 f-string으로 끼워 넣고, 값(리스트 등)은 모두 파라미터로 바인딩한다.
sync를 막지 않는다 — 결과는 리포트로만 쓰인다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.ontology.loader import Schema


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str
    count_query: str
    sample_query: str
    params: dict = field(default_factory=dict)


_WRITE_RE = re.compile(
    r"\b(MERGE|CREATE|SET|DELETE|DETACH|REMOVE|DROP|CALL|LOAD|FOREACH)\b", re.IGNORECASE
)


def assert_read_only(query: str) -> None:
    match = _WRITE_RE.search(query)
    if match:
        raise ValueError(f"write keyword {match.group(1)!r} in audit query: {query!r}")


def _ident(var: str) -> str:
    """노드를 사람이 알아볼 수 있게 하는 식별 표현(클래스마다 키 속성이 다르다)."""
    return f"coalesce({var}.id, {var}.canonical_name, {var}.external_id, {var}.key)"


def _undeclared_label_rule(schema: Schema) -> Rule:
    where = "WHERE any(l IN labels(n) WHERE NOT l IN $declared)"
    return Rule(
        id="UNDECLARED_LABEL",
        severity="error",
        count_query=f"MATCH (n) {where} RETURN count(n) AS c",
        sample_query=(
            f"MATCH (n) {where} "
            f"RETURN labels(n) AS labels, {_ident('n')} AS id LIMIT $limit"
        ),
        params={"declared": schema.declared_labels()},
    )


def _undeclared_rel_rule(schema: Schema) -> Rule:
    where = "WHERE NOT type(r) IN $declared"
    return Rule(
        id="UNDECLARED_REL",
        severity="error",
        count_query=f"MATCH ()-[r]->() {where} RETURN count(r) AS c",
        sample_query=(
            f"MATCH (a)-[r]->(b) {where} "
            f"RETURN type(r) AS rel, {_ident('a')} AS src, {_ident('b')} AS dst LIMIT $limit"
        ),
        params={"declared": schema.declared_relations()},
    )


def _domain_range_rules(schema: Schema) -> list[Rule]:
    rules = []
    for name, rel in schema.relations.items():
        match = f"MATCH (a)-[r:{name}]->(b)"
        where = (
            "WHERE NOT (any(l IN labels(a) WHERE l IN $from_labels) "
            "AND any(l IN labels(b) WHERE l IN $to_labels))"
        )
        rules.append(Rule(
            id=f"DOMAIN_RANGE:{name}",
            severity="warn",
            count_query=f"{match} {where} RETURN count(r) AS c",
            sample_query=(
                f"{match} {where} RETURN {_ident('a')} AS src, labels(a) AS src_labels, "
                f"{_ident('b')} AS dst, labels(b) AS dst_labels LIMIT $limit"
            ),
            params={"from_labels": list(rel.from_labels), "to_labels": list(rel.to_labels)},
        ))
    return rules


def _key_rules(schema: Schema) -> list[Rule]:
    rules = []
    for name, cls in schema.classes.items():
        rules.append(Rule(
            id=f"MISSING_KEY:{name}",
            severity="warn",
            count_query=f"MATCH (n:{name}) WHERE n.{cls.key} IS NULL RETURN count(n) AS c",
            sample_query=(
                f"MATCH (n:{name}) WHERE n.{cls.key} IS NULL "
                f"RETURN elementId(n) AS node LIMIT $limit"
            ),
        ))
        dup = (
            f"MATCH (n:{name}) WHERE n.{cls.key} IS NOT NULL "
            f"WITH n.{cls.key} AS k, count(*) AS occurrences WHERE occurrences > 1"
        )
        rules.append(Rule(
            id=f"DUPLICATE_KEY:{name}",
            severity="error",
            count_query=f"{dup} RETURN count(k) AS c",
            sample_query=(
                f"{dup} RETURN k AS key, occurrences ORDER BY occurrences DESC LIMIT $limit"
            ),
        ))
    return rules


def _constraint_rules(schema: Schema) -> list[Rule]:
    rules = []
    for c in schema.constraints:
        if c.kind == "required_property":
            where = f"MATCH (n:{c.class_name}) WHERE n.{c.property} IS NULL"
            rules.append(Rule(
                id=c.id, severity=c.severity,
                count_query=f"{where} RETURN count(n) AS c",
                sample_query=f"{where} RETURN {_ident('n')} AS id LIMIT $limit",
            ))
        elif c.kind == "required_relation":
            pattern = (
                f"(n)-[:{c.relation}]->()" if c.direction == "out" else f"(n)<-[:{c.relation}]-()"
            )
            where = f"MATCH (n:{c.class_name}) WHERE NOT {pattern}"
            rules.append(Rule(
                id=c.id, severity=c.severity,
                count_query=f"{where} RETURN count(n) AS c",
                sample_query=f"{where} RETURN {_ident('n')} AS id LIMIT $limit",
            ))
        else:  # rel_property_in
            where = (
                f"MATCH (a)-[r]->(b) WHERE r.{c.property} IS NULL OR NOT r.{c.property} IN $values"
            )
            rules.append(Rule(
                id=c.id, severity=c.severity,
                count_query=f"{where} RETURN count(r) AS c",
                sample_query=(
                    f"{where} RETURN type(r) AS rel, r.{c.property} AS value, "
                    f"{_ident('a')} AS src, {_ident('b')} AS dst LIMIT $limit"
                ),
                params={"values": list(c.values)},
            ))
    return rules


# scripts/verify/ghost_node_audit.py의 판정과 같은 조건이다(source_type NULL,
# Document 단일 라벨, 관계 0개). 그 스크립트는 수정하지 않는다 — 조건이 갈라지지
# 않는지는 tests/test_ontology_audit_db.py가 실제 DB로 확인한다.
_GHOST_MATCH = (
    "MATCH (d:Document) WHERE d.source_type IS NULL AND labels(d) = ['Document'] "
    "OPTIONAL MATCH (d)-[r]-() WITH d, count(r) AS degree WHERE degree = 0"
)


def _ghost_rule() -> Rule:
    return Rule(
        id="GHOST_NODE",
        severity="warn",
        count_query=f"{_GHOST_MATCH} RETURN count(d) AS c",
        sample_query=(
            f"{_GHOST_MATCH} RETURN d.id AS id, d.external_id AS external_id "
            f"ORDER BY d.id LIMIT $limit"
        ),
    )


def build_rules(schema: Schema) -> list[Rule]:
    return [
        _undeclared_label_rule(schema),
        _undeclared_rel_rule(schema),
        *_domain_range_rules(schema),
        *_key_rules(schema),
        *_constraint_rules(schema),
        _ghost_rule(),
    ]
