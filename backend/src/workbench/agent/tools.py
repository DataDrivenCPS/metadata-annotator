"""Typed tool functions the agent can call. Read-only by construction: they can inspect the
revision the run is based on, the vocabulary, sources and guidance, but only the project
service can change the model.

These are plain Python functions so they can later be exposed over MCP unchanged.
"""

from __future__ import annotations

from typing import Any

from ..graph import ProjectGraph
from ..project import Project
from ..projection import (
    ConnectionPointRow, ConnectionRow, EntityRow, EquipmentRow, PointRow, RelationshipRow, SpaceRow, typed_field,
    project as project_view,
)
from ..vocabulary import S223, Vocabulary
from .guidance import FAMILY_TOPICS, SkillGuidance

PREFIXES = [
    ("unit:", "http://qudt.org/vocab/unit/"),
    ("quantitykind:", "http://qudt.org/vocab/quantitykind/"),
    ("s223:", str(S223)),
    ("brick:", "https://brickschema.org/schema/Brick#"),
]


def curie(vocab: Vocabulary, iri: str | None) -> str:
    if not iri:
        return "-"
    prefixes = [(f"{p}:", ns) for p, ns in vocab.namespaces.items() if p in ("watr",)] + PREFIXES
    for p, ns in prefixes:
        if iri.startswith(ns):
            return p + iri[len(ns):]
    short = vocab.curie(iri)  # other prefixes the ontologies declare, e.g. g36:
    return short if short != iri else f"<{iri}>"


def term_ref(vocab: Vocabulary, ref) -> str:
    """``label [curie]``, or just the curie when the label only respells its name."""
    if ref is None:
        return "-"
    short = curie(vocab, ref.iri)
    return short if _plain(ref.label) == _plain(short.rsplit(":", 1)[-1]) else f"{ref.label} [{short}]"


def _plain(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())


def entity_line(vocab: Vocabulary, row) -> str:
    if isinstance(row, EquipmentRow):
        parent = f" | inside: {row.contained_in.id}" if row.contained_in else ""
        place = f" | in space: {row.location.id} (\"{row.location.label}\")" if row.location else ""
        process = f" | process: {term_ref(vocab, row.process)}" if row.process else ""
        return (f"{row.id} | equipment \"{row.label}\" | type: {term_ref(vocab, row.type)}{process} | "
                f"points: {row.point_count}{parent}{place}")
    if isinstance(row, EntityRow):
        return f"{row.id} | {term_ref(vocab, row.type)} \"{row.label}\" | relationships: {row.relation_count}"
    if isinstance(row, RelationshipRow):
        target = f"{row.object.id} (\"{row.object.label}\")" if row.object else term_ref(vocab, row.value)
        return (f"{row.id} | {row.subject.id} (\"{row.subject.label}\") {curie(vocab, row.relation.iri)} {target}")
    if isinstance(row, SpaceRow):
        parent = f" | part of: {row.part_of.id} (\"{row.part_of.label}\")" if row.part_of else ""
        return (f"{row.id} | space \"{row.label}\" | type: {term_ref(vocab, row.type)}{parent} | "
                f"equipment in it: {row.equipment_count}")
    if isinstance(row, PointRow):
        eq = f"{row.equipment.id} (\"{row.equipment.label}\")" if row.equipment else "UNASSIGNED"
        extra = ""
        if row.medium:
            extra += f" | medium: {term_ref(vocab, row.medium)}"
        if row.substance:
            extra += f" | substance: {term_ref(vocab, row.substance)}"
        if row.point_type is not None or vocab.family == "brick":
            return (f"{row.id} | point \"{row.label}\" | type: {term_ref(vocab, row.point_type)} | kind: {row.point_kind} "
                    f"| unit: {term_ref(vocab, row.unit)} | equipment: {eq}")
        return (f"{row.id} | point \"{row.label}\" | kind: {row.point_kind} | measures: "
                f"{term_ref(vocab, row.quantity_kind)} | unit: {term_ref(vocab, row.unit)} | "
                f"equipment: {eq}" + (f" | sensor: {term_ref(vocab, row.sensor_type)}" if row.sensor_type else "") + extra)
    if isinstance(row, ConnectionRow):
        a = f"{row.from_equipment.id} (\"{row.from_equipment.label}\")" if row.from_equipment else "?"
        b = f"{row.to_equipment.id} (\"{row.to_equipment.label}\")" if row.to_equipment else "?"
        if row.from_point or row.to_point:
            a += f" at {row.from_point.id if row.from_point else '?'}"
            b += f" at {row.to_point.id if row.to_point else '?'}"
        return (f"{row.id} | connection \"{row.label}\" | from {a} to {b} | "
                f"medium: {term_ref(vocab, row.medium)} | type: {term_ref(vocab, row.type)}")
    if isinstance(row, ConnectionPointRow):
        eq = f"{row.equipment.id} (\"{row.equipment.label}\")" if row.equipment else "no equipment"
        extra = "".join(f" | {name}: {ref.id}" for name, ref in (
            ("paired with", row.paired_with), ("maps to", row.maps_to), ("mapped from", row.mapped_from)) if ref)
        return (f"{row.id} | connection point \"{row.label}\" | {row.direction} of {eq} | "
                f"medium: {term_ref(vocab, row.medium)} | connection: {row.connection.id if row.connection else 'none'}"
                + extra)
    return str(row)


class AgentTools:
    KINDS = ["equipment", "point_class", "location", "sensor", "connection", "process", "medium",
             "substance", "quantity_kind", "unit", "enumeration", "role", "class", "relation"]

    def __init__(self, project: Project, revision: str, guidance: SkillGuidance,
                 preview: ProjectGraph | None = None):
        self.project = project
        self.revision = revision
        self.vocab = project.vocab
        self.guidance = guidance
        self.preview = preview
        self.preview_view = project_view(preview, self.vocab) if preview is not None else None

    def _view(self):
        return self.preview_view if self.preview_view is not None else self.project.view(self.revision)

    def search_terms(self, query: str, kind: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        """Find ontology terms (classes, units, quantity kinds, media...) by text."""
        kinds = [kind] if kind in self.KINDS else None
        results = self.vocab.search(query, kinds, limit)
        return [{"term": curie(self.vocab, t.iri), "label": t.label, "kind": t.kind,
                 **({"symbol": t.symbol} if t.symbol else {}),
                 **({"about": t.comment[:120]} if t.comment else {})} for t in results]

    def search_many(self, queries: list[str], kind: str | None = None, limit: int = 6) -> list[Any]:
        """search_terms for several queries at once: each query's results under its own heading."""
        out: list[Any] = []
        for q in dict.fromkeys(str(q).strip() for q in queries[:8] if str(q).strip()):
            found = self.search_terms(q, kind, limit)
            out += [f"{q!r}:", *found] if found else [
                f"{q!r}: no match; try the words the term would be named by, a broader word, or browse_terms"]
        return out

    def browse_terms(self, term: str, limit: int = 40) -> list[str] | dict[str, Any]:
        """The terms directly below a term (its subclasses, or an enumeration's members), one per line."""
        from ..operations import expand_term

        iri = expand_term(self.vocab, term)
        if self.vocab.term(iri) is None:  # a name that names exactly one term is read as it
            named = self.vocab.named(term, {t.kind for t in self.vocab.terms.values()})
            iri = named[0] if len(named) == 1 else iri
        t = self.vocab.term(iri)
        if t is None:
            return {"error": f"{term} is not a known term; search_terms finds one to start from"}
        below = self.vocab.narrower(iri)
        if not below:
            return [f"Nothing is below {curie(self.vocab, iri)} - {t.label}."]
        lines = [f"Directly below {curie(self.vocab, iri)} - {t.label} ({len(below)}):"]
        for c in below[:limit]:
            ct, more = self.vocab.terms[c], len(self.vocab.narrower(c))
            lines.append(f"{curie(self.vocab, c)} - {ct.label}" + (" (abstract)" if ct.abstract else "")
                         + (f" [{more} below]" if more else "") + (f": {ct.comment[:80]}" if ct.comment and not c.endswith(ct.comment) else ""))
        if len(below) > limit:
            lines.append(f"...and {len(below) - limit} more; browse a narrower term or use search_terms")
        return lines

    def units_for(self, quantity_kind: str, limit: int = 25) -> list[dict[str, Any]]:
        from ..operations import expand_term

        qk = expand_term(self.vocab, quantity_kind)
        return [{"term": curie(self.vocab, t.iri), "label": t.label, "symbol": t.symbol}
                for t in self.vocab.units_for(qk)[:limit]]

    def describe_class(self, term: str) -> dict[str, Any]:
        """Parents and required properties (SHACL) of an equipment/sensor class."""
        from ..operations import expand_term

        iri = expand_term(self.vocab, term)
        if self.vocab.term(iri) is None:
            return {"error": f"{term} is not a known term"}
        d = self.vocab.describe_class(iri)
        return {
            "term": curie(self.vocab, iri), "label": d["label"], "about": d["comment"][:300],
            "parents": [curie(self.vocab, p) for p in d["parents"]
                        if not p.endswith(("Concept", "Resource", "Connectable"))],
            "requires": [{k: (curie(self.vocab, v) if isinstance(v, str) and "://" in v else v)
                          for k, v in c.items()} for c in d["constraints"]][:12],
        }

    def find_entities(self, query: str, limit: int = 25) -> list[str]:
        """Search the model's equipment/points/connections/connection points by name."""
        q = query.lower().strip()
        view = self._view()
        hits = [r for r in view.rows().values() if q in r.label.lower() or q in r.id]
        out = []
        for r in hits[:limit]:
            out.append(entity_line(self.vocab, r))
            if isinstance(r, EquipmentRow) and self.vocab.family == "s223":
                cps = [c.id for c in view.connection_points if c.equipment and c.equipment.id == r.id]
                out.append(f"  connection points of {r.id}: {', '.join(cps) if cps else 'none'}")
        return out or [f"(nothing in the model matches {query!r})"]

    def relations_for(self, entity_id: str) -> dict[str, Any]:
        """Relations the vocabulary's shapes allow for this entity, what they point to, and its current ones."""
        view = self._view()
        row = view.rows().get(entity_id)
        if row is None or row.kind == "relationship":  # type: ignore[attr-defined]
            return {"error": f"no entity {entity_id}"}
        pg = self.preview if self.preview is not None else self.project.graph(self.revision)
        from rdflib import URIRef
        from rdflib.namespace import RDF

        types = [str(t) for t in pg.model.objects(URIRef(row.iri), RDF.type)]  # type: ignore[attr-defined]
        allowed = [f"{curie(self.vocab, r['relation'])} -> {', '.join(curie(self.vocab, o) for o in r['objects']) or 'anything'}"
                   + (" (one value)" if r["max"] == 1 else "")
                   + (f" (also shown as {hint})" if (hint := typed_field(self.vocab, r["relation"])) else "")
                   for r in self.vocab.relations_for(types)]
        current = [entity_line(self.vocab, r) for r in view.relationships
                   if r.subject.id == entity_id or (r.object and r.object.id == entity_id)]
        return {"entity": entity_line(self.vocab, row), "allowed_relations": allowed, "current": current}

    def issues_for(self, entity_id: str, limit: int = 30) -> list[str] | dict[str, Any]:
        """The open issues on one entity, with what the repair engine suggests for each."""
        from .correction import issue_line

        row = self._view().rows().get(entity_id)
        if row is None:
            return {"error": f"no entity {entity_id}; find_entities finds its id"}
        found = [i for i in self.project.issues(self.revision) if i.resolution_state == "open"
                 and i.severity != "suggestion" and entity_id in i.affected_ids]
        note = ([" (these are the current model's issues; the pending draft is validated when proposed)"]
                if self.preview is not None else [])
        if not found:
            return [f"No open issues on {entity_line(self.vocab, row)}.", *note]
        repairs = self.project.repairs(self.revision)
        return [f"Open issues on {entity_line(self.vocab, row)} ({len(found)}):", *note,
                *(issue_line(i, repairs.get(i.id)) for i in found[:limit]),
                *([f"  (+{len(found) - limit} more)"] if len(found) > limit else [])]

    def trace(self, entity_id: str, direction: str = "downstream", depth: int = 4) -> list[str] | dict[str, Any]:
        """Follow connections from a piece of equipment, upstream or downstream (or both), up to
        ``depth`` hops: one line per connection, indented by hop."""
        view = self._view()
        rows = view.rows()
        start = rows.get(entity_id)
        if start is None:
            return {"error": f"no entity {entity_id}; find_entities finds its id"}
        direction = direction if direction in ("upstream", "downstream", "both") else "downstream"
        depth = max(1, min(int(depth or 4), 8))
        edges: dict[str, list[tuple[str, str, Any]]] = {}  # equipment -> (arrow, other end, connection)
        for c in view.connections:
            if not (c.from_equipment and c.to_equipment):
                continue
            a, b = c.from_equipment.id, c.to_equipment.id
            if direction in ("downstream", "both") or not c.directed:
                edges.setdefault(a, []).append(("->" if c.directed else "--", b, c))
            if direction in ("upstream", "both") or not c.directed:
                edges.setdefault(b, []).append(("<-" if c.directed else "--", a, c))

        def name(eid: str) -> str:
            r = rows.get(eid)
            return f"{r.label} [{eid}]" if r is not None else eid

        lines = [f"{'Upstream and downstream' if direction == 'both' else direction.capitalize()} of {name(entity_id)}:"]
        seen, frontier = {entity_id}, [entity_id]
        shown: set[str] = set()
        for hop in range(depth):
            nxt = []
            for eid in frontier:
                for arrow, other, c in edges.get(eid, []):
                    if c.id in shown:
                        continue
                    shown.add(c.id)
                    medium = f", {c.medium.label}" if c.medium else ""
                    lines.append(f"{'  ' * (hop + 1)}{name(eid)} {arrow} {name(other)} via {c.id}{medium}"
                                 + (" (seen above)" if other in seen else ""))
                    if other not in seen:
                        seen.add(other)
                        nxt.append(other)
            frontier = nxt
            if not frontier:
                break
        if len(lines) == 1:
            lines.append(f"  (no {direction} connections)")
        elif frontier and any(edges.get(e) for e in frontier):
            lines.append(f"  (continues past {depth} hops; trace from the last equipment to follow it)")
        return lines

    def read_guidance(self, topic: str) -> str:
        """Modeling guidance from the BuildingMOTIF skill for one topic."""
        return self.guidance.topic(topic)

    def search_sources(self, query: str, source: str | None = None) -> list[dict[str, Any]]:
        """Passages of the uploaded documents (manuals, datasheets, drawings) matching ``query``."""
        from ..retrieval import active
        from ..retrieval.evidence import search_passages
        indexer = active(self.project)
        results, _ = search_passages(self.project, query, indexer.embedder if indexer else None, source or None)
        return results

    def view_source(self, observation_id: str | None = None, source: str | None = None, page: int | None = None,
                    box: list[float] | None = None) -> tuple[dict[str, Any], bytes | None]:
        """An image of a drawing or page region: the region behind a passage, or a page (and box) of
        an uploaded PDF or image. Returns what was shown, and the PNG (None with an error)."""
        from ..documents import region_png
        from ..sources import SourceError
        viewable = [s for s in self.project.sources() if s.kind in ("pdf", "image")]
        if observation_id:
            body = self.project.store.get_body("observations", observation_id)
            if body is None:
                return {"error": f"no observation {observation_id}"}, None
            found = next((s for s in viewable if s.id == body["source_id"]), None)
            if found is None:
                return {"error": "that evidence is not from a PDF or image; use read_evidence"}, None
            location, content = body.get("location") or {}, body.get("content") or {}
            page = location.get("page") or page
            box = (content.get("box_pt") if found.kind == "pdf" else location.get("bbox")) or box
        else:
            if not source:
                return {"error": "give an observation_id, or a source (id or file name) and page"}, None
            found = next((s for s in viewable if source in (s.id, s.filename)), None) or next(
                (s for s in viewable if source.lower() in s.filename.lower()), None)
            if found is None:
                return {"error": f"no PDF or image {source!r}; viewable: "
                                 + (", ".join(s.filename for s in viewable) or "none")}, None
        if box is not None and (not isinstance(box, list) or len(box) != 4
                                or not all(isinstance(v, (int, float)) for v in box)):
            return {"error": "box must be [x, y, width, height]"}, None
        try:
            png, shown = region_png(self.project.source_file(found.id).read_bytes(), found.kind,
                                    page if found.kind == "pdf" else None, box)
        except SourceError as exc:
            return {"error": str(exc)}, None
        units = "PDF points" if found.kind == "pdf" else "pixels"
        where = found.filename + (f", page {page or 1}" if found.kind == "pdf" else "")
        return {"shown": where + (f", region {shown} ({units} from the top left)" if box else ", whole page"),
                "note": "The image is attached to this message. Read labels exactly; say so if unreadable."}, png

    def read_evidence(self, observation_id: str) -> dict[str, Any]:
        """The source observation (point-list row, diagram label...) behind an entity."""
        body = self.project.store.get_body("observations", observation_id)
        return body or {"error": f"no observation {observation_id}"}

    @staticmethod
    def catalog(family: str = "s223", search: bool = False, view: bool = False) -> str:
        kinds = (["equipment", "point_class", "location", "class", "relation", "unit", "quantity_kind"] if family == "brick"
                 else [k for k in AgentTools.KINDS if k != "point_class"])
        return (
            "search_terms(query | queries, kind?) - find ontology terms; give queries (a list) to search"
            " several things in one call; kind one of "
            + ", ".join(kinds)
            + "\nbrowse_terms(term) - the terms directly below a term (its kinds, or an enumeration's members),"
              " e.g. " + ("brick:Equipment, brick:Point, brick:Location" if family == "brick"
                         else "s223:Equipment, s223:Mix-Fluid (the media of pipes), watr:Process (WaTr's"
                              " treatment processes)")
            + "\nunits_for(quantity_kind) - list units valid for a quantity kind"
            + "\ndescribe_class(term) - parents and required properties of an equipment/sensor class"
            + ("\nfind_entities(query) - find equipment/points/connections in the model by name" if family == "brick"
               else "\nfind_entities(query) - find equipment/points/connections/connection points by name"
                    " (an equipment's name lists its connection points too)")
            + "\nrelations_for(entity_id) - relations the vocabulary allows for an entity, and its current ones"
            + "\nissues_for(entity_id) - the open issues on an entity, with the repair engine's suggestions"
            + "\ntrace(entity_id, direction?, depth?) - follow connections from equipment: direction downstream"
              " (default), upstream or both; depth in hops (default 4)"
            + "\nread_evidence(observation_id) - the source record behind an entity"
            + ("\nsearch_sources(query, source?) - records and passages of uploaded CSV point lists, manuals, datasheets,"
               " and drawings matching the query; source narrows to one file. Each passage has an observation_id"
               " to cite in the evidence of operations it supports" if search else "")
            + ("\nview_source(observation_id | source, page?, box?) - look at a drawing or page: the region"
               " behind a source passage or label, or a page of an uploaded PDF or image, with box"
               " [x, y, width, height] to zoom in (PDF points or image pixels from the top left)."
               " Use it when the text of a drawing is not enough, e.g. to follow lines and arrows" if view else "")
            + "\nread_guidance(topic) - modeling guidance; topics: " + ", ".join(FAMILY_TOPICS[family])
        )
