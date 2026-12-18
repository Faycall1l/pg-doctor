"""Namespaces, IRI minting, and the mapping from snapshot attributes to aspects.

IRIs are deterministic, so rebuilding from the same manifest gives the same
graph and statements can be cited across builds.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum
from importlib.resources import files
from pathlib import Path
from urllib.parse import quote

from rdflib import Namespace, URIRef

from pgdoctor.core.provenance import Provenance

__all__ = [
    "EXISTS",
    "ID",
    "PARAMETER",
    "PGD",
    "SQLSTATE",
    "AspectSpec",
    "SubjectKind",
    "ValueKind",
    "alternative_iri",
    "concept_iri",
    "note_iri",
    "ontology_path",
    "release_iri",
    "shapes_path",
    "span_iri",
    "statement_iri",
]

PGD = Namespace("https://faycall1l.github.io/pg-doctor/ns#")
ID = Namespace("https://faycall1l.github.io/pg-doctor/id/")


def ontology_path() -> Path:
    return Path(str(files("pgdoctor.kg.ontology").joinpath("pgd.ttl")))


def shapes_path() -> Path:
    return Path(str(files("pgdoctor.kg.ontology").joinpath("shapes.ttl")))


class ValueKind(Enum):
    BOOLEAN = "boolean"  # presence
    TEXT = "text"  # plain string
    EXPR = "expr"  # core Expr: a C expression, possibly build-dependent
    CONCEPT = "concept"  # member of a SKOS concept scheme
    MEMBER = "member"  # one member of a set-valued aspect: True or None


@dataclass(frozen=True, slots=True)
class AspectSpec:
    aspect: URIRef
    kind: ValueKind
    scheme: URIRef | None = None


@dataclass(frozen=True, slots=True)
class SubjectKind:
    cls: URIRef
    segment: str
    aspects: dict[str, AspectSpec]

    def subject_iri(self, key: str) -> URIRef:
        return ID[f"{self.segment}/{quote(key, safe='')}"]

    def spec(self, attribute: str) -> tuple[AspectSpec, str | None]:
        """The aspect of a snapshot attribute, and the member for set-valued ones."""
        name, sep, member = attribute.partition(":")
        spec = self.aspects.get(name)
        if spec is None or (spec.kind is ValueKind.MEMBER) != bool(sep):
            raise KeyError(f"{self.segment}: no aspect for attribute {attribute!r}")
        # A member may be empty: the enum label "" (any TLS version).
        return spec, member if sep else None


EXISTS = AspectSpec(PGD.exists, ValueKind.BOOLEAN)

PARAMETER = SubjectKind(
    PGD.ConfigurationParameter,
    "parameter",
    {
        "type": AspectSpec(PGD.parameterType, ValueKind.CONCEPT, PGD.ParameterTypes),
        "context": AspectSpec(PGD.context, ValueKind.CONCEPT, PGD.ParameterContexts),
        "group": AspectSpec(PGD.configGroup, ValueKind.CONCEPT, PGD.ConfigGroups),
        "short_desc": AspectSpec(PGD.shortDescription, ValueKind.TEXT),
        "long_desc": AspectSpec(PGD.longDescription, ValueKind.TEXT),
        "boot_val": AspectSpec(PGD.bootValue, ValueKind.EXPR),
        "default": AspectSpec(PGD.defaultValue, ValueKind.EXPR),
        "min": AspectSpec(PGD.minValue, ValueKind.EXPR),
        "max": AspectSpec(PGD.maxValue, ValueKind.EXPR),
        "enum_options": AspectSpec(PGD.enumOptions, ValueKind.TEXT),
        "build_condition": AspectSpec(PGD.buildCondition, ValueKind.TEXT),
        "flag": AspectSpec(PGD.flag, ValueKind.MEMBER),
        "old_name": AspectSpec(PGD.oldName, ValueKind.MEMBER),
        "enum_label": AspectSpec(PGD.enumLabel, ValueKind.MEMBER),
    },
)

SQLSTATE = SubjectKind(
    PGD.SqlState,
    "sqlstate",
    {
        "severity": AspectSpec(PGD.severity, ValueKind.CONCEPT, PGD.Severities),
        "condition": AspectSpec(PGD.conditionName, ValueKind.TEXT),
        "section": AspectSpec(PGD.sectionClass, ValueKind.CONCEPT, PGD.SqlStateClasses),
        "section_title": AspectSpec(PGD.sectionTitle, ValueKind.TEXT),
        "macro": AspectSpec(PGD.macro, ValueKind.MEMBER),
    },
)

# Concepts of schemes fixed by the ontology live in its namespace; schemes that
# grow with the data (groups, SQLSTATE classes) are minted under ID.
_FIXED_SCHEMES = {
    PGD.ParameterTypes: lambda v: PGD[f"type-{v}"],
    PGD.ParameterContexts: lambda v: PGD[v],
    PGD.Severities: lambda v: PGD[f"severity-{v}"],
}
_DATA_SCHEMES = {
    PGD.ConfigGroups: "config-group",
    PGD.SqlStateClasses: "sqlstate-class",
}


def concept_iri(scheme: URIRef, notation: str) -> URIRef:
    if scheme in _FIXED_SCHEMES:
        return _FIXED_SCHEMES[scheme](notation)
    return ID[f"{_DATA_SCHEMES[scheme]}/{quote(notation, safe='')}"]


def release_iri(tag: str) -> URIRef:
    return ID[f"release/{tag}"]


def _digest(*parts: object) -> str:
    return hashlib.sha256("\x1f".join(map(str, parts)).encode()).hexdigest()[:20]


def note_iri(p: Provenance) -> URIRef:
    return ID[f"note/{_digest(p.path, p.ref, p.line_start, p.line_end)}"]


def span_iri(p: Provenance) -> URIRef:
    return ID[f"span/{_digest(p.path, p.ref, p.line_start, p.line_end)}"]


def alternative_iri(statement: URIRef, condition: str) -> URIRef:
    return ID[f"value/{_digest(statement, condition)}"]


def statement_iri(
    subject: URIRef, aspect: URIRef, member: str | None, first_ordinal: int
) -> URIRef:
    return ID[f"statement/{_digest(subject, aspect, member, first_ordinal)}"]
