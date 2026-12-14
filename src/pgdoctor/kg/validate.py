"""SHACL validation of a built graph against the shapes of the ontology."""

from __future__ import annotations

from dataclasses import dataclass

from pyshacl import validate as shacl_validate
from rdflib import Graph

from pgdoctor.kg.vocab import ontology_path, shapes_path

__all__ = ["ValidationReport", "validate"]


@dataclass(frozen=True, slots=True)
class ValidationReport:
    conforms: bool
    text: str


def validate(data: Graph) -> ValidationReport:
    """Validate the data together with the ontology.

    The ontology is merged into the data graph rather than passed as pySHACL's
    ont_graph: the data refers to individuals the ontology defines (concept
    schemes, aspects), and the store serves both together, so that union is
    what must conform. No inference is run: the shapes check what the build
    wrote, not what a reasoner could add.
    """
    shapes = Graph().parse(shapes_path(), format="turtle")
    union = Graph()
    for triple in data:
        union.add(triple)
    union.parse(ontology_path(), format="turtle")
    conforms, _, text = shacl_validate(union, shacl_graph=shapes, inference="none", advanced=True)
    return ValidationReport(bool(conforms), str(text))
