"""app.ontology.loader — YAML 스키마 파싱/검증 단위 테스트(DB 없음)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.ontology.loader import SchemaError, load_schema, parse_schema

_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "ontology" / "schema.yaml"


def _base() -> dict:
    return {
        "version": 1,
        "classes": {
            "Document": {"key": "id"},
            "Component": {"key": "canonical_name"},
        },
        "relations": {
            "HAS_COMPONENT": {"from": ["Document"], "to": ["Component"]},
        },
        "constraints": [],
    }


def test_v2_schema_file_loads_and_matches_expected_shape():
    schema = load_schema(_SCHEMA_PATH)
    assert schema.version == 2
    assert set(schema.classes) == {
        "Document", "FailureBucket", "Component", "BusinessEntity",
        "UnresolvedPage", "GraphMeta", "Domain",
    }
    assert schema.classes["UnresolvedPage"].key == "external_id"
    assert schema.classes["UnresolvedPage"].kind == "placeholder"
    assert schema.classes["GraphMeta"].kind == "meta"
    assert set(schema.relations) == {
        "PARENT_OF", "HAS_COMPONENT", "MENTIONS_ENTITY", "REFERENCES",
        "HAS_EVIDENCE", "SIMILAR_TO", "IN_DOMAIN", "BROADER",
    }
    # PARENT_OF는 (부모)-[:PARENT_OF]->(자식 Document)로 저장된다.
    assert set(schema.relations["PARENT_OF"].from_labels) == {"Document", "UnresolvedPage"}
    assert schema.relations["PARENT_OF"].to_labels == ("Document",)
    assert {c.id for c in schema.constraints} == {
        "C-DOC-SOURCE-TYPE", "C-FB-NAME", "C-REL-TAG",
    }


def test_declared_lists_are_sorted():
    schema = parse_schema(_base())
    assert schema.declared_labels() == ["Component", "Document"]
    assert schema.declared_relations() == ["HAS_COMPONENT"]


def test_constraint_defaults_and_fields():
    data = _base()
    data["constraints"] = [
        {"id": "C-1", "kind": "required_property", "class": "Document", "property": "title"},
        {"id": "C-2", "kind": "required_relation", "class": "Document",
         "relation": "HAS_COMPONENT", "direction": "in", "severity": "info"},
        {"id": "C-3", "kind": "rel_property_in", "property": "tag", "values": ["A", "B"],
         "severity": "error"},
    ]
    c1, c2, c3 = parse_schema(data).constraints
    assert (c1.severity, c1.class_name, c1.property) == ("warn", "Document", "title")
    assert (c2.relation, c2.direction, c2.severity) == ("HAS_COMPONENT", "in", "info")
    assert (c3.values, c3.severity) == (("A", "B"), "error")


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda d: d.update(version="1"), "version"),
        (lambda d: d["classes"].update({"Bad Name": {"key": "id"}}), "identifier"),
        (lambda d: d["classes"].update({"X) DETACH DELETE n //": {"key": "id"}}), "identifier"),
        (lambda d: d["classes"]["Document"].update(key="id; DROP"), "identifier"),
        (lambda d: d["classes"]["Document"].update(kind="weird"), "kind"),
        (lambda d: d["relations"]["HAS_COMPONENT"].update(to=["Nope"]), "unknown class"),
        (lambda d: d["relations"]["HAS_COMPONENT"].update(to=[]), "non-empty"),
        (lambda d: d.update(classes={}), "no classes"),
    ],
)
def test_invalid_schema_is_rejected(mutate, message):
    data = _base()
    mutate(data)
    with pytest.raises(SchemaError, match=message):
        parse_schema(data)


@pytest.mark.parametrize(
    "constraints, message",
    [
        ([{"id": "C", "kind": "nope"}], "kind"),
        ([{"id": "C", "kind": "required_property", "class": "Document",
           "property": "p", "severity": "fatal"}], "severity"),
        ([{"id": "C", "kind": "required_property", "class": "Missing", "property": "p"}], "class"),
        ([{"id": "C", "kind": "required_relation", "class": "Document",
           "relation": "NOPE"}], "relation"),
        ([{"id": "C", "kind": "required_relation", "class": "Document",
           "relation": "HAS_COMPONENT", "direction": "sideways"}], "direction"),
        ([{"id": "C", "kind": "rel_property_in", "property": "tag", "values": []}], "values"),
        ([{"id": "C", "kind": "required_property", "class": "Document", "property": "p"},
          {"id": "C", "kind": "required_property", "class": "Document", "property": "q"}],
         "duplicate"),
        ([{"kind": "required_property", "class": "Document", "property": "p"}], "id"),
    ],
)
def test_invalid_constraints_are_rejected(constraints, message):
    data = _base()
    data["constraints"] = constraints
    with pytest.raises(SchemaError, match=message):
        parse_schema(data)


def test_load_schema_wraps_yaml_errors(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: [unclosed", encoding="utf-8")
    with pytest.raises(SchemaError, match="YAML"):
        load_schema(bad)


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda d: d["classes"].update({"Document\n": {"key": "id"}}), "identifier"),
        (lambda d: d["classes"]["Document"].update(key="id\n"), "identifier"),
        (lambda d: d["relations"].update({"REL\n": {"from": ["Document"], "to": ["Component"]}}),
         "identifier"),
        (lambda d: d.update(version=True), "version"),
        (lambda d: d["classes"].update({False: {"key": "id"}}), "identifier"),
        (lambda d: d.update(classes=["Document"]), "classes"),
        (lambda d: d.update(classes="Document"), "classes"),
        (lambda d: d.update(relations=["HAS_COMPONENT"]), "relations"),
        (lambda d: d.update(relations="x"), "relations"),
        (lambda d: d["classes"].update(Document="id"), "class Document"),
        (lambda d: d["classes"].update(Document=["id"]), "class Document"),
        (lambda d: d["relations"].update(HAS_COMPONENT="x"), "relation HAS_COMPONENT"),
        (lambda d: d["relations"].update(HAS_COMPONENT=["Document"]), "relation HAS_COMPONENT"),
        (lambda d: d["relations"]["HAS_COMPONENT"].update(to=[["Component"]]), "unknown class"),
        (lambda d: d["relations"]["HAS_COMPONENT"].update(to=[1]), "unknown class"),
        (lambda d: d["relations"]["HAS_COMPONENT"].update(to="Component"), "non-empty"),
        (lambda d: d.update(constraints={"id": "C"}), "constraints"),
        (lambda d: d.update(constraints="x"), "constraints"),
    ],
)
def test_malformed_shapes_raise_schema_error(mutate, message):
    data = _base()
    mutate(data)
    with pytest.raises(SchemaError, match=message):
        parse_schema(data)


@pytest.mark.parametrize("root", [[], "x", None, 3])
def test_non_mapping_root_is_rejected(root):
    with pytest.raises(SchemaError, match="root"):
        parse_schema(root)


@pytest.mark.parametrize(
    "constraint, message",
    [
        ({"id": "C", "kind": "required_property", "class": "Document", "property": "x\n"},
         "identifier"),
        ({"id": "C", "kind": "rel_property_in", "property": "tag\n", "values": ["A"]},
         "identifier"),
        ({"id": "C", "kind": "required_property", "class": ["Document"], "property": "p"},
         "unknown class"),
        ({"id": "C", "kind": "required_relation", "class": {"a": 1},
          "relation": "HAS_COMPONENT"}, "unknown class"),
        ({"id": "C", "kind": "required_relation", "class": "Document",
          "relation": ["HAS_COMPONENT"]}, "unknown relation"),
        ({"id": ["C"], "kind": "required_property", "class": "Document", "property": "p"},
         "id"),
    ],
)
def test_constraint_shape_and_identifier_errors(constraint, message):
    data = _base()
    data["constraints"] = [constraint]
    with pytest.raises(SchemaError, match=message):
        parse_schema(data)


def test_non_dict_constraint_entry_is_rejected():
    data = _base()
    data["constraints"] = ["C-1"]
    with pytest.raises(SchemaError, match="mapping"):
        parse_schema(data)


@pytest.mark.parametrize(
    "text",
    [
        "version: 1\nclasses:\n  A: {key: id}\nclasses:\n  B: {key: id}\n",
        "version: 1\nclasses:\n  A: {key: id}\n  A: {key: id2}\n",
    ],
)
def test_duplicate_yaml_keys_are_rejected(tmp_path, text):
    f = tmp_path / "dup.yaml"
    f.write_text(text, encoding="utf-8")
    with pytest.raises(SchemaError, match="duplicate"):
        load_schema(f)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["classes"].update({"Call": {"key": "id"}}),
        lambda d: d["classes"]["Document"].update({"key": "set"}),
        lambda d: d["relations"].update(
            {"CREATE": {"from": ["Document"], "to": ["Component"]}}),
        lambda d: d["constraints"].append(
            {"id": "C", "kind": "required_property", "class": "Document", "property": "Delete"}),
    ],
)
def test_write_keyword_identifiers_are_rejected(mutate):
    data = _base()
    mutate(data)
    with pytest.raises(SchemaError, match="reserved write keyword"):
        parse_schema(data)


def test_identifiers_merely_containing_a_keyword_are_accepted():
    data = _base()
    data["classes"]["Settings"] = {"key": "Created"}
    data["constraints"].append(
        {"id": "C", "kind": "required_property", "class": "Settings", "property": "setup"})
    assert "Settings" in parse_schema(data).classes
