"""Build proposals from source records with a scripted model."""

import pytest

from test_agent import ScriptedLLM
from workbench.agent.build import Rec, apply_spec, run_point_build as run_build
from workbench.agent.correction import run_correction
from workbench.agent.guidance import SkillGuidance
from workbench.config import load_settings
from workbench.llm import CancelToken, LLMError
from workbench.schemas import CsvImportConfig, Observation, SourceLocation


def test_regex_mismatch_is_unparsed_even_when_token_comes_from_column():
    rec = Rec(Observation(id="obs-1", source_id="src-1", kind="point_record",
                          content={"name": "OTHER", "metadata": {"Description": "Temp"}},
                          location=SourceLocation(source_id="src-1", kind="csv_row", row=1)),
              "OTHER", {"Description": "Temp"})
    coverage, failures, error = apply_spec({"pattern": r"A\d+:.*", "equipment_from": "none",
                                             "token_from": "column:Description"}, [rec])
    assert error is None
    assert coverage == 0 and failures == ["OTHER"] and not rec.parsed


def test_brick_build_preview_apply_and_skip_modeled_records(workspace):
    p = workspace.create("AHUs", "brick")
    source = p.add_source("points.csv", b"Name,Description\nA1:Temp,Zone Air Temp\nA2:Temp,Zone Air Temp\nA1:Mystery,Unknown Signal\n")
    p.confirm_csv_mapping(source.id, CsvImportConfig(layout="row_points", delimiter=",", header_row=0,
                                                      first_data_row=1, name_column=0, metadata_columns=[1]))
    guidance = SkillGuidance(load_settings().skill_dir)
    llm = ScriptedLLM([
        {"pattern": r"(?P<equipment>A\d+):(?P<point>.+)", "equipment_from": "group:equipment",
         "token_from": "column:Description", "units_from": "none", "explanation": "AHU prefix and description"},
        {"action": "map", "mappings": [
            {"id": "T1", "point_type": "brick:Zone_Air_Temperature_Sensor"},
            {"id": "T2", "point_type": None}]},
        {"action": "map", "mappings": [{"id": "G1", "type": "brick:AHU"},
                                         {"id": "G2", "type": "brick:AHU"}]},
    ])
    initial = p.head()
    outcome = run_build(p, llm, guidance, initial, [source.id], "", None,
                        lambda *_: None, CancelToken())
    prop = outcome.proposal
    assert prop.kind == "build" and prop.status == "pending"
    assert p.head() == initial
    assert prop.build_summary["points_created"] == 3
    assert prop.build_summary["equipment_created"] == 2
    assert prop.build_summary["mapped_tokens"] == 1
    assert prop.build_summary["unmapped_records"] == 1
    assert any(i["category"] == "unresolved_extraction" for i in prop.followup_issues)

    uncertain = run_correction(
        p, ScriptedLLM([{"action": "propose", "explanation": "Need the equipment type.",
                         "operations": [], "questions": ["What is A2?"]}]),
        guidance, initial, prop.selection, "Please check A2", None,
        lambda *_: None, CancelToken(), prior_proposal=prop)
    assert uncertain.proposal is None and uncertain.questions == ["What is A2?"]
    assert p.proposal(prop.id).status == "pending"

    a2 = next(c.entity_id for c in prop.changes if c.label == "A2")
    reply = run_correction(
        p, ScriptedLLM([{"action": "propose", "explanation": "A2 is a VAV with reheat; clarified point tokens.",
                         "operations": [{"op": "update_equipment", "id": a2,
                                         "type": "brick:Variable_Air_Volume_Box_With_Reheat"}],
                         "token_updates": [{"id": "T1", "point_type": "brick:Air_Temperature_Sensor"},
                                           {"id": "T2", "point_type": "brick:Damper_Position_Command"}]}]),
        guidance, initial, prop.selection, "A2 is a VAV with reheat, not an AHU", None,
        lambda *_: None, CancelToken(), prior_proposal=prop)
    revised = reply.proposal
    assert revised is not None and revised.kind == "build"
    assert revised.parent_proposal_id == prop.id
    assert revised.conversation[-2]["text"] == "A2 is a VAV with reheat, not an AHU"
    assert revised.build_summary["mapped_tokens"] == 2
    assert revised.build_summary["unmapped_records"] == 0
    assert len([op for op in revised.operations if op.op == "update_point"]) == 3
    assert not any(i.get("details", {}).get("token") == "Unknown Signal" for i in revised.followup_issues)
    assert p.proposal(prop.id).status == "dismissed"
    assert p.head() == initial

    rev = p.apply_proposal(revised.id)
    assert rev.kind == "extraction"
    assert len(p.view(rev.id).points) == 3
    assert len(p.view(rev.id).equipment) == 2
    assert next(e for e in p.view(rev.id).equipment if e.label == "A2").type.iri.endswith("Variable_Air_Volume_Box_With_Reheat")
    assert len([pt for pt in p.view(rev.id).points if pt.point_type.iri.endswith("Air_Temperature_Sensor")]) == 2
    assert set(p.evidence_map(rev.id)) == {o.id for o in p.observations(source.id)}
    assert all(not point.locked for point in p.view(rev.id).points)
    original_ids = {o.id for o in p.observations(source.id)}
    p.confirm_csv_mapping(source.id, p.source(source.id).import_config)
    assert {o.id for o in p.observations(source.id)} == original_ids
    with pytest.raises(LLMError, match="already in the model"):
        run_build(p, ScriptedLLM([]), guidance, rev.id, [source.id], "", None,
                  lambda *_: None, CancelToken())


def test_mapping_batches_run_concurrently_up_to_the_provider_limit(workspace):
    import re
    import threading
    import time
    from types import SimpleNamespace

    from workbench.llm import LLMResult

    p = workspace.create("Many points", "brick")
    names = [f"A{e}:P{t}" for e in range(1, 5) for t in range(1, 71)]  # 70 tokens -> 3 point batches
    source = p.add_source("points.csv", ("Name\n" + "\n".join(names) + "\n").encode())
    p.confirm_csv_mapping(source.id, CsvImportConfig(layout="row_points", delimiter=",", header_row=0,
                                                      first_data_row=1, name_column=0))

    class Concurrent:
        provider = model = "scripted"
        supports_images = False
        cfg = SimpleNamespace(concurrency=3)

        def __init__(self):
            self.lock, self.active, self.peak = threading.Lock(), 0, 0

        def complete_json(self, system, messages, schema, **kw):
            with self.lock:
                self.active += 1
                self.peak = max(self.peak, self.active)
            time.sleep(0.2)
            with self.lock:
                self.active -= 1
            if "pattern" in schema["properties"]:
                data = {"pattern": r"(?P<equipment>A\d+):(?P<point>.+)", "equipment_from": "group:equipment",
                        "token_from": "group:point", "units_from": "none", "explanation": "equipment:point"}
            else:
                ids = re.findall(r"^([TG]\d+) \|", messages[-1]["content"], re.M)
                field = "point_type" if ids[0].startswith("T") else "type"
                term = "brick:Zone_Air_Temperature_Sensor" if field == "point_type" else "brick:AHU"
                data = {"action": "map", "mappings": [{"id": i, field: term} for i in ids]}
            return LLMResult(data=data, raw_text="", input_tokens=10, output_tokens=5)

    llm = Concurrent()
    outcome = run_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), [source.id], "", None,
                        lambda *_: None, CancelToken())
    summary = outcome.proposal.build_summary
    assert llm.peak == 3  # three point batches at once, never more than the limit
    assert summary["mapped_tokens"] == 70 and summary["equipment_created"] == 4
    assert outcome.steps == 1 + 3 + 1 and outcome.input_tokens == 50


def test_a_build_of_picked_rows_models_only_those_and_the_rest_stay_unbuilt(workspace):
    p = workspace.create("AHUs", "brick")
    source = p.add_source("points.csv", b"Name,Description\nA1:Temp,Zone Air Temp\nA2:Temp,Zone Air Temp\n"
                                        b"A1:Mystery,Unknown Signal\n")
    p.confirm_csv_mapping(source.id, CsvImportConfig(layout="row_points", delimiter=",", header_row=0,
                                                      first_data_row=1, name_column=0, metadata_columns=[1]))
    obs = {o.content["name"]: o.id for o in p.observations(source.id)}
    guidance = SkillGuidance(load_settings().skill_dir)
    seen = []
    def parse(messages):
        seen.append(messages[-1]["content"])
        return {"pattern": r"(?P<equipment>A\d+):(?P<point>.+)", "equipment_from": "group:equipment",
                "token_from": "column:Description", "units_from": "none", "explanation": "AHU prefix"}
    llm = ScriptedLLM([
        parse,
        {"action": "map", "mappings": [{"id": "T1", "point_type": "brick:Zone_Air_Temperature_Sensor"}]},
        {"action": "map", "mappings": [{"id": "G1", "type": "brick:AHU"}]},
    ])
    picked = {obs["A1:Temp"]}
    outcome = run_build(p, llm, guidance, p.head(), [source.id], "", None, lambda *_: None, CancelToken(),
                        record_ids=picked)
    # the naming convention is read from every unbuilt record; only the picked one is modeled
    assert "3 records" in seen[0] and "A1:Mystery" in seen[0]
    summary = outcome.proposal.build_summary
    assert summary["records"] == 1 and summary["points_created"] == 1 and summary["equipment_created"] == 1
    rev = p.apply_proposal(outcome.proposal.id)
    assert set(p.evidence_map(rev.id)) == picked
    assert [pt.label for pt in p.view(rev.id).points] == ["A1:Temp"]


def test_cancelled_build_cannot_save_a_validated_draft(workspace):
    from workbench.llm import Cancelled

    p = workspace.create("Cancelled build", "brick")
    src = p.add_source("points.csv", b"Name\nA1:Temp\n")
    p.confirm_csv_mapping(src.id, CsvImportConfig(layout="row_points", delimiter=",", header_row=0,
                                                 first_data_row=1, name_column=0))
    base = p.head()
    token = CancelToken()
    llm = ScriptedLLM([
        {"pattern": r"(?P<equipment>A\d+):(?P<point>.+)", "equipment_from": "group:equipment",
         "token_from": "group:point", "units_from": "none"},
        {"action": "map", "mappings": [{"id": "T1", "point_type": "brick:Temperature_Sensor"}]},
        {"action": "map", "mappings": [{"id": "G1", "type": "brick:AHU"}]},
    ])

    def cancel_on_validation(stage, *_):
        if stage == "validated":
            token.cancel()

    with pytest.raises(Cancelled):
        run_build(p, llm, SkillGuidance(load_settings().skill_dir), base, [src.id], "", None,
                  cancel_on_validation, token)
    assert not p.proposals() and p.head() == base


def test_mapping_final_answer_disables_tools_and_retries_invalid_action(workspace, monkeypatch):
    import copy
    from workbench.agent import build

    monkeypatch.setattr(build, 'MAX_TOOL_STEPS', 1)
    executed = []
    monkeypatch.setattr(build, '_call_tool', lambda *args: executed.append(args[1]) or [])
    llm = ScriptedLLM([
        {'action': 'search_terms', 'args': {'query': 'temperature'}},
        {'action': 'search_terms', 'args': {'query': 'temperature'}},
        {'action': 'map', 'mappings': [{'id': 'T1', 'point_type': None}]},
    ])
    schemas = []
    complete = llm.complete_json

    def capture(system, messages, schema, **kwargs):
        schemas.append(copy.deepcopy(schema))
        return complete(system, messages, schema, **kwargs)

    llm.complete_json = capture
    p = workspace.create('Final map', 'brick')
    s = build.Session(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), lambda *_: None, CancelToken())
    result = s.ask_with_tools('Map T1', [{'role': 'user', 'content': 'T1: temperature'}],
                              build.map_schema({'point_type': None}), 'map')
    assert result['action'] == 'map' and executed == ['search_terms']
    assert s.outcome.steps == 3
    for schema in schemas[1:]:
        assert schema['properties']['action']['enum'] == ['map']
        assert schema['required'] == ['action', 'mappings']
        assert 'args' not in schema['properties']


def test_failed_mapping_batch_is_reviewable_and_completed_batches_survive_retry(workspace, monkeypatch):
    from workbench.agent import build

    monkeypatch.setattr(build, 'MAX_TOOL_STEPS', 0)
    monkeypatch.setattr(build, 'BATCH', 1)
    p = workspace.create('Resume mappings', 'brick')
    source = p.add_source('points.csv', b'Name\nA1:Temp\nA1:Flow\n')
    p.confirm_csv_mapping(source.id, CsvImportConfig(layout='row_points', delimiter=',', header_row=0,
                                                    first_data_row=1, name_column=0))
    guidance = SkillGuidance(load_settings().skill_dir)
    spec = {'pattern': r'(?P<equipment>A\d+):(?P<point>.+)', 'equipment_from': 'group:equipment',
            'token_from': 'group:point', 'units_from': 'none'}
    temp = {'action': 'map', 'mappings': [{'id': 'T1', 'point_type': 'brick:Zone_Air_Temperature_Sensor'}]}
    flow = {'action': 'map', 'mappings': [{'id': 'T2', 'point_type': 'brick:Air_Flow_Sensor'}]}
    equipment = {'action': 'map', 'mappings': [{'id': 'G1', 'type': 'brick:AHU'}]}
    tool = {'action': 'search_terms', 'args': {'query': 'flow'}}
    first = run_build(p, ScriptedLLM([spec, temp, tool, tool, equipment]), guidance, p.head(), [source.id], '', None,
                      lambda *_: None, CancelToken())
    assert first.proposal and first.proposal.build_summary['unmapped_records'] == 1
    assert any('unclassified for review' in question for question in first.questions)
    events = []
    retry = ScriptedLLM([flow, equipment])
    second = run_build(p, retry, guidance, p.head(), [source.id], '', None,
                       lambda *event: events.append(event), CancelToken())
    assert second.steps == 2 and second.proposal.build_summary['mapped_tokens'] == 2
    assert not second.questions and not retry.steps
    assert any('Reused saved naming convention' in event[1] for event in events)
    assert any('Reused saved mappings' in event[1] for event in events)
    # A changed request must not reuse the earlier interpretation.
    changed = ScriptedLLM([spec, temp, flow, equipment])
    outcome = run_build(p, changed, guidance, p.head(), [source.id], 'Verify the units', None,
                        lambda *_: None, CancelToken())
    assert outcome.steps == 4 and not changed.steps
    assert p.head() == first.proposal.base_revision


def test_incomplete_mapping_answer_requests_only_missing_ids(workspace):
    from workbench.agent import build

    p = workspace.create('Missing mappings', 'brick')
    llm = ScriptedLLM([
        {'action': 'map', 'mappings': [{'id': 'T1', 'point_type': 'brick:Zone_Air_Temperature_Sensor'}]},
        {'action': 'map', 'mappings': [{'id': 'T2', 'point_type': None}]},
    ])
    s = build.Session(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), lambda *_: None, CancelToken())
    groups = {id_: build.TokenGroup(id_, token, None) for id_, token in [('T1', 'Temp'), ('T2', 'Unknown')]}
    build._map_batch(s, 'Map tokens', [{'role': 'user', 'content': 'T1: Temp; T2: Unknown'}],
                     groups, ['point_type'], 'point')
    assert groups['T1'].mapping and groups['T2'].mapping is None
    assert 'T2: missing mapping' in llm.seen[1][-1]['content']
    assert s.outcome.steps == 2


def test_unreduced_point_names_stop_before_mapping(workspace):
    p = workspace.create('Poor naming convention', 'brick')
    source = p.add_source('points.csv', ('Name\n' + '\n'.join(f'A{i}:Temp' for i in range(100))).encode())
    p.confirm_csv_mapping(source.id, CsvImportConfig(layout='row_points', delimiter=',', header_row=0,
                                                    first_data_row=1, name_column=0))
    spec = {'pattern': None, 'equipment_from': 'none', 'token_from': 'name'}
    llm = ScriptedLLM([spec, spec, spec])
    events = []
    with pytest.raises(LLMError, match='Stopped before mapping'):
        run_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), [source.id], '', None,
                   lambda *event: events.append(event), CancelToken())
    assert len(llm.seen) == 3 and not llm.steps
    assert not any(event[0] == 'mapping' for event in events)
    assert not p.proposals()
