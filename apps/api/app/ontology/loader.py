"""ontology/schema.yaml 로더.

클래스·관계 이름과 속성 이름은 검증기가 Cypher 문자열에 직접 끼워 넣는다
(라벨/관계 타입은 파라미터로 바인딩할 수 없다). 그래서 여기서 식별자 형태를
엄격히 검사해 Cypher 삽입을 막는다 — 이 검사가 이 모듈의 핵심 안전장치다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# 쓰기 Cypher 키워드. 검증기의 읽기 전용 검사(assert_read_only)와 같은 목록을
# 쓰므로(단일 출처) 식별자로도 금지한다 — 아니면 검증기가 닫힌 채 실패한다.
WRITE_KEYWORDS = (
    "MERGE", "CREATE", "SET", "DELETE", "DETACH", "REMOVE", "DROP", "CALL", "LOAD", "FOREACH",
)
WRITE_KEYWORD_RE = re.compile(r"\b(" + "|".join(WRITE_KEYWORDS) + r")\b", re.IGNORECASE)
SEVERITIES = ("info", "warn", "error")
CLASS_KINDS = ("entity", "placeholder", "meta")
CONSTRAINT_KINDS = ("required_property", "required_relation", "rel_property_in")
DIRECTIONS = ("out", "in")


class SchemaError(ValueError):
    """스키마 파일이 잘못되었을 때."""


@dataclass(frozen=True)
class ClassDef:
    name: str
    key: str
    kind: str = "entity"


@dataclass(frozen=True)
class RelationDef:
    name: str
    from_labels: tuple[str, ...]
    to_labels: tuple[str, ...]


@dataclass(frozen=True)
class Constraint:
    id: str
    kind: str
    severity: str
    class_name: str | None = None
    property: str | None = None
    relation: str | None = None
    direction: str = "out"
    values: tuple[str, ...] = ()


@dataclass(frozen=True)
class Schema:
    version: int
    classes: dict[str, ClassDef]
    relations: dict[str, RelationDef]
    constraints: tuple[Constraint, ...]

    def declared_labels(self) -> list[str]:
        return sorted(self.classes)

    def declared_relations(self) -> list[str]:
        return sorted(self.relations)


def _ident(value: Any, what: str) -> str:
    if not isinstance(value, str) or not IDENT_RE.fullmatch(value):
        raise SchemaError(f"{what}: invalid identifier {value!r}")
    if value.upper() in WRITE_KEYWORDS:
        raise SchemaError(f"{what}: identifier {value!r} is a reserved write keyword")
    return value


def _severity(raw: dict) -> str:
    severity = raw.get("severity", "warn")
    if severity not in SEVERITIES:
        raise SchemaError(f"constraint {raw.get('id')!r}: invalid severity {severity!r}")
    return severity


def _parse_classes(data: dict) -> dict[str, ClassDef]:
    classes: dict[str, ClassDef] = {}
    raw = data.get("classes")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise SchemaError("classes must be a mapping")
    for name, spec in raw.items():
        _ident(name, "class name")
        if not isinstance(spec, dict):
            raise SchemaError(f"class {name}: spec must be a mapping")
        key = _ident(spec.get("key"), f"class {name} key")
        kind = spec.get("kind", "entity")
        if kind not in CLASS_KINDS:
            raise SchemaError(f"class {name}: invalid kind {kind!r}")
        classes[name] = ClassDef(name=name, key=key, kind=kind)
    if not classes:
        raise SchemaError("no classes declared")
    return classes


def _parse_relations(data: dict, classes: dict[str, ClassDef]) -> dict[str, RelationDef]:
    relations: dict[str, RelationDef] = {}
    raw = data.get("relations")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise SchemaError("relations must be a mapping")
    for name, spec in raw.items():
        _ident(name, "relation name")
        if not isinstance(spec, dict):
            raise SchemaError(f"relation {name}: spec must be a mapping")
        ends: dict[str, tuple[str, ...]] = {}
        for side in ("from", "to"):
            labels = spec.get(side)
            if not isinstance(labels, list) or not labels:
                raise SchemaError(f"relation {name}: '{side}' must be a non-empty list")
            for label in labels:
                if not isinstance(label, str) or label not in classes:
                    raise SchemaError(f"relation {name}: unknown class {label!r} in '{side}'")
            ends[side] = tuple(labels)
        relations[name] = RelationDef(name=name, from_labels=ends["from"], to_labels=ends["to"])
    return relations


def _parse_constraints(
    data: dict, classes: dict[str, ClassDef], relations: dict[str, RelationDef]
) -> tuple[Constraint, ...]:
    seen: set[str] = set()
    out: list[Constraint] = []
    raw_list = data.get("constraints")
    if raw_list is None:
        raw_list = []
    if not isinstance(raw_list, list):
        raise SchemaError("constraints must be a list")
    for raw in raw_list:
        if not isinstance(raw, dict):
            raise SchemaError("constraint must be a mapping")
        cid = raw.get("id")
        if not isinstance(cid, str) or not cid:
            raise SchemaError("constraint requires a non-empty string id")
        if cid in seen:
            raise SchemaError(f"duplicate constraint id {cid!r}")
        seen.add(cid)
        kind = raw.get("kind")
        if kind not in CONSTRAINT_KINDS:
            raise SchemaError(f"constraint {cid}: invalid kind {kind!r}")
        severity = _severity(raw)

        if kind in ("required_property", "required_relation"):
            class_name = raw.get("class")
            if not isinstance(class_name, str) or class_name not in classes:
                raise SchemaError(f"constraint {cid}: unknown class {class_name!r}")
        else:
            class_name = None

        if kind == "required_property":
            out.append(Constraint(
                id=cid, kind=kind, severity=severity, class_name=class_name,
                property=_ident(raw.get("property"), f"constraint {cid} property"),
            ))
        elif kind == "required_relation":
            relation = raw.get("relation")
            if not isinstance(relation, str) or relation not in relations:
                raise SchemaError(f"constraint {cid}: unknown relation {relation!r}")
            direction = raw.get("direction", "out")
            if direction not in DIRECTIONS:
                raise SchemaError(f"constraint {cid}: invalid direction {direction!r}")
            out.append(Constraint(
                id=cid, kind=kind, severity=severity, class_name=class_name,
                relation=relation, direction=direction,
            ))
        else:
            values = raw.get("values")
            if (
                not isinstance(values, list) or not values
                or not all(isinstance(v, str) for v in values)
            ):
                raise SchemaError(f"constraint {cid}: values must be a non-empty list of strings")
            out.append(Constraint(
                id=cid, kind=kind, severity=severity,
                property=_ident(raw.get("property"), f"constraint {cid} property"),
                values=tuple(values),
            ))
    return tuple(out)


def parse_schema(data: Any) -> Schema:
    if not isinstance(data, dict):
        raise SchemaError("schema root must be a mapping")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise SchemaError("version must be an integer")
    classes = _parse_classes(data)
    relations = _parse_relations(data, classes)
    constraints = _parse_constraints(data, classes, relations)
    return Schema(version=version, classes=classes, relations=relations, constraints=constraints)


class _UniqueKeyLoader(yaml.SafeLoader):
    """매핑의 중복 키를 어느 깊이에서든 거부한다(기본 동작은 조용히 덮어씀)."""


def _construct_unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False):
    loader.flatten_mapping(node)
    seen: set = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        try:
            dup = key in seen
        except TypeError:
            continue  # 해시 불가 키는 아래 기본 생성기가 오류로 처리한다
        if dup:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark
            )
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def load_schema(path: str | Path) -> Schema:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.load(f, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader 하위 클래스
    except yaml.YAMLError as exc:
        raise SchemaError(f"invalid YAML in {path}: {exc}") from exc
    return parse_schema(data)
