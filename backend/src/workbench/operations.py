"""Domain operations: the only way the model graph changes.

Direct cell edits, agent proposals, and (later) extraction all produce these typed
operations. ``resolve`` checks their structure against the current revision and the
vocabulary and replaces ``new:*`` placeholders with minted ids; ``apply`` compiles them
into 223P triples on a copy of the graph. A resolved operation list applies
deterministically, so the graph change shown in a proposal preview is exactly the change
made when it is applied.

Operations speak domain terms (equipment, point, connection, unit, ...) and compile per
model family: Brick (brick.py) or 223P/WaTr (below). The 223P patterns follow the
BuildingMOTIF skill's 223P/WaTr references:
connection points with media joined by a Connection via ``s223:cnx`` (paired with
``s223:pairedConnectionPoint``, mapped to a container's with ``s223:mapsTo``); a point is a
Property observed by a single-property Sensor at an observation location; actuatable
properties are linked with ``s223:actuatedByProperty``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_serializer
from rdflib import Literal as RDFLiteral
from rdflib import URIRef
from rdflib.namespace import RDF, RDFS

from .graph import ID_PREFIX, WB, ProjectGraph, id_pattern, new_id
from .projection import (
    ACTUATABLE_KINDS,
    OBSERVABLE_KINDS,
    POINT_KINDS,
    PORT_CLASSES,
    Classifier,
    connection_ends,
    entity_iri,
    entity_kind,
    entity_properties,
    owner_of_port,
    paired_port,
    point_owner,
    project as project_view,
    port_connections,
    port_direction,
    port_id,
    port_iri,
    port_label,
    property_node,
    sensors_of,
)
from .relations import expand, relationship_id, relationship_key
from .relations import find as find_relationship
from .vocabulary import BRICK, CLASS_KINDS, QUDT, S223, Vocabulary, expand_term

PLACEHOLDER = "new:"


class _Op(BaseModel):
    """Unset fields mean "leave unchanged" and explicit nulls mean "clear", so an operation
    serializes only the fields that were set; otherwise a stored proposal would reload
    with every omitted field turned into a clear."""

    model_config = ConfigDict(extra="forbid")
    evidence: list[str] | None = Field(None, description="Source observation ids supporting this change")

    @model_serializer(mode="wrap")
    def _only_set_fields(self, handler):
        data = handler(self)
        return {k: v for k, v in data.items() if k == "op" or k in self.model_fields_set}

    def provided(self) -> set[str]:
        return set(self.model_fields_set) - {"op", "id", "evidence"}


class CreateEquipment(_Op):
    op: Literal["create_equipment"] = "create_equipment"
    id: str | None = Field(None, description="Omit, or 'new:<name>' to reference it from later operations")
    label: str
    type: str = Field(description="Equipment class IRI (or prefixed name)")
    process: str | None = Field(None, description="Treatment process IRI (watr:Process-*)")
    contained_in: str | None = Field(None, description="Id of containing equipment")
    location: str | None = Field(None, description="Id of the space the equipment is in")
    evidence: list[str] | None = Field(None, description="Source observation ids")


class UpdateEquipment(_Op):
    op: Literal["update_equipment"] = "update_equipment"
    id: str
    label: str | None = None
    type: str | None = None
    process: str | None = None
    contained_in: str | None = None
    location: str | None = None


class DeleteEquipment(_Op):
    op: Literal["delete_equipment"] = "delete_equipment"
    id: str


class CreatePoint(_Op):
    op: Literal["create_point"] = "create_point"
    id: str | None = None
    label: str
    point_kind: Literal["measurement", "setpoint", "status", "command", "alarm", "parameter"] = "measurement"
    point_type: str | None = Field(None, description="Brick point class (Brick projects only)")
    quantity_kind: str | None = None
    unit: str | None = None
    equipment: str | None = Field(None, description="Id of the equipment the point belongs to")
    medium: str | None = None
    substance: str | None = None
    sensor_type: str | None = Field(None, description="Sensor class IRI for measurements/status")
    enumeration_kind: str | None = None
    evidence: list[str] | None = Field(None, description="Source observation ids")


class UpdatePoint(_Op):
    op: Literal["update_point"] = "update_point"
    id: str
    label: str | None = None
    point_kind: Literal["measurement", "setpoint", "status", "command", "alarm", "parameter"] | None = None
    point_type: str | None = None
    quantity_kind: str | None = None
    unit: str | None = None
    equipment: str | None = None
    medium: str | None = None
    substance: str | None = None
    sensor_type: str | None = None
    enumeration_kind: str | None = None


class DeletePoint(_Op):
    op: Literal["delete_point"] = "delete_point"
    id: str


class CreateConnection(_Op):
    op: Literal["create_connection"] = "create_connection"
    id: str | None = None
    label: str | None = None
    from_equipment: str | None = Field(None, description="Upstream equipment id (or give from_point)")
    to_equipment: str | None = Field(None, description="Downstream equipment id (or give to_point)")
    from_point: str | None = Field(None, description="Existing outlet connection point to join (223P/WaTr)")
    to_point: str | None = Field(None, description="Existing inlet connection point to join (223P/WaTr)")
    medium: str | None = Field(None, description="Medium IRI, e.g. s223:Fluid-Water (223P/WaTr: required unless a point gives it)")
    type: str | None = Field(None, description="Connection class IRI; default s223:Pipe")
    evidence: list[str] | None = None


class UpdateConnection(_Op):
    op: Literal["update_connection"] = "update_connection"
    id: str
    label: str | None = None
    from_equipment: str | None = None
    to_equipment: str | None = None
    from_point: str | None = None
    to_point: str | None = None
    medium: str | None = None
    type: str | None = None


class DeleteConnection(_Op):
    op: Literal["delete_connection"] = "delete_connection"
    id: str


class CreateSpace(_Op):
    op: Literal["create_space"] = "create_space"
    id: str | None = Field(None, description="Omit, or 'new:<name>' to reference it from later operations")
    label: str
    type: str = Field(description="Space class IRI (or prefixed name), e.g. rec:Room or s223:PhysicalSpace")
    part_of: str | None = Field(None, description="Id of the space this one is part of")
    evidence: list[str] | None = None


class UpdateSpace(_Op):
    op: Literal["update_space"] = "update_space"
    id: str
    label: str | None = None
    type: str | None = None
    part_of: str | None = None


class DeleteSpace(_Op):
    op: Literal["delete_space"] = "delete_space"
    id: str


class CreateEntity(_Op):
    op: Literal["create_entity"] = "create_entity"
    id: str | None = Field(None, description="Omit, or 'new:<name>' to reference it from later operations")
    label: str
    type: str = Field(description="Any ontology class without its own editor, e.g. rec:Wall, s223:Zone")
    evidence: list[str] | None = None


class UpdateEntity(_Op):
    op: Literal["update_entity"] = "update_entity"
    id: str
    label: str | None = None
    type: str | None = None


class DeleteEntity(_Op):
    op: Literal["delete_entity"] = "delete_entity"
    id: str


class AddType(_Op):
    op: Literal["add_type"] = "add_type"
    id: str = Field(description="Id of the entity (any kind)")
    type: str = Field(description="An extra class for it to be an instance of, besides its current ones")


class SetProperty(_Op):
    op: Literal["set_property"] = "set_property"
    id: str = Field(description="Id of the entity (any kind)")
    property: str = Field(description="A Brick entity property, e.g. brick:area, brick:tilt, brick:yearBuilt")
    value: str | int | float | bool
    unit: str | None = Field(None, description="A unit, e.g. unit:FT2; implied when the property allows only one")
    evidence: list[str] | None = None


class RemoveProperty(_Op):
    op: Literal["remove_property"] = "remove_property"
    id: str = Field(description="Id of the entity (any kind)")
    property: str = Field(description="The entity property to remove")


class SetLock(_Op):
    """Mark fields as set by a person (so automatic fixes leave them alone), or release them.
    Not offered to the assistant."""

    op: Literal["set_lock"] = "set_lock"
    id: str = Field(description="Id of any row: an entity or a relationship")
    locked: bool
    fields: list[str] | None = Field(None, description="Fields to lock or unlock; omit for all of the row's")


class RemoveType(_Op):
    op: Literal["remove_type"] = "remove_type"
    id: str = Field(description="Id of the entity (any kind)")
    type: str = Field(description="One of its classes to drop; it must keep at least one")


class Relate(_Op):
    op: Literal["relate"] = "relate"
    subject: str = Field(description="Id of the entity the relation starts from (any kind)")
    relation: str = Field(description="A relation of the loaded ontologies, e.g. s223:hasDomainSpace, "
                                      "or a virtual relation (virtual:...)")
    object: str = Field(description="Id of the related entity, or a vocabulary term (e.g. s223:Domain-HVAC)")


class Unrelate(_Op):
    op: Literal["unrelate"] = "unrelate"
    id: str = Field(description="Relationship id (rl-...)")


Direction = Literal["inlet", "outlet", "bidirectional"]


class CreateConnectionPoint(_Op):
    op: Literal["create_connection_point"] = "create_connection_point"
    id: str | None = Field(None, description="Omit, or 'new:<name>' to reference it from later operations")
    label: str | None = None
    equipment: str = Field(description="Id of the equipment the connection point belongs to")
    direction: Direction
    medium: str = Field(description="Medium IRI, e.g. s223:Fluid-Air")
    paired_with: str | None = Field(None, description="Id of this equipment's connection point on the same flow path")
    maps_to: str | None = Field(None, description="Id of the containing equipment's connection point this one is")
    evidence: list[str] | None = None


class UpdateConnectionPoint(_Op):
    op: Literal["update_connection_point"] = "update_connection_point"
    id: str
    label: str | None = None
    equipment: str | None = None
    direction: Direction | None = None
    medium: str | None = None
    paired_with: str | None = None
    maps_to: str | None = None


class DeleteConnectionPoint(_Op):
    op: Literal["delete_connection_point"] = "delete_connection_point"
    id: str


Operation = Annotated[
    Union[
        CreateEquipment, UpdateEquipment, DeleteEquipment,
        CreatePoint, UpdatePoint, DeletePoint,
        CreateConnection, UpdateConnection, DeleteConnection,
        CreateConnectionPoint, UpdateConnectionPoint, DeleteConnectionPoint,
        CreateSpace, UpdateSpace, DeleteSpace,
        CreateEntity, UpdateEntity, DeleteEntity, AddType, RemoveType, SetProperty, RemoveProperty, SetLock, Relate, Unrelate,
    ],
    Field(discriminator="op"),
]
OperationList = TypeAdapter(list[Operation])

# Field names a person can lock by setting/confirming them.
LOCKABLE_FIELDS = {
    "equipment": {"label", "type", "process", "contained_in", "location"},
    "space": {"label", "type", "part_of"},
    "entity": {"label", "type"},
    "point": {"label", "point_kind", "point_type", "quantity_kind", "unit", "equipment", "medium",
              "substance", "sensor_type", "enumeration_kind"},
    "connection": {"label", "from_equipment", "to_equipment", "from_point", "to_point", "medium", "type"},
    "connection_point": {"label", "equipment", "direction", "medium", "paired_with", "maps_to"},
    "relationship": set(),  # only lockable as a whole, by set_lock
}
for _kind, _fields in LOCKABLE_FIELDS.items():
    if _kind != "relationship":
        _fields.add("properties")  # entity properties (Brick) can be set on any entity

def lockable_fields(row_kind: str) -> set[str]:
    """What can be locked on a row: its fields, or for a relationship the row as a whole."""
    return {"relationship"} if row_kind == "relationship" else LOCKABLE_FIELDS.get(row_kind, set())


TERM_FIELDS = {
    "type": None,  # depends on entity kind
    "process": "process",
    "quantity_kind": "quantity_kind",
    "unit": "unit",
    "medium": "medium",
    "substance": "substance",
    "sensor_type": "sensor",
    "enumeration_kind": "enumeration",
    "point_type": "point_class",
    "property": "entity_property",
}

# Fields that exist in each model family; anything else is rejected with an explanation.
FAMILY_FIELDS = {
    "brick": {
        "equipment": {"label", "type", "contained_in", "location", "evidence"},
        "space": {"label", "type", "part_of", "evidence"},
        "entity": {"label", "type", "property", "value", "unit", "evidence"},
        "relationship": {"subject", "relation", "object", "evidence"},
        "point": {"label", "point_kind", "point_type", "unit", "equipment", "evidence"},
        "connection": {"label", "from_equipment", "to_equipment", "evidence"},
    },
    "s223": {
        "equipment": {"label", "type", "process", "contained_in", "location", "evidence"},
        "space": {"label", "type", "part_of", "evidence"},
        "entity": {"label", "type", "evidence"},
        "relationship": {"subject", "relation", "object", "evidence"},
        "point": {"label", "point_kind", "quantity_kind", "unit", "equipment", "medium", "substance",
                  "sensor_type", "enumeration_kind", "evidence"},
        "connection": {"label", "from_equipment", "to_equipment", "from_point", "to_point", "medium", "type",
                       "evidence"},
        "connection_point": {"label", "equipment", "direction", "medium", "paired_with", "maps_to", "evidence"},
    },
}
FAMILY_NAMES = {"brick": "Brick", "s223": "223P/WaTr"}


def allowed_fields(vocab: Vocabulary) -> dict[str, set[str]]:
    """The fields ``resolve`` accepts per entity kind in this vocabulary: FAMILY_FIELDS, less
    treatment processes in 223P without WaTr."""
    allowed = FAMILY_FIELDS[vocab.family]
    if vocab.family == "s223" and not vocab.namespaces.get("watr"):
        allowed = {**allowed, "equipment": allowed["equipment"] - {"process"}}
    return allowed
REF_FIELDS = {"contained_in": "equipment", "equipment": "equipment",
              "from_equipment": "equipment", "to_equipment": "equipment",
              "from_point": "connection_point", "to_point": "connection_point",
              "paired_with": "connection_point", "maps_to": "connection_point",
              "location": "space", "part_of": "space"}


class OperationError(Exception):
    """Malformed operations: they cannot be applied at all."""

    def __init__(self, problems: list[str], unknown_terms: list[tuple[str, str, str | None]] | None = None,
                 unknown_entities: list[tuple[str, str]] | None = None,
                 positions: list[int | None] | None = None, messages: list[str] | None = None):
        super().__init__("; ".join(problems))
        self.problems = problems
        # (field, value as written, expected term kind) for terms not in the vocabulary
        self.unknown_terms = unknown_terms or []
        self.unknown_entities = unknown_entities or []  # (id as written, expected entity kind)
        # Per problem: the operation it is about (from 0, as numbered in the message; None for the
        # change as a whole, or a saved operation), and the message without the operation prefix.
        self.positions: list[int | None] = positions if positions is not None else [None] * len(problems)
        self.messages: list[str] = messages if messages is not None else list(problems)

    @property
    def failed(self) -> set[int] | None:
        """The operations these problems are about; None when one concerns the change as a whole."""
        if not self.positions or any(p is None for p in self.positions):
            return None
        return {p for p in self.positions if p is not None}

    @classmethod
    def at(cls, found: list[tuple[int, str, str]]) -> OperationError:
        """Problems with operations: (position from 0, operation name, message) each."""
        return cls([f"operation {n + 1} ({op}): {msg}" for n, op, msg in found],
                   positions=[n for n, _, _ in found], messages=[msg for _, _, msg in found])

    def written_as(self, minted: dict[str, tuple[str, int]]) -> OperationError:
        """The same problems, naming entities created by these operations as they were written.

        Ids minted for ``new:*`` placeholders are new on every attempt and appear nowhere in
        what the model wrote, so a message naming one cannot be acted on.
        """
        if not minted:
            return self
        pattern = re.compile(r"'?\b(" + "|".join(map(re.escape, minted)) + r")\b'?")

        def written(m: re.Match) -> str:
            placeholder, position = minted[m.group(1)]
            return f"{placeholder!r} (created by operation {position})"

        problems = [pattern.sub(written, problem) for problem in self.problems]
        messages = [pattern.sub(written, message) for message in self.messages]
        unknown = [(minted[eid][0] if eid in minted else eid, kind) for eid, kind in self.unknown_entities]
        error = OperationError(problems, self.unknown_terms, unknown, self.positions, messages)
        error.__cause__ = self.__cause__
        return error


class Resolved(list):
    """Resolved operations, plus where each minted id came from: ``{id: (placeholder, position)}``,
    and how terms written by name were read (``readings``, for the proposal's notes)."""

    def __init__(self, ops: list, minted: dict[str, tuple[str, int]], readings: list[str] | None = None):
        super().__init__(ops)
        self.minted = minted
        self.readings = readings or []


def creation_order(ops: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    """The same operations, each after the create operations whose ``new:*`` ids or labels it
    refers to; otherwise as written. Writing a reference before the entity's create is an ordering slip, not a different
    change. (Dependencies that form a cycle stay as written and are reported.)"""
    def names(o: dict) -> set[str]:  # how later operations may refer to what this one creates
        if not str(o.get("op", "")).startswith("create_"):
            return set()
        found = {str(o["id"])} if str(o.get("id") or "").startswith(PLACEHOLDER) else set()
        return found | ({"label:" + str(o["label"]).strip().casefold()} if o.get("label") else set())

    gives = [names(o) for _, o in ops]
    created = set().union(*gives) if ops else set()
    fields = {*REF_FIELDS, "subject", "object"}

    def needs(n: int) -> set[str]:
        o = ops[n][1]
        refs = {str(v) for k, v in o.items() if isinstance(v, str) and (
            k in fields or (k == "id" and not str(o.get("op", "")).startswith("create_")))}
        return ({r for r in refs if r in created}
                | {"label:" + r.strip().casefold() for r in refs if "label:" + r.strip().casefold() in created}) - gives[n]

    wants = [needs(n) for n in range(len(ops))]
    done: set[str] = set()
    pending, out = list(range(len(ops))), []
    while pending:
        ready = next((k for k, n in enumerate(pending) if wants[n] <= done), None)
        if ready is None:
            return out + [ops[n] for n in pending]
        n = pending.pop(ready)
        out.append(ops[n])
        done |= gives[n]
    return out


@dataclass
class ApplyResult:
    # entity id -> set of fields changed (or {"created"} / {"deleted"})
    changes: dict[str, set[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def touch(self, eid: str, *fields: str) -> None:
        self.changes.setdefault(eid, set()).update(fields)


# Operations that take any entity, whatever its kind.
GENERIC_ENTITY_OPS = {"add_type", "remove_type", "set_property", "remove_property", "set_lock"}
PROPERTY_OPS = {"set_property", "remove_property"}  # Brick only


def kind_of_op_name(name: str) -> str:
    if name in ("relate", "unrelate"):
        return "relationship"
    if name in GENERIC_ENTITY_OPS:
        return "entity"
    return name.split("_", 1)[1]  # create_connection_point -> connection_point


def entity_kind_of_op(op) -> str:
    return kind_of_op_name(op.op)


# The row kind a node of a catalogued class kind projects as (create_entity takes any of them).
ROW_KIND_OF_TERM = {"equipment": "equipment", "location": "space", "point_class": "point", "property": "point",
                    "connection": "connection", "port": "connection_point", "class": "entity"}


def property_literal(spec: dict, value) -> RDFLiteral:
    """An entity property's value as a typed literal, per its value shape: the datatype it names,
    a number where it takes any numeric type, else as given. Raises ValueError for a value that
    cannot be that type."""
    if isinstance(value, bool):
        return RDFLiteral(value)
    datatype = spec.get("datatype")
    if datatype:
        lit = RDFLiteral(str(value), datatype=URIRef(datatype))
        if lit.value is None:
            raise ValueError(f"{value!r} is not a valid {datatype.rsplit('#', 1)[-1]}")
        return lit
    if spec.get("numeric") or isinstance(value, (int, float)):
        if isinstance(value, (int, float)):
            return RDFLiteral(value)
        try:
            return RDFLiteral(int(value)) if str(value).strip().lstrip("+-").isdigit() else RDFLiteral(float(value))
        except ValueError:
            raise ValueError(f"{value!r} is not a number") from None
    return RDFLiteral(str(value))


def resolve(pg: ProjectGraph, vocab: Vocabulary, ops: list, first: int = 0) -> Resolved:
    """Check structure; mint ids for new entities. Returns new, fully resolved operations.

    Virtual relations are expanded first (relations.expand), so the result holds only
    operations on stored facts. Raises OperationError listing every problem found. Operations
    before ``first`` are saved ones (a pending proposal's): messages number the rest from 1 and
    call those "saved operation N".
    """
    names = [o.op for o in ops]
    expanded, expand_problems = expand(pg, vocab, [o.model_dump() for o in ops])
    expanded = creation_order(expanded)
    origin = [i for i, _ in expanded]  # positions as written, for messages
    ops = OperationList.validate_python([o for _, o in expanded])
    problems: list[str] = []
    positions: list[int | None] = []
    messages: list[str] = []

    def numbered(pos: int) -> str:
        return f"operation {pos + 1 - first}" if pos >= first else f"saved operation {pos + 1}"

    def add(pos: int, where: str, message: str) -> None:
        problems.append(f"{where}: {message}")
        positions.append(pos - first if pos >= first else None)
        messages.append(message)

    for pos, message in expand_problems:
        add(pos, f"{numbered(pos)} ({names[pos]})", message)
    unknown_terms: list[tuple[str, str, str | None]] = []
    unknown_entities: list[tuple[str, str]] = []
    placeholders: dict[str, str] = {}
    minted: dict[str, tuple[str, int]] = {}  # minted id -> (placeholder, operation number in messages)
    readings: list[str] = []  # terms written by name, and what they were read as
    created: dict[str, str] = {}  # id -> kind, for entities created earlier in the list
    reserved_ids = {op.id for op in ops if op.op.startswith('create_')
                    and op.id and not op.id.startswith(PLACEHOLDER)}
    created_relationships: set[str] = set()
    deleted: set[str] = set()
    out = []
    allowed = FAMILY_FIELDS[vocab.family]

    def exists(eid: str, kind: str) -> bool:
        if eid in deleted:
            return False
        if kind == "entity":  # the generic operations take any node (not relationships, not Brick feeds edges)
            if eid in created:
                return created[eid] != "relationship"
            n = entity_iri(pg, eid)
            return n is not None and (n, None, None) in pg.model and entity_kind(pg, vocab, eid) not in (None, "relationship")
        if eid in created:
            return created[eid] == kind
        return entity_kind(pg, vocab, eid) == kind

    def kind_now(eid: str) -> str | None:
        if eid in deleted:
            return None
        return created.get(eid) or entity_kind(pg, vocab, eid)

    def wrong_kind(eid: str, expected: str, op_kind: str, verb: str | None = None) -> str | None:
        """What ``eid`` is instead: "a space, not an equipment; …", with the fields or operation
        that take a space; None when it is of the expected kind (or nothing)."""
        actual = kind_now(eid)
        if actual is None or actual == "relationship" or actual == expected:
            return None
        def name(k: str) -> str:
            text = k.replace("_", " ")
            return ("an " if text[0] in "aeiou" else "a ") + text
        hint = ""
        if verb:  # update_/delete_ on the wrong kind of row
            hint = f"; use {verb}_{actual if actual in allowed else 'entity'}"
        else:
            fitting = [f for f, k in REF_FIELDS.items() if k == actual and f in allowed.get(op_kind, ())]
            if fitting:
                hint = f"; to refer to {name(actual)}, use {' or '.join(fitting)}"
            elif "relationship" in allowed:
                hint = "; to link them through another relation, use relate"
        return f"{name(actual)}, not {name(expected)}{hint}"

    created_labels: dict[str, list[str]] = {}  # label (ignoring case) -> ids created or renamed above with it
    renamed: dict[str, str] = {}  # id -> the label (ignoring case) an update above gave it
    ids_like = re.compile(f"^{id_pattern(*ID_PREFIX)}$")

    model_labels: dict[str, list[str]] | None = None  # label (ignoring case) -> ids, built on first use

    def labelled(text: str) -> list[tuple[str, str | None]]:
        """(id, kind) of entities labelled ``text`` (ignoring case) at this point: in the model, or
        created or renamed above (a renamed entity no longer goes by its old label)."""
        nonlocal model_labels
        if model_labels is None:
            model_labels = {}
            for node, label in pg.model.subject_objects(RDFS.label):
                if eid := pg.id_of(node):  # type: ignore[arg-type]
                    model_labels.setdefault(str(label).strip().casefold(), []).append(eid)
        want = text.strip().casefold()
        ids = [e for e in [*created_labels.get(want, []), *model_labels.get(want, [])]
               if e not in deleted and renamed.get(e, want) == want]
        return [(eid, kind_now(eid)) for eid in dict.fromkeys(ids)]

    def fits(kind: str | None, target: str) -> bool:
        return kind == target or (target == "entity" and kind not in (None, "relationship"))

    def by_label(ref: str, target: str) -> str | None:
        """The one entity of the expected kind labelled ``ref`` (ignoring case), if exactly one is:
        a label names what it names. Several, or none, stay a problem to report."""
        if ref.startswith(PLACEHOLDER) or ids_like.match(ref):
            return None
        found = [eid for eid, kind in labelled(ref) if fits(kind, target)]
        return found[0] if len(found) == 1 else None

    def missing(ref: str, target: str, fname: str | None, op_kind: str) -> str | None:
        """What to do about a reference that names nothing, in the terms it was written in; None
        when it looks like an id (nearby ids are suggested separately)."""
        name, leave = target.replace("_", " "), f", or leave {fname} out" if fname else ""
        create = f"create_{target}" if target in allowed else "create_entity"
        if ref.startswith(PLACEHOLDER):
            return (f"no operation creates {ref!r}; give the {create} for it \"id\": \"{ref}\", before this "
                    f"operation{leave}")
        if ids_like.match(ref):
            return None
        matches = labelled(ref)
        if len(several := [eid for eid, kind in matches if fits(kind, target)]) > 1:
            return (f"{ref!r} is the label of {len(several)} {name} entities ({', '.join(map(repr, sorted(several)))}); "
                    "use the id of the one you mean")
        if matches:
            eid, _ = matches[0]
            what = wrong_kind(eid, target, op_kind)
            return f"{ref!r} is the label of {eid!r}" + (f", which is {what}" if what else "")
        return (f"nothing has the id or label {ref!r}; to add a new {name}, create it first ({create} with "
                f"\"id\": \"new:…\") and use that id, or refer to one another operation creates by the "
                f"\"new:…\" id it gives it{leave}")

    def named_term(written: str, kinds: set[str]) -> tuple[str, bool]:
        """(the term ``written`` names, whether it was read by name): as an IRI or prefixed name,
        else by the exact name of the one term of these kinds it names (``vocab.named``)."""
        iri = expand_term(vocab, written)
        if vocab.term(iri) is not None or not kinds:
            return iri, False
        named = vocab.named(written, kinds)
        return (named[0], True) if len(named) == 1 else (iri, False)

    def read_term(written: str, kinds: set[str], where: str, subject: str | None, fname: str) -> str:
        """``named_term``, noting a term read by name for the reviewer."""
        iri, by_name = named_term(written, kinds)
        if by_name:
            t = vocab.terms[iri]
            readings.append(f"{subject or where}: {fname} {written!r} was read as {vocab.curie(t.iri)} "
                            f"({t.label}{', ' + t.symbol if t.symbol else ''})")
        return iri

    creator: dict[str, int] = {}  # placeholder -> the (first) operation creating it
    for n, o in enumerate(ops):
        if o.op.startswith("create_") and (o.id or "").startswith(PLACEHOLDER):
            creator.setdefault(o.id, n)  # type: ignore[arg-type]

    def created_later(ref: str, i: int) -> bool:
        return creator.get(ref, -1) > i

    def report(message: str) -> None:  # a problem with the operation being resolved
        add(origin[current], where, message)

    current, where = 0, ""

    for i, op in enumerate(ops):
        current, where = i, f"{numbered(origin[i])} ({op.op})"
        data = op.model_dump(exclude_unset=True)
        data["op"] = op.op
        kind = entity_kind_of_op(op)
        if op.op == "set_lock":  # any row, whatever its family: only the fields must be lockable
            eid = placeholders.get(data["id"], data["id"])
            data["id"] = eid
            row_kind = created.get(eid) or (None if eid in deleted else entity_kind(pg, vocab, eid))
            if row_kind is None:
                report(f"no row with id {eid!r}")
                unknown_entities.append((eid, "entity"))
                continue
            bad = sorted(set(data.get("fields") or []) - lockable_fields(row_kind))
            if bad:
                report(f"{', '.join(bad)} cannot be locked on a {row_kind.replace('_', ' ')} "
                                f"(lockable: {', '.join(sorted(lockable_fields(row_kind)))})")
                continue
            out.append(type(op).model_validate(data))
            continue
        if kind not in allowed:
            report(f"{kind.replace('_', ' ')}s do not exist in {FAMILY_NAMES[vocab.family]} models")
            continue
        extra = sorted(set(data) - {"op", "id"} - allowed[kind])
        if extra:
            report(f"{', '.join(extra)} do(es) not apply to {kind}s in "
                            f"{FAMILY_NAMES[vocab.family]} models")
            continue
        if vocab.family == "s223":
            if data.get("point_kind") in ("alarm", "parameter"):
                report(f"point_kind {data['point_kind']!r} is only available in Brick models")
                continue
            if op.op == "create_connection" and not (data.get("medium") or data.get("from_point")
                                                     or data.get("to_point")):
                report("medium is required (what the pipe or duct carries)")
                continue
        if op.op == "create_connection" and not (data.get("from_equipment") or data.get("from_point")):
            report("give from_equipment" + (" or from_point" if vocab.family == "s223" else ""))
            continue
        if op.op == "create_connection" and not (data.get("to_equipment") or data.get("to_point")):
            report("give to_equipment" + (" or to_point" if vocab.family == "s223" else ""))
            continue
        if kind == "relationship":
            if op.op == "unrelate":
                if data["id"] in deleted or (data["id"] not in created_relationships
                                             and entity_kind(pg, vocab, data["id"]) != "relationship"):
                    report(f"no relationship with id {data['id']!r}")
                    continue
                deleted.add(data["id"])
                out.append(type(op).model_validate(data))
                continue
            subj = placeholders.get(data["subject"], data["subject"])
            skind = created.get(subj) or (None if subj in deleted else entity_kind(pg, vocab, subj))
            if skind is None and (named := by_label(subj, "entity")):
                subj, skind = named, kind_now(named)
            if skind in (None, "relationship"):
                hint = missing(subj, "entity", None, kind) if skind is None else None
                report(f"subject {subj!r} is not an entity in the model" + (f": {hint}" if hint else ""))
                continue
            rel = read_term(data["relation"], {"relation"}, where, None, "relation")
            t = vocab.term(rel)
            if t is None or t.kind != "relation":
                report(f"{data['relation']!r} is not a relation in the loaded vocabulary")
                unknown_terms.append(("relation", rel, "relation"))
                continue
            obj = placeholders.get(data["object"], data["object"])
            okind = created.get(obj) or (None if obj in deleted else entity_kind(pg, vocab, obj))
            if okind is None and vocab.term(expand_term(vocab, obj)) is None and (named := by_label(obj, "entity")):
                obj, okind = named, kind_now(named)
            if okind is None or okind == "relationship":
                term = expand_term(vocab, obj)
                if vocab.term(term) is None:
                    report(f"object {obj!r} is neither an entity id nor a vocabulary term")
                    continue
                obj = term
            data.update(subject=subj, relation=rel, object=obj)
            # A reply can remove a relation introduced earlier by its saved draft.
            subject_iri = pg.iri(subj) or pg.ns[subj]
            object_iri = URIRef(obj) if ":" in obj else (pg.iri(obj) or pg.ns[obj])
            rid = relationship_id(relationship_key(vocab, subject_iri, URIRef(rel), object_iri))
            created_relationships.add(rid)
            deleted.discard(rid)
            out.append(type(op).model_validate(data))
            continue
        if vocab.family == "s223" and "process" in data and not vocab.namespaces.get("watr"):
            report("treatment processes are only available in WaTr models")
            continue

        if op.op.startswith("create_"):
            raw = data.get("id")
            if raw and raw.startswith(PLACEHOLDER) and raw in placeholders:
                report(f"placeholder {raw!r} is already defined by an earlier create operation")
                continue
            if raw and not raw.startswith(PLACEHOLDER):
                if pg.iri(raw) is not None or raw in created or entity_kind(pg, vocab, raw) is not None:
                    report(f"id {raw!r} already exists")
                    continue
                eid = raw
            else:
                for _ in range(100):
                    eid = new_id(kind)
                    if eid not in created and eid not in reserved_ids and pg.iri(eid) is None:
                        break
                else:
                    report('could not allocate a unique entity id')
                    continue
                if raw:
                    placeholders[raw] = eid
                    minted[eid] = (raw, origin[i] + 1 - first)
            data["id"] = eid
            if data.get("label"):
                created_labels.setdefault(str(data["label"]).strip().casefold(), []).append(eid)
            # create_entity takes any class; later operations treat the node as what its class makes it
            if kind == "entity":
                type_iri, _ = named_term(data.get("type") or "", set(CLASS_KINDS))
                created[eid] = ROW_KIND_OF_TERM.get(vocab.kind_of(type_iri) or "", "entity")
            else:
                created[eid] = kind
        else:
            eid = placeholders.get(data["id"], data["id"])
            if not exists(eid, kind) and (named := by_label(eid, kind)):
                eid = named
            data["id"] = eid
            if not exists(eid, kind):
                if kind != "entity" and (mismatch := wrong_kind(eid, kind, kind, op.op.split("_", 1)[0])):
                    report(f"{eid!r} is {mismatch}")
                elif hint := missing(eid, kind, None, kind):
                    report(f"id {eid!r} names no {kind.replace('_', ' ')}: {hint}")
                else:
                    report(f"no {kind} with id {eid!r}")
                    unknown_entities.append((eid, kind))
                continue

        for fname, target_kind in REF_FIELDS.items():
            if fname in data and data[fname] is not None:
                ref = placeholders.get(data[fname], data[fname])
                if not exists(ref, target_kind) and not created_later(ref, i) and (named := by_label(ref, target_kind)):
                    ref = named
                data[fname] = ref
                if created_later(ref, i):
                    report(f"{fname} refers to {ref!r}, which a later operation creates; "
                                    "create it first, or set this in an update after both exist")
                elif not exists(ref, target_kind):
                    if mismatch := wrong_kind(ref, target_kind, kind):
                        report(f"{fname} refers to {target_kind.replace('_', ' ')}, but {ref!r} is {mismatch}")
                    elif hint := missing(ref, target_kind, fname, kind):
                        report(f"{fname} refers to {ref!r}, but {hint}")
                    else:
                        report(f"{fname} refers to unknown {target_kind.replace('_', ' ')} {ref!r}")
                        unknown_entities.append((ref, target_kind))
                elif ref == eid:
                    report(f"{fname} cannot refer to the entity itself")

        for fname, term_kind in TERM_FIELDS.items():
            if fname in data and data[fname] is not None:
                expected = term_kind or {"equipment": "equipment", "connection": "connection", "space": "location",
                                         "entity": "class"}.get(kind)
                kinds = set(CLASS_KINDS) if kind == "entity" and fname == "type" else {expected} if expected else set()
                iri = read_term(str(data[fname]), kinds, where, data.get("label"), fname)
                data[fname] = iri
                t = vocab.term(iri)
                if t is None:
                    report(f"{fname} {iri!r} is not a term in the loaded vocabulary")
                    unknown_terms.append((fname, iri, expected))
                elif expected and t.kind != expected and not (kind == "entity" and t.kind in CLASS_KINDS):
                    generic = t.kind in CLASS_KINDS
                    report(f"{fname} {vocab.curie(iri)} is a {t.kind}, expected a {expected}"
                                    + (f"; to make a {vocab.curie(iri)}, use create_entity" if generic else ""))
                elif t.abstract:
                    report(f"{fname} {t.label!r} is abstract and cannot be instantiated")

        prop_term = vocab.term(data["property"]) if op.op == "set_property" else None
        if prop_term is not None and prop_term.kind == "entity_property":
            spec = prop_term.value_spec
            try:
                property_literal(spec, data["value"])
            except ValueError as e:
                report(f"{e}")
            if not data.get("unit") and spec.get("units") and len(spec["units"]) == 1:
                data["unit"] = spec["units"][0]

        if "label" in data and data["label"] is not None and not str(data["label"]).strip():
            report("label cannot be empty")
        if op.op.startswith("delete_"):
            deleted.add(eid)
        elif op.op.startswith("update_") and str(data.get("label") or "").strip():
            renamed[eid] = str(data["label"]).strip().casefold()
            created_labels.setdefault(renamed[eid], []).append(eid)
        out.append(type(op).model_validate(data))

    if problems:
        raise OperationError(problems, unknown_terms, unknown_entities, positions, messages).written_as(minted)
    return Resolved(out, minted, readings)


class GenericOps:
    """Entities of any ontology class and relationships through any ontology relation; shared by
    the 223P and Brick compilers. Shape constraints are checked after all operations apply."""

    pg: ProjectGraph
    vocab: Vocabulary
    r: ApplyResult

    def any_node(self, eid: str) -> URIRef:
        n = entity_iri(self.pg, eid)
        if n is None:
            raise OperationError([f"{eid} no longer exists when this operation runs "
                                  "(an earlier operation in the proposal removed it)"])
        return n

    def _types(self, n) -> list[str]:
        return [str(t) for t in self.pg.model.objects(n, RDF.type) if isinstance(t, URIRef)]

    def _name(self, n) -> str:
        return str(self.pg.model.value(n, RDFS.label) or self.vocab.curie(str(n)))

    def create_entity(self, op: CreateEntity) -> None:
        n = self.pg.register(op.id)  # type: ignore[arg-type]
        self.pg.model.add((n, RDF.type, URIRef(op.type)))
        self.pg.model.add((n, RDFS.label, RDFLiteral(op.label)))
        self.pg.add_evidence(n, op.evidence or [])
        self.r.touch(op.id, "created", *op.provided())  # type: ignore[arg-type]

    def update_entity(self, op: UpdateEntity) -> None:
        n = self.any_node(op.id)
        g = self.pg.model
        fields = op.provided()
        if "label" in fields:
            g.remove((n, RDFS.label, None))
            g.add((n, RDFS.label, RDFLiteral(op.label or "")))
        if "type" in fields and op.type:
            for t in list(g.objects(n, RDF.type)):
                if self.vocab.kind_of(str(t)) in CLASS_KINDS:
                    g.remove((n, RDF.type, t))
            g.add((n, RDF.type, URIRef(op.type)))
        self.r.touch(op.id, *fields)

    def add_type(self, op: AddType) -> None:
        n = self.any_node(op.id)
        if (n, RDF.type, URIRef(op.type)) not in self.pg.model:
            self.pg.model.add((n, RDF.type, URIRef(op.type)))
            self.r.touch(op.id, "type")

    def remove_type(self, op: RemoveType) -> None:
        n = self.any_node(op.id)
        g = self.pg.model
        if (n, RDF.type, URIRef(op.type)) not in g:
            return
        if sum(1 for t in g.objects(n, RDF.type) if isinstance(t, URIRef)) < 2:
            raise OperationError([f"{self._name(n)} would be left without a type; add its new type first"])
        g.remove((n, RDF.type, URIRef(op.type)))
        self.r.touch(op.id, "type")

    def set_lock(self, op: SetLock) -> None:
        eid = op.id
        node = self.pg.ns[eid] if eid.startswith("rl-") else self.any_node(eid)
        kind = entity_kind(self.pg, self.vocab, eid)
        if op.fields:
            fields = set(op.fields)
        elif not op.locked:
            fields = self.pg.locked_fields(node)
        elif kind == "relationship":
            fields = {"relationship"}
        else:  # lock what the row has set: its fields with a value
            row = project_view(self.pg, self.vocab).rows().get(eid)
            fields = {f for f in lockable_fields(kind or "")
                      if (f == "properties" and entity_properties(self.pg, self.vocab, node))
                      or getattr(row, f, None) not in (None, "")}
        if op.locked:
            self.pg.lock(node, fields)
        else:
            for f in fields:
                self.pg.ann.remove((node, WB.locked, RDFLiteral(f)))

    def _drop_properties(self, n, prop=None) -> None:
        g = self.pg.model
        for p, o in list(g.predicate_objects(n)):
            if (prop is None and self.vocab.kind_of(str(p)) == "entity_property") or p == prop:
                g.remove((n, p, o))
                if not isinstance(o, RDFLiteral) and (None, None, o) not in g:
                    g.remove((o, None, None))

    def set_property(self, op: SetProperty) -> None:
        n = self.any_node(op.id)
        prop = URIRef(op.property)
        term = self.vocab.term(op.property)
        spec = term.value_spec if term else {}
        lit = property_literal(spec, op.value)
        self._drop_properties(n, prop)
        node = property_node(n, prop)
        g = self.pg.model
        g.add((n, prop, node))
        g.add((node, BRICK.value, lit))
        if op.unit:
            g.add((node, BRICK.hasUnit, URIRef(op.unit)))
        name = self.vocab.label(op.property)
        if spec.get("values") and str(lit) not in spec["values"]:
            self.r.notes.append(f"{name} {str(lit)!r} is not one of the values Brick lists for it")
        if spec.get("units") and op.unit and op.unit not in spec["units"]:
            self.r.notes.append(f"{self.vocab.label(op.unit)} is not a unit Brick allows for {name}")
        self.pg.add_evidence(n, op.evidence or [])
        self.r.touch(op.id, "properties")

    def remove_property(self, op: RemoveProperty) -> None:
        self._drop_properties(self.any_node(op.id), URIRef(op.property))
        self.r.touch(op.id, "properties")

    def delete_entity(self, op: DeleteEntity) -> None:
        n = self.any_node(op.id)
        self._drop_properties(n)
        self.pg.model.remove((n, None, None))
        self.pg.model.remove((None, None, n))
        self.pg.unregister(op.id)
        self.r.touch(op.id, "deleted")

    def relate(self, op: Relate) -> None:
        g = self.pg.model
        s = self.any_node(op.subject)
        o = URIRef(op.object) if (":" in op.object) else self.any_node(op.object)
        p = URIRef(op.relation)
        allowed = {r["relation"]: r for r in self.vocab.relations_for(self._types(s))}
        if allowed.get(str(p), {}).get("max") == 1:  # one value: relating replaces it
            for old in list(g.objects(s, p)):
                if old != o:
                    self.r.notes.append(f"{self._name(s)} {self.vocab.curie(str(p))} takes one value in the "
                                        f"vocabulary, so {self._name(old)} was replaced by {self._name(o)}")
                self._drop(s, p, old)
        g.add((s, p, o))
        t = self.vocab.term(str(p))
        if t is not None and t.symmetric:
            g.add((o, p, s))
        self.relations.append((s, p, o))
        rid = relationship_id(relationship_key(self.vocab, s, p, o))
        self.pg.add_evidence(self.pg.ns[rid], op.evidence or [])
        self.r.touch(rid, "created")

    def _drop(self, s, p, o) -> None:
        g = self.pg.model
        g.remove((s, p, o))
        t = self.vocab.term(str(p))
        if t is not None and t.symmetric:
            g.remove((o, p, s))
        if t is not None and t.inverse:
            g.remove((o, URIRef(t.inverse), s))
        rid = relationship_id(relationship_key(self.vocab, s, p, o))
        self.pg.ann.remove((self.pg.ns[rid], None, None))
        self.r.touch(rid, "deleted")

    def unrelate(self, op: Unrelate) -> None:
        found = find_relationship(self.pg, self.vocab, op.id)
        if found is not None:  # already gone (e.g. its entity was deleted earlier) is fine
            self._drop(*found)

    def check_relations(self) -> list[str]:
        """Notes where a new relation does not fit its subject's or object's classes per the
        vocabulary's shapes. Never refused: SHACL validation reports what is actually wrong."""
        problems, g, v = self.r.notes, self.pg.model, self.vocab
        for s, p, o in getattr(self, "relations", []):
            if (s, p, o) not in g:
                continue
            t = v.term(str(p))
            stypes = self._types(s)
            allowed = {r["relation"]: r for r in v.relations_for(stypes)}
            if t is not None and t.shapes and str(p) not in allowed:
                users = sorted({v.label(sh["subject"]) for sh in t.shapes})[:6]
                problems.append(f"{self._name(s)}: {v.curie(str(p))} is not used for "
                                f"{', '.join(v.label(c) for c in stypes) or 'untyped things'} in the vocabulary "
                                f"(it is for: {', '.join(users)})")
                continue
            objects = allowed.get(str(p), {}).get("objects") or []
            if not objects:
                if t is not None and not t.shapes:
                    self.r.notes.append(f"{v.curie(str(p))} has no constraints in the vocabulary, so validation "
                                        "cannot check how it is used")
                continue
            otypes = self._types(o) if self.pg.id_of(o) or (o, RDF.type, None) in g else [str(o)]
            if not any(v.is_a(ot, oc) for ot in otypes for oc in objects):
                # A relation from the object's class to the expected class usually means an
                # intermediate entity is missing (a PhysicalSpace encloses a DomainSpace...).
                bridges = [f"{self._name(o)} reaches a {v.curie(oc)} through {v.curie(r['relation'])}"
                           for r in v.relations_for(otypes) for oc in objects
                           if any(v.is_a(x, oc) or v.is_a(oc, x) for x in r["objects"])][:2]
                problems.append(f"{self._name(s)} {v.curie(str(p))} expects {', '.join(v.curie(c) for c in objects)}, "
                                f"but {self._name(o)} is {', '.join(v.curie(c) for c in otypes) or 'untyped'}"
                                + (f" (relate to a {v.curie(objects[0])} instead: {'; '.join(bridges)})" if bridges else ""))
        return []


class _Compiler(GenericOps):
    def __init__(self, pg: ProjectGraph, vocab: Vocabulary, result: ApplyResult):
        self.pg, self.vocab, self.r = pg, vocab, result
        self.g = pg.model
        watr = vocab.namespaces.get("watr")
        self.has_process = URIRef(watr + "hasProcess") if watr else None
        self.touched_ports: set[URIRef] = set()  # checked against 223P's port rules after all ops
        self.named_ports: set[str] = set()  # connection point ids the operations refer to; kept
        self.relations: list[tuple] = []  # added by relate, checked after all operations
        self.problems: list[str] = []

    def node(self, eid: str) -> URIRef:
        n = self.pg.iri(eid)
        if n is None:
            raise OperationError([f"{eid} no longer exists when this operation runs "
                                  "(an earlier operation in the proposal removed it)"])
        return n

    def gone(self, eid: str) -> bool:
        """Already removed by an earlier operation's cascade (deleting equipment takes its
        connections and connection points); deleting it again is then a no-op."""
        n = entity_iri(self.pg, eid)
        return n is None or ((n, None, None) not in self.g and (None, None, n) not in self.g)

    def set_one(self, s, p, value) -> None:
        self.g.remove((s, p, None))
        if value is not None:
            self.g.add((s, p, URIRef(value) if not isinstance(value, RDFLiteral) else value))

    def remove_node(self, n) -> None:
        self.g.remove((n, None, None))
        self.g.remove((None, None, n))

    # ------------------------------------------------------------ equipment

    def set_type(self, n, iri: str, kind: str) -> None:
        for t in list(self.g.objects(n, RDF.type)):
            if self.vocab.kind_of(str(t)) == kind:
                self.g.remove((n, RDF.type, t))
        self.g.add((n, RDF.type, URIRef(iri)))

    def create_equipment(self, op: CreateEquipment) -> None:
        n = self.pg.register(op.id)  # type: ignore[arg-type]
        self.g.add((n, RDF.type, URIRef(op.type)))
        self.g.add((n, RDFS.label, RDFLiteral(op.label)))
        if op.process and self.has_process:
            self.g.add((n, self.has_process, URIRef(op.process)))
        if op.contained_in:
            self.g.add((self.node(op.contained_in), S223.contains, n))
        if op.location:
            self.g.add((n, S223.hasPhysicalLocation, self.node(op.location)))
        self.pg.add_evidence(n, op.evidence or [])
        self.r.touch(op.id, "created", *op.provided())  # type: ignore[arg-type]

    def update_equipment(self, op: UpdateEquipment) -> None:
        n = self.node(op.id)
        fields = op.provided()
        if "label" in fields:
            self.set_one(n, RDFS.label, RDFLiteral(op.label or ""))
        if "type" in fields and op.type:
            self.set_type(n, op.type, "equipment")
        if "process" in fields and self.has_process:
            self.set_one(n, self.has_process, op.process)
        if "contained_in" in fields:
            self.g.remove((None, S223.contains, n))
            if op.contained_in:
                self.g.add((self.node(op.contained_in), S223.contains, n))
        if "location" in fields:
            self.set_one(n, S223.hasPhysicalLocation, self.node(op.location) if op.location else None)
        self.r.touch(op.id, *fields)

    # --------------------------------------------------------------- spaces

    def create_space(self, op: CreateSpace) -> None:
        n = self.pg.register(op.id)  # type: ignore[arg-type]
        self.g.add((n, RDF.type, URIRef(op.type)))
        self.g.add((n, RDFS.label, RDFLiteral(op.label)))
        if op.part_of:
            self.g.add((self.node(op.part_of), S223.contains, n))
        self.pg.add_evidence(n, op.evidence or [])
        self.r.touch(op.id, "created", *op.provided())  # type: ignore[arg-type]

    def update_space(self, op: UpdateSpace) -> None:
        n = self.node(op.id)
        fields = op.provided()
        if "label" in fields:
            self.set_one(n, RDFS.label, RDFLiteral(op.label or ""))
        if "type" in fields and op.type:
            self.set_type(n, op.type, "location")
        if "part_of" in fields:
            self.g.remove((None, S223.contains, n))
            if op.part_of:
                self.g.add((self.node(op.part_of), S223.contains, n))
        self.r.touch(op.id, *fields)

    def delete_space(self, op: DeleteSpace) -> None:
        n = self.node(op.id)
        for child in self.g.objects(n, S223.contains):  # inner spaces stay, no longer part of it
            if self.pg.id_of(child):
                self.r.touch(self.pg.id_of(child), "part_of")  # type: ignore[arg-type]
        for eq in self.g.subjects(S223.hasPhysicalLocation, n):  # equipment stays, unplaced
            if self.pg.id_of(eq):
                self.r.touch(self.pg.id_of(eq), "location")  # type: ignore[arg-type]
        self.remove_node(n)
        self.pg.unregister(op.id)
        self.r.touch(op.id, "deleted")

    def delete_equipment(self, op: DeleteEquipment) -> None:
        n = self.node(op.id)
        # Connections attached to this equipment's ports go with it.
        for port in list(self.g.objects(n, S223.hasConnectionPoint)) + list(
                self.g.subjects(S223.isConnectionPointOf, n)):
            for cx in list(self.g.subjects(S223.cnx, port)) + list(self.g.objects(port, S223.connectsThrough)):
                cid = self.pg.id_of(cx)
                if cid and (cx, None, None) in self.g:
                    self.delete_connection(DeleteConnection(id=cid))
            self.remove_node(port)
            pid = self.pg.id_of(port)
            if pid:  # a connection point with an id: drop its annotations too
                self.pg.unregister(pid)
                self.r.touch(pid, "deleted")
        # Points stay, unassigned.
        orphaned = 0
        for p in list(self.g.objects(n, S223.hasProperty)) + list(self.g.objects(n, S223.actuatedByProperty)):
            orphaned += 1
            pid = self.pg.id_of(p)
            if pid:
                self.r.touch(pid, "equipment")
        for s in list(self.g.subjects(S223.hasObservationLocation, n)):
            self.g.remove((s, S223.hasObservationLocation, n))
        for child in list(self.g.objects(n, S223.contains)):
            cid = self.pg.id_of(child)
            if cid:
                self.r.touch(cid, "contained_in")
        self.remove_node(n)
        self.pg.unregister(op.id)
        if orphaned:
            self.r.notes.append(f"{orphaned} point(s) are no longer assigned to equipment")
        self.r.touch(op.id, "deleted")

    # --------------------------------------------------------------- points

    def _sensor_node(self, point_id: str) -> URIRef:
        return self.pg.ns[f"{point_id}.sensor"]

    def _attach(self, pid: str, p, kind: str, equipment: str | None, sensor_type: str | None) -> None:
        """(Re)build owner links and the sensor for a point of the given kind."""
        g = self.g
        g.remove((None, S223.hasProperty, p))
        g.remove((None, S223.actuatedByProperty, p))
        owner = self.node(equipment) if equipment else None
        if owner is not None:
            g.add((owner, S223.hasProperty, p))
            if kind in ACTUATABLE_KINDS:
                g.add((owner, S223.actuatedByProperty, p))
        sensors = sensors_of(self.pg, p)
        if kind in OBSERVABLE_KINDS:
            if not sensors:
                s = self._sensor_node(pid)
                g.add((s, RDF.type, URIRef(sensor_type) if sensor_type else S223.Sensor))
                g.add((s, S223.observes, p))
                g.add((s, RDFS.label, RDFLiteral(f"{self._label(p)} sensor")))
                sensors = [s]
            for s in sensors:
                g.remove((s, S223.hasObservationLocation, None))
                if owner is not None:
                    g.add((s, S223.hasObservationLocation, owner))
                if sensor_type:
                    self.set_type(s, sensor_type, "sensor")
        else:
            for s in sensors:
                if str(s).startswith(str(self._sensor_node(pid))):
                    self.remove_node(s)
                else:
                    g.remove((s, S223.observes, p))

    def _label(self, n) -> str:
        return str(next(iter(self.g.objects(n, RDFS.label)), ""))

    def create_point(self, op: CreatePoint) -> None:
        n = self.pg.register(op.id)  # type: ignore[arg-type]
        g = self.g
        g.add((n, RDF.type, POINT_KINDS[op.point_kind]))
        g.add((n, RDFS.label, RDFLiteral(op.label)))
        for pred, value in ((QUDT.hasQuantityKind, op.quantity_kind), (QUDT.hasUnit, op.unit),
                            (S223.ofMedium, op.medium), (S223.ofSubstance, op.substance),
                            (S223.hasEnumerationKind, op.enumeration_kind)):
            if value:
                g.add((n, pred, URIRef(value)))
        self._attach(op.id, n, op.point_kind, op.equipment, op.sensor_type)  # type: ignore[arg-type]
        self.pg.add_evidence(n, op.evidence or [])
        self._check_unit(op.quantity_kind, op.unit, op.label)
        self.r.touch(op.id, "created", *op.provided())  # type: ignore[arg-type]

    def update_point(self, op: UpdatePoint) -> None:
        n = self.node(op.id)
        g = self.g
        fields = op.provided()
        cls = Classifier(self.vocab)
        kind = cls.point_kind(self.pg, n)
        if "label" in fields:
            self.set_one(n, RDFS.label, RDFLiteral(op.label or ""))
        for fname, pred in (("quantity_kind", QUDT.hasQuantityKind), ("unit", QUDT.hasUnit),
                            ("medium", S223.ofMedium), ("substance", S223.ofSubstance),
                            ("enumeration_kind", S223.hasEnumerationKind)):
            if fname in fields:
                self.set_one(n, pred, getattr(op, fname))
        if "point_kind" in fields and op.point_kind and op.point_kind != kind:
            self.set_type(n, str(POINT_KINDS[op.point_kind]), "property")
            kind = op.point_kind
        if fields & {"point_kind", "equipment", "sensor_type"}:
            owner = point_owner(self.pg, n)
            equipment = op.equipment if "equipment" in fields else (self.pg.id_of(owner) if owner is not None else None)
            self._attach(op.id, n, kind, equipment, op.sensor_type if "sensor_type" in fields else None)
        if fields & {"quantity_kind", "unit"}:
            self._check_unit(
                str(next(iter(g.objects(n, QUDT.hasQuantityKind)), "")) or None,
                str(next(iter(g.objects(n, QUDT.hasUnit)), "")) or None,
                self._label(n),
            )
        self.r.touch(op.id, *fields)

    def _check_unit(self, qk: str | None, unit: str | None, label: str) -> None:
        if qk and unit:
            t = self.vocab.term(unit)
            if t and not self.vocab.unit_fits(unit, qk):
                self.r.notes.append(
                    f"{label}: unit {t.label} is not declared for {self.vocab.label(qk)} in QUDT")

    def delete_point(self, op: DeletePoint) -> None:
        n = self.node(op.id)
        for s in sensors_of(self.pg, n):
            if len(set(self.g.objects(s, S223.observes))) <= 1:
                self.remove_node(s)
        self.remove_node(n)
        self.pg.unregister(op.id)
        self.r.touch(op.id, "deleted")

    # ---------------------------------------------------------- connections

    def _port(self, cid: str, end: str, owner, medium) -> URIRef:
        port = self.pg.ns[f"{cid}.{end}"]
        self.g.add((port, RDF.type, S223.OutletConnectionPoint if end == "out" else S223.InletConnectionPoint))
        if medium is not None:
            self.g.add((port, S223.hasMedium, URIRef(medium)))
        self.g.add((owner, S223.hasConnectionPoint, port))
        return port

    def _disposable(self, cx, port) -> bool:
        """A port minted for this connection that nobody has made into a connection point of its
        own (id, pairing, mapsTo) goes with the connection; any other port is an equipment fact."""
        g = self.g
        return (str(port).startswith(str(cx) + ".") and self.pg.id_of(port) is None
                and port_id(self.pg, port) not in self.named_ports
                and not any((port, p, None) in g or (None, p, port) in g
                            for p in (S223.pairedConnectionPoint, S223.mapsTo)))

    def _detach(self, cx, port) -> None:
        """Unhook one end of a connection, dropping the port if it was only the connection's."""
        for t in ((cx, S223.cnx, port), (port, S223.cnx, cx), (port, S223.connectsThrough, cx),
                  (cx, S223.connectsAt, port)):
            self.g.remove(t)
        if self._disposable(cx, port):
            self.remove_node(port)

    def create_connection(self, op: CreateConnection) -> None:
        cid = op.id
        n = self.pg.register(cid)  # type: ignore[arg-type]
        self.pg.add_evidence(n, op.evidence or [])
        g = self.g
        g.add((n, RDF.type, URIRef(op.type) if op.type else S223.Pipe))
        a_port = self.port(op.from_point) if op.from_point else None
        b_port = self.port(op.to_point) if op.to_point else None
        self._check_ends(a_port, b_port, op.label or "new connection")
        a = self._end_owner(a_port, op.from_equipment, "from")
        b = self._end_owner(b_port, op.to_equipment, "to")
        medium = op.medium or next((str(m) for p in (a_port, b_port) if p is not None
                                    for m in g.objects(p, S223.hasMedium)), None)
        if medium is None:
            self.problems.append(f"{op.label or 'new connection'}: give a medium; the connection points have none")
        name = lambda owner, port: self._label(owner) if owner is not None else self._port_name(port)  # noqa: E731
        g.add((n, RDFS.label, RDFLiteral(op.label or f"{name(a, a_port)} → {name(b, b_port)}")))
        if medium is not None:
            g.add((n, S223.hasMedium, URIRef(medium)))
        g.add((n, S223.cnx, a_port if a_port is not None else self._port(cid, "out", a, medium)))  # type: ignore[arg-type]
        g.add((n, S223.cnx, b_port if b_port is not None else self._port(cid, "in", b, medium)))  # type: ignore[arg-type]
        self.r.touch(cid, "created", *op.provided())  # type: ignore[arg-type]

    def _check_ends(self, out_port, in_port, name: str) -> None:
        """The upstream end is an outlet (or bidirectional), the downstream end an inlet, and they differ."""
        if out_port is not None and out_port == in_port:
            self.problems.append(f"{name}: from_point and to_point are the same connection point")
        if out_port is not None and port_direction(self.pg, out_port) == "inlet":
            self.problems.append(f"{name}: from_point {self._port_name(out_port)} is an inlet; the upstream end must be an outlet")
        if in_port is not None and port_direction(self.pg, in_port) == "outlet":
            self.problems.append(f"{name}: to_point {self._port_name(in_port)} is an outlet; the downstream end must be an inlet")

    def _end_owner(self, port, equipment: str | None, end: str):
        """The equipment at one end: the given point's owner, which must agree with the equipment if both are given."""
        if port is None:
            return self.node(equipment)  # type: ignore[arg-type]
        owner = owner_of_port(self.pg, port)
        if equipment and owner != self.node(equipment):
            self.problems.append(f"{end}_point {self._port_name(port)} does not belong to "
                                 f"{self._label(self.node(equipment))}")
        return owner

    def update_connection(self, op: UpdateConnection) -> None:
        n = self.node(op.id)
        g = self.g
        fields = op.provided()
        if "label" in fields:
            self.set_one(n, RDFS.label, RDFLiteral(op.label or ""))
        if "type" in fields and op.type:
            self.set_type(n, op.type, "connection")
        ends, _ = connection_ends(self.pg, n)
        if "medium" in fields and op.medium:
            self.set_one(n, S223.hasMedium, op.medium)
            for port, _, _ in ends:
                self.set_one(port, S223.hasMedium, op.medium)
        medium = next(iter(g.objects(n, S223.hasMedium)), None)
        for pname, ename, direction in (("from_point", "from_equipment", "out"), ("to_point", "to_equipment", "in")):
            ends, _ = connection_ends(self.pg, n)
            old = next((p for p, _, d in ends if d == direction), None)
            if old is None:  # undirected/imported: take the end not owned by the other side
                idx = 0 if direction == "out" else 1
                old = ends[idx][0] if len(ends) > idx else None
            if pname in fields and getattr(op, pname):
                new = self.port(getattr(op, pname))
                other = next((p for p, _, _ in connection_ends(self.pg, n)[0] if p != old), None)
                self._check_ends(*((new, other) if direction == "out" else (other, new)), self._label(n))
                if ename in fields and getattr(op, ename):
                    self._end_owner(new, getattr(op, ename), pname.split("_")[0])
                if old is not None and old != new:
                    self._detach(n, old)
                g.add((n, S223.cnx, new))
            elif ename in fields and getattr(op, ename):
                new_owner = self.node(getattr(op, ename))
                if old is None:
                    continue
                if self._disposable(n, old):  # the connection's own port moves with it
                    old_owner = owner_of_port(self.pg, old)
                    if old_owner is not None:
                        g.remove((old_owner, S223.hasConnectionPoint, old))
                    g.remove((old, S223.isConnectionPointOf, None))
                    g.add((new_owner, S223.hasConnectionPoint, old))
                else:  # an equipment's own connection point stays with it; mint one on the new end
                    self._detach(n, old)
                    g.add((n, S223.cnx, self._port(op.id, direction, new_owner, medium)))
        self.r.touch(op.id, *fields)

    def delete_connection(self, op: DeleteConnection) -> None:
        if self.gone(op.id):
            return
        n = self.node(op.id)
        ends, _ = connection_ends(self.pg, n)
        for port, _, _ in ends:
            # Ports the app minted only for this connection go with it; ports that came from an
            # imported model or became connection points in their own right stay.
            if self._disposable(n, port):
                self.remove_node(port)
        self.remove_node(n)
        self.pg.unregister(op.id)
        self.r.touch(op.id, "deleted")

    # ----------------------------------------------------- connection points

    def _port_name(self, n) -> str:
        return port_label(self.pg, self.vocab, n)

    def port(self, cp_id: str) -> URIRef:
        """A connection point by id, registering a port that predates its id (see projection.port_id)."""
        n = port_iri(self.pg, cp_id)
        if n is None:
            raise OperationError([f"connection point {cp_id} no longer exists when this operation runs "
                                  "(an earlier operation in the proposal removed it)"])
        if self.pg.id_of(n) is None:
            self.pg.register(cp_id, n)
        self.touched_ports.add(n)
        return n

    def _pair(self, n, other) -> None:
        for p in (n, other):
            if p is None:
                continue
            old = paired_port(self.pg, p)
            if old is not None and old not in (n, other):
                self.r.touch(port_id(self.pg, old), "paired_with")
            self.g.remove((p, S223.pairedConnectionPoint, None))
            self.g.remove((None, S223.pairedConnectionPoint, p))
        if other is not None:
            # A symmetric relation in 223P; asserted both ways so validation without inference sees it.
            self.g.add((n, S223.pairedConnectionPoint, other))
            self.g.add((other, S223.pairedConnectionPoint, n))
            self.r.touch(port_id(self.pg, other), "paired_with")

    def _set_owner(self, n, equipment: str) -> None:
        self.g.remove((None, S223.hasConnectionPoint, n))
        self.g.remove((n, S223.isConnectionPointOf, None))
        self.g.add((self.node(equipment), S223.hasConnectionPoint, n))

    def create_connection_point(self, op: CreateConnectionPoint) -> None:
        n = self.pg.register(op.id)  # type: ignore[arg-type]
        self.touched_ports.add(n)
        self.g.add((n, RDF.type, PORT_CLASSES[op.direction]))
        if op.label:
            self.g.add((n, RDFS.label, RDFLiteral(op.label)))
        self.g.add((n, S223.hasMedium, URIRef(op.medium)))
        self._set_owner(n, op.equipment)
        if op.paired_with:
            self._pair(n, self.port(op.paired_with))
        if op.maps_to:
            self.g.add((n, S223.mapsTo, self.port(op.maps_to)))
        self.pg.add_evidence(n, op.evidence or [])
        self.r.touch(op.id, "created", *op.provided())  # type: ignore[arg-type]

    def update_connection_point(self, op: UpdateConnectionPoint) -> None:
        n = self.port(op.id)
        fields = op.provided()
        if "label" in fields:
            self.g.remove((n, RDFS.label, None))
            if op.label:
                self.g.add((n, RDFS.label, RDFLiteral(op.label)))
        if "equipment" in fields:
            if op.equipment:
                self._set_owner(n, op.equipment)
            else:
                self.problems.append(f"{self._port_name(n)}: a connection point must belong to equipment")
        if "direction" in fields and op.direction:
            for cls in PORT_CLASSES.values():
                self.g.remove((n, RDF.type, cls))
            self.g.add((n, RDF.type, PORT_CLASSES[op.direction]))
        if "medium" in fields and op.medium:
            self.set_one(n, S223.hasMedium, op.medium)
        if "paired_with" in fields:
            self._pair(n, self.port(op.paired_with) if op.paired_with else None)
        if "maps_to" in fields:
            self.g.remove((n, S223.mapsTo, None))
            if op.maps_to:
                self.g.add((n, S223.mapsTo, self.port(op.maps_to)))
        self.r.touch(op.id, *fields)

    def delete_connection_point(self, op: DeleteConnectionPoint) -> None:
        if self.gone(op.id):
            return
        n = self.port(op.id)
        for cx in port_connections(self.pg, n):
            cid = self.pg.id_of(cx)
            if cid and (cx, None, None) in self.g:
                self.delete_connection(DeleteConnection(id=cid))
        other = paired_port(self.pg, n)
        if other is not None:
            self.r.touch(port_id(self.pg, other), "paired_with")
        for child in self.g.subjects(S223.mapsTo, n):
            self.r.touch(port_id(self.pg, child), "maps_to")
        self.remove_node(n)
        self.pg.unregister(op.id)
        self.r.touch(op.id, "deleted")

    def check_ports(self) -> None:
        """223P's one-to-one rules for the connection points these operations touched."""
        g = self.g
        for n in sorted(self.touched_ports, key=str):
            if (n, None, None) not in g:
                continue  # deleted
            name = self._port_name(n)
            owner = owner_of_port(self.pg, n)
            other = paired_port(self.pg, n)
            if other is not None:
                partners = set(g.objects(other, S223.pairedConnectionPoint)) | set(
                    g.subjects(S223.pairedConnectionPoint, other))
                if owner_of_port(self.pg, other) != owner:
                    self.problems.append(f"{name} can only be paired with a connection point of the same equipment")
                elif {port_direction(self.pg, n), port_direction(self.pg, other)} != {"inlet", "outlet"}:
                    self.problems.append(f"{name}: pair an inlet with an outlet")
                elif len(partners) > 1:
                    self.problems.append(f"{self._port_name(other)} is already paired")
            target = next(iter(g.objects(n, S223.mapsTo)), None)
            if target is not None:
                container = owner_of_port(self.pg, target)
                if owner is None or container is None or (container, S223.contains, owner) not in g:
                    self.problems.append(f"{name} can only map to a connection point of the equipment that contains "
                                         f"{self._label(owner) if owner is not None else 'its equipment'} (maps_to goes "
                                         "from the inner equipment's point to its container's point)")
                elif len(set(g.subjects(S223.mapsTo, target))) > 1:
                    self.problems.append(f"{self._port_name(target)} already has a contained "
                                         "connection point mapped to it (mapsTo is one-to-one)")
            if len(port_connections(self.pg, n)) > 1:
                self.problems.append(f"{name} is already joined by another connection")


def containment_cycles(pg: ProjectGraph, vocab: Vocabulary, equipment_ids: list[str]) -> list[str]:
    """Equipment or spaces that would end up inside themselves (A in B, B in A, ...)."""
    if vocab.family == "brick":
        from .brick import space_parent
        from .vocabulary import BRICK

        def parent(node):
            return (space_parent(pg, node) if entity_kind(pg, vocab, pg.id_of(node) or "") == "space"
                    else next(iter(pg.model.subjects(BRICK.hasPart, node)), None))
    else:
        def parent(node):
            return next(iter(pg.model.subjects(S223.contains, node)), None)
    problems = []
    for eid in equipment_ids:
        start = pg.iri(eid)
        seen, cur = set(), start
        while cur is not None and cur not in seen:
            seen.add(cur)
            cur = parent(cur)
            if cur == start:
                label = pg.model.value(start, RDFS.label) or eid
                problems.append(f"{label} would end up inside itself (its containers form a loop)")
                break
    return problems


def apply(pg: ProjectGraph, vocab: Vocabulary, resolved_ops: list, lock: bool = True) -> ApplyResult:
    """Apply resolved operations to ``pg`` in place. Use on a copy."""
    result = ApplyResult()
    if vocab.family == "brick":
        from .brick import BrickCompiler

        comp = BrickCompiler(pg, vocab, result)
    else:
        comp = _Compiler(pg, vocab, result)  # type: ignore[assignment]
    if isinstance(comp, _Compiler):
        # A port named anywhere in the proposal is one the author means to keep, even if an
        # earlier operation moves the connection it was minted for.
        comp.named_ports = {v for op in resolved_ops for k, v in op.model_dump(exclude_unset=True).items()
                            if isinstance(v, str) and v.startswith("cp-")
                            and (k in ("from_point", "to_point", "paired_with", "maps_to")
                                 or (k == "id" and op.op.endswith("_connection_point")))}
    for op in resolved_ops:
        for fname in TERM_FIELDS:
            value = getattr(op, fname, None)
            t = vocab.term(value) if isinstance(value, str) else None
            if t is not None and t.deprecated:
                instead = vocab.term(t.replaced_by) if t.replaced_by else None
                result.notes.append(f"{t.label} ({vocab.curie(value)}) is deprecated or superseded in the loaded vocabulary"
                                    + (f"; use {instead.label} ({vocab.curie(instead.iri)}) instead" if instead else ""))
        # Generic relations can write any of the typed fields, in either direction.
        # Compare their projections so ownership follows the same RDF rules as the tables.
        before_rows = project_view(pg, vocab).rows() if op.op in ("relate", "unrelate") else None
        confirmed_rows = None
        if op.op == "relate":
            s, p = comp.any_node(op.subject), URIRef(op.relation)
            o = URIRef(op.object) if ":" in op.object else comp.any_node(op.object)
            term = vocab.term(str(p))
            existing = ((s, p, o) in pg.model
                        or (term is not None and term.symmetric and (o, p, s) in pg.model)
                        or (term is not None and term.inverse and (o, URIRef(term.inverse), s) in pg.model))
            if existing:
                # Reconfirming an existing value is still a person's assignment.
                probe = pg.copy()
                probe.model.remove((s, p, o))
                if term is not None and term.symmetric:
                    probe.model.remove((o, p, s))
                if term is not None and term.inverse:
                    probe.model.remove((o, URIRef(term.inverse), s))
                confirmed_rows = project_view(probe, vocab).rows()
        getattr(comp, op.op)(op)
        if op.op.startswith("update_") and op.evidence:
            node = entity_iri(pg, op.id)
            if node is not None:
                pg.add_evidence(node, op.evidence)
        if before_rows is not None:
            for eid, row in project_view(pg, vocab).rows().items():
                before = before_rows.get(eid)
                if before is None:
                    continue
                kind = entity_kind(pg, vocab, eid)
                for name in LOCKABLE_FIELDS.get(kind, set()):
                    value = getattr(row, name, None)
                    confirmed = confirmed_rows.get(eid) if confirmed_rows is not None else None
                    if (getattr(before, name, None) != value
                            or (confirmed is not None and getattr(confirmed, name, None) != value)):
                        result.touch(eid, name)
    problems = list(getattr(comp, "problems", []))
    if isinstance(comp, _Compiler):
        comp.check_ports()
        problems = comp.problems
    problems += comp.check_relations()
    problems += containment_cycles(pg, vocab, [eid for eid, f in result.changes.items()
                                               if "contained_in" in f or "part_of" in f])
    if problems:
        raise OperationError(problems)
    if lock:
        for eid, fields in result.changes.items():
            node = entity_iri(pg, eid)
            kind = entity_kind(pg, vocab, eid)
            if node is None or kind is None:
                continue
            pg.lock(node, fields & LOCKABLE_FIELDS.get(kind, set()))
    return result
