"""Progressive scope selection, provenance, and bounded work without model endpoints."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_agent import ScriptedLLM
from workbench.agent.build import run_build
from workbench.agent.guidance import SkillGuidance
from workbench.agent.planning import (BudgetedClient, BuildBudgetExceeded, ModelingPlan, inventory,
                                      scope_problems, validate_plan)
from workbench.config import AgentConfig, load_settings
from workbench.llm import CancelToken, Cancelled, LLMError, LLMResult
from workbench.schemas import CsvImportConfig


def point_plan(messages):
    request = json.loads(messages[0]['content'])
    brick = 'Brick' in request['vocabulary']
    return {'action': 'plan', 'plan': {
        'explanation': 'Classify the selected source records and their owning entities.',
        'target_types': ['brick:Equipment', 'brick:Point'] if brick else [
            's223:Equipment', 's223:Property', 's223:Connection'],
        'map_points': True, 'deferred': [],
    }}


def source(project, names):
    src = project.add_source('records.csv', ('Name\n' + '\n'.join(names)).encode())
    project.confirm_csv_mapping(src.id, CsvImportConfig(layout='row_points', delimiter=',', header_row=0,
                                                        first_data_row=1, name_column=0))
    return src


def overview(messages):
    request = json.loads(messages[0]['content'])
    src = request['inventory'][0]
    oid = src['sample'][0]['observation_id']
    pattern = r'(?P<site>[^/]+)/(?P<unit>[^/]+)/(?P<signal>.+)'
    return {'action': 'plan', 'plan': {
        'explanation': 'Identify the sites, units, and supported locations; defer signal classification.',
        'target_types': ['rec:Building', 'brick:AHU'], 'target_relations': ['brick:hasLocation'],
        'map_points': False, 'deferred': ['Signal classification'],
        'entity_rules': [
            {'id': 'site', 'source_id': src['id'], 'field': 'name', 'pattern': pattern,
             'type': 'rec:Building', 'label_template': '{site}', 'key_template': '{site}', 'evidence': [oid]},
            {'id': 'unit', 'source_id': src['id'], 'field': 'name', 'pattern': pattern,
             'type': 'brick:AHU', 'label_template': '{site}/{unit}', 'key_template': '{site}/{unit}',
             'evidence': [oid]},
        ],
        'relation_rules': [{'subject_rule': 'unit', 'object_rule': 'site', 'relation': 'brick:hasLocation',
                            'evidence': [oid]}],
    }}


def test_overview_applies_rules_to_all_rows_with_one_model_call_and_citations(workspace):
    p = workspace.create('Scoped model', 'brick')
    src = source(p, [f'{site}/unit-{unit}/signal-{i}' for site in ('North', 'South')
                     for unit in range(3) for i in range(80)])
    base = p.head()
    llm = ScriptedLLM([overview])
    events = []
    out = run_build(p, llm, SkillGuidance(load_settings().skill_dir), base, [src.id],
                    'Identify the sites and units', None, lambda *e: events.append(e), CancelToken())
    assert out.steps == 1 and not llm.steps and p.head() == base
    summary = out.proposal.build_summary
    assert summary['coverage']['matched_records'] == 480
    assert summary['equipment_created'] == 6 and summary['points_created'] == 0
    assert summary['entities_created'] == 8
    assert summary['plan']['map_points'] is False and summary['plan']['deferred']
    assert not any(e[0] == 'mapping' for e in events)
    known = {o.id for o in p.point_records([src.id])}
    assert all(set(op.evidence or []) <= known and op.evidence for op in out.proposal.operations)
    rev = p.apply_proposal(out.proposal.id)
    view = p.view(rev.id)
    assert len(view.spaces) == 2 and len(view.equipment) == 6 and not view.points
    assert {e.location.label for e in view.equipment} == {'North', 'South'}
    assert len(p.built_records(rev.id)) == 0  # source rows remain available for enrichment
    again = run_build(p, ScriptedLLM([overview]), SkillGuidance(load_settings().skill_dir), rev.id, [src.id],
                      'Identify the sites and units', None, lambda *_: None, CancelToken())
    assert again.proposal is None or not any(op.op.startswith('create_') for op in again.proposal.operations)


def test_entity_limit_produces_partial_draft_and_reports_coverage(workspace):
    p = workspace.create('Bounded draft', 'brick')
    src = source(p, [f'{site}/unit-{i}/signal' for site in ('North', 'South') for i in range(20)])
    out = run_build(p, ScriptedLLM([overview]), SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                    'Make a first draft', None, lambda *_: None, CancelToken(),
                    agent=AgentConfig(build_max_entities=4))
    summary = out.proposal.build_summary
    assert summary['entities_created'] == 4
    assert summary['coverage']['deferred_records'] > 0 and out.questions
    assert p.head() == out.proposal.base_revision
    view = p.view(p.apply_proposal(out.proposal.id).id)
    assert {space.label for space in view.spaces} == {'North', 'South'}


def test_repeating_a_capped_build_creates_the_remaining_entities(workspace):
    p = workspace.create('Resume capped draft', 'brick')
    src = source(p, ['North/unit-1/Temp', 'North/unit-2/Temp', 'South/unit-1/Temp'])
    guide = SkillGuidance(load_settings().skill_dir)
    limits = AgentConfig(build_max_entities=3)
    first = run_build(p, ScriptedLLM([overview]), guide, p.head(), [src.id], 'Inventory', None,
                      lambda *_: None, CancelToken(), agent=limits)
    p.apply_proposal(first.proposal.id)
    original_ids = set(p.view(p.head()).rows())
    second = run_build(p, ScriptedLLM([overview]), guide, p.head(), [src.id], 'Inventory', None,
                       lambda *_: None, CancelToken(), agent=limits)
    assert second.proposal.build_summary['entities_created'] == 2
    p.apply_proposal(second.proposal.id)
    view = p.view(p.head())
    assert len(view.spaces) == 2 and len(view.equipment) == 3
    assert original_ids <= set(view.rows())


@pytest.mark.parametrize('entity_limit', [1, 2000])
@pytest.mark.parametrize('mapped_type,rule_type', [
    ('brick:Temperature_Sensor', 'brick:Point'), (None, 'brick:Temperature_Sensor'),
])
def test_point_rules_and_mapping_enrich_one_identity_even_at_the_entity_limit(
    workspace, entity_limit, mapped_type, rule_type,
):
    p = workspace.create('Enrich planned point', 'brick')
    src = source(p, ['A1:Temp'])

    def plan(messages):
        inv = json.loads(messages[0]['content'])['inventory'][0]
        return {'action': 'plan', 'plan': {
            'explanation': 'Create and classify points', 'target_types': ['brick:Point'], 'map_points': True,
            'entity_rules': [{'id': 'point', 'source_id': src.id,
                'pattern': r'(?P<name>.+)', 'type': rule_type,
                'label_template': 'Signal {name}', 'key_template': '{name}',
                'evidence': [inv['sample'][0]['observation_id']]}]}}

    llm = ScriptedLLM([plan,
        {'pattern': r'(?P<point>.+)', 'equipment_from': 'none', 'token_from': 'group:point'},
        {'action': 'map', 'mappings': [{'id': 'T1', 'point_type': mapped_type}]}])
    out = run_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                    'Create and classify points', None, lambda *_: None, CancelToken(),
                    agent=AgentConfig(build_max_entities=entity_limit))
    assert not llm.steps
    assert sum(op.op.startswith('create_') for op in out.proposal.operations) == 1
    assert out.proposal.build_summary['points_created'] == 1
    assert out.proposal.build_summary['mapped_tokens'] == int(mapped_type is not None)
    assert out.proposal.build_summary['unmapped_records'] == int(mapped_type is None)
    p.apply_proposal(out.proposal.id)
    points = p.view(p.head()).points
    assert len(points) == 1 and points[0].label == 'Signal A1:Temp'
    assert points[0].point_type.iri.endswith('#Temperature_Sensor')
    assert points[0].evidence == [p.point_records([src.id])[0].id]


def test_document_cache_is_invalidated_by_changed_request(workspace):
    from test_documents import text_pdf
    from workbench.agent.multisource import run_source_build
    from workbench.schemas import SourceRegion
    p = workspace.create('Document request cache', 'brick')
    src = p.add_source('assets.pdf', text_pdf('A1 is an air handler.'))
    plan = {'action': 'plan', 'plan': {'explanation': 'Inventory assets',
                                     'target_types': ['brick:Equipment']}}
    regions = [SourceRegion(source_id=src.id, role='input')]
    guide = SkillGuidance(load_settings().skill_dir)
    first = run_source_build(p, ScriptedLLM([plan, {'action': 'propose', 'operations': [
        {'op': 'create_equipment', 'label': 'A1', 'type': 'brick:AHU'}]}]), guide, p.head(), regions,
        'Inventory assets using short labels', None, lambda *_: None, CancelToken(), AgentConfig())
    assert first.proposal.operations[0].label == 'A1'
    llm = ScriptedLLM([plan, {'action': 'propose', 'operations': [
        {'op': 'create_equipment', 'label': 'Air handler A1', 'type': 'brick:AHU'}]}])
    second = run_source_build(p, llm, guide, p.head(), regions,
        'Inventory assets using descriptive labels', None, lambda *_: None, CancelToken(), AgentConfig())
    assert len(llm.seen) == 2 and not llm.steps
    assert second.proposal.operations[0].label == 'Air handler A1'


def test_point_enrichment_is_explicit_and_shares_reply_budget(workspace):
    p = workspace.create('Enrichment', 'brick')
    src = source(p, ['A1:Temp', 'A1:Flow'])
    llm = ScriptedLLM([point_plan, {
        'pattern': r'(?P<equipment>A\d+):(?P<point>.+)', 'equipment_from': 'group:equipment',
        'token_from': 'group:point', 'units_from': 'none',
    }, {'action': 'map', 'mappings': [
        {'id': 'T1', 'point_type': 'brick:Zone_Air_Temperature_Sensor'},
        {'id': 'T2', 'point_type': 'brick:Air_Flow_Sensor'},
    ]}])
    out = run_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                    'Classify the points', None, lambda *_: None, CancelToken(),
                    agent=AgentConfig(build_max_calls=3))
    assert out.steps == 3 and not llm.steps
    assert out.proposal.build_summary['points_created'] == 2
    assert out.proposal.build_summary['budget']['calls'] == 3
    assert any('budget' in question for question in out.questions)
    assert not any(op.op == 'create_equipment' for op in out.proposal.operations)


def test_planning_never_starts_bulk_mapping_when_budget_ends(workspace):
    p = workspace.create('Plan budget', 'brick')
    src = source(p, ['A1:Temp'])
    llm = ScriptedLLM([{'action': 'search_terms', 'args': {'query': 'equipment'}}])
    out = run_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), [src.id], 'Build', None,
                    lambda *_: None, CancelToken(), agent=AgentConfig(build_max_calls=1))
    assert out.proposal is None and out.questions and out.steps == 1
    assert not p.proposals() and not llm.steps


def test_plan_cache_reuses_scope_without_rebilling(workspace):
    p = workspace.create('Cached plan', 'brick')
    src = source(p, ['Site/unit-1/signal'])
    first = run_build(p, ScriptedLLM([overview]), SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                      'Overview', None, lambda *_: None, CancelToken())
    again = run_build(p, ScriptedLLM([]), SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                      'Overview', None, lambda *_: None, CancelToken())
    assert first.steps == 1 and again.steps == 0
    assert again.proposal.build_summary['coverage'] == first.proposal.build_summary['coverage']


def test_enrichment_refines_an_existing_identity_from_provenance_and_preserves_its_label(workspace):
    from workbench.operations import OperationList
    p = workspace.create('Retain identity', 'brick')
    src = source(p, ['Site/unit-1/Temp'])
    oid = p.point_records([src.id])[0].id
    p.edit(p.head(), OperationList.validate_python([{'op': 'create_equipment', 'label': 'User label',
                                                    'type': 'brick:Equipment', 'evidence': [oid]}]))
    original = p.view(p.head()).equipment[0]
    out = run_build(p, ScriptedLLM([overview]), SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                    'Identify the physical assets', None, lambda *_: None, CancelToken())
    assert not any(op.op == 'create_entity' and op.type.endswith('#AHU') for op in out.proposal.operations)
    view = p.view(p.apply_proposal(out.proposal.id).id)
    assert len(view.equipment) == 1 and view.equipment[0].id == original.id
    assert view.equipment[0].label == 'User label' and view.equipment[0].type.iri.endswith('#AHU')


@pytest.mark.parametrize('change', ['class', 'citation', 'template', 'relation', 'selector'])
def test_invalid_plans_are_rejected_before_extraction(workspace, change):
    p = workspace.create('Invalid plan', 'brick')
    src = source(p, ['Site/unit-1/signal'])
    rows = p.point_records([src.id])
    inv, supplied = inventory(p, [src.id], rows)
    data = overview([{'content': json.dumps({'inventory': inv})}])['plan']
    if change == 'class':
        data['target_types'] = ['brick:MadeUpThing']
    elif change == 'citation':
        data['entity_rules'][0]['evidence'] = ['obs-invented']
    elif change == 'template':
        data['entity_rules'][0]['key_template'] = '{site.__class__}'
    elif change == 'relation':
        data['relation_rules'][0]['relation'] = 'brick:MadeUpRelation'
    else:
        data['record_filters'] = [{'source_id': src.id, 'field': 'name', 'pattern': 'never matches'}]
    with pytest.raises(ValueError):
        validate_plan(ModelingPlan.model_validate(data), p, rows, supplied, [src.id])
    assert not p.proposals()


def test_declared_replacements_and_concrete_subclasses_are_valid_scope(workspace):
    p = workspace.create('Term compatibility', 'brick')
    src = source(p, ['Site/unit-1/signal'])
    rows = p.point_records([src.id])
    inv, supplied = inventory(p, [src.id], rows)
    data = overview([{'content': json.dumps({'inventory': inv})}])['plan']
    data['target_types'] = ['brick:Building', 'brick:Equipment']
    data['entity_rules'][0]['type'] = 'brick:Building'
    plan = validate_plan(ModelingPlan.model_validate(data), p, rows, supplied, [src.id])
    assert plan.entity_rules[0].type.endswith('#Building')
    assert plan.entity_rules[0].type != 'https://brickschema.org/schema/Brick#Building'
    assert p.vocab.is_a(plan.entity_rules[1].type, plan.target_types[1])
    hits = p.vocab.search('brick:Building', ['class'])
    assert hits and not hits[0].deprecated


def test_failed_planning_retains_rejections_and_reports_the_actual_reason(workspace):
    p = workspace.create('Explain rejection', 'brick')
    src = source(p, ['Site/unit-1/signal'])
    def invalid(messages):
        data = overview(messages)
        data['plan']['entity_rules'][0]['pattern'] = '(?P<site>does-not-match)'
        return data
    llm = ScriptedLLM([invalid, invalid])
    events = []
    with pytest.raises(LLMError, match='matches no selected records'):
        run_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                   'Inventory', None, lambda *event: events.append(event), CancelToken())
    errors = [event for event in events if 'rejected_plan' in event[2]]
    assert len(errors) == 2 and all('matches no selected records' in e[2]['reason'] for e in errors)
    assert 'Correct this plan before extraction' in llm.seen[1][-1]['content']
    with p.store.tx() as db:
        stored = db.execute("SELECT value FROM meta WHERE key LIKE 'build_rejected_plan_v1:%'").fetchone()[0]
    assert len(json.loads(stored)) == 2
    assert not p.proposals()


def test_point_worker_cannot_silently_omit_selected_entity_kinds(workspace):
    p = workspace.create('Executable scope', 'brick')
    src = source(p, ['Site/unit-1/signal'])
    rows = p.point_records([src.id])
    inv, supplied = inventory(p, [src.id], rows)
    data = overview([{'content': json.dumps({'inventory': inv})}])['plan']
    data.update(map_points=True, entity_rules=[], relation_rules=[],
                target_types=['rec:Building', 'brick:Equipment', 'brick:Point'])
    with pytest.raises(ValueError, match='no executable entity_rules'):
        validate_plan(ModelingPlan.model_validate(data), p, rows, supplied, [src.id])


def test_same_planner_supports_a_different_vocabulary_and_source_convention(workspace):
    p = workspace.create('Other domain', 'watr')
    src = source(p, ['vessel|R1|temperature', 'vessel|R2|level'])

    def plan(messages):
        inv = json.loads(messages[0]['content'])['inventory'][0]
        return {'action': 'plan', 'plan': {
            'explanation': 'Inventory vessels only', 'target_types': ['watr:Tank'], 'deferred': ['Measurements'],
            'entity_rules': [{'id': 'vessel', 'source_id': src.id, 'pattern': r'vessel\|(?P<id>[^|]+)\|.+',
                              'type': 'watr:Tank', 'label_template': '{id}', 'key_template': '{id}',
                              'evidence': [inv['sample'][0]['observation_id']]}],
        }}

    out = run_build(p, ScriptedLLM([plan]), SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                    'Inventory vessels', None, lambda *_: None, CancelToken())
    assert out.steps == 1 and out.proposal.build_summary['equipment_created'] == 2
    assert {op.label for op in out.proposal.operations} == {'R1', 'R2'}
    assert out.proposal.validation is not None  # missing required topology remains visible


def test_scope_validation_does_not_allow_unrequested_entities_or_relationships(workspace):
    p = workspace.create('Scope', 'brick')
    plan = ModelingPlan(explanation='Only physical assets', target_types=['https://brickschema.org/schema/Brick#Equipment'])
    problems = scope_problems(p.vocab, [
        {'op': 'create_point', 'label': 'T', 'point_type': 'brick:Temperature_Sensor'},
        {'op': 'relate', 'relation': 'brick:feeds'},
    ], plan)
    assert len(problems) >= 2


def test_shared_budget_bounds_concurrent_calls_and_cancellation():
    class Client:
        provider = model = 'fake'
        def complete_json(self, *args, **kwargs):
            return LLMResult({}, '', 10, 5)

    budget = BudgetedClient(Client(), AgentConfig(build_max_calls=3))
    def call(_):
        try:
            budget.complete_json('', [], {}, max_tokens=100)
            return True
        except BuildBudgetExceeded:
            return False
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(call, range(20))) == 3
    assert budget.calls == 3 and budget.tokens == 45 and budget.active == budget.reserved == 0
    token = CancelToken()
    token.cancel()
    with pytest.raises(Cancelled):
        BudgetedClient(Client(), AgentConfig()).complete_json('', [], {}, cancel=token)


def test_token_budget_is_checked_before_dispatch_and_reply_respects_model_context():
    class Client:
        provider = model = 'fake'
        calls = 0
        def context_tokens(self):
            return 8192
        def complete_json(self, *args, **kwargs):
            self.calls += 1
            assert 256 <= kwargs['max_tokens'] < 4096
            return LLMResult({}, '', 10, 5)
    client = Client()
    with pytest.raises(BuildBudgetExceeded):
        BudgetedClient(client, AgentConfig(build_max_tokens=10)).complete_json('', [], {})
    assert client.calls == 0
    BudgetedClient(client, AgentConfig()).complete_json('word ' * 2500, [], {}, max_tokens=4096)
    assert client.calls == 1


def test_document_extraction_enforces_scope_and_can_correct_an_over_detailed_answer(workspace):
    from test_documents import text_pdf
    from workbench.agent.multisource import run_source_build
    from workbench.schemas import SourceRegion
    p = workspace.create('Document scope', 'brick')
    src = p.add_source('assets.pdf', text_pdf('Asset P-1 is a pump. Temperature reading T-1.'))
    llm = ScriptedLLM([
        {'action': 'plan', 'plan': {'explanation': 'Inventory assets only', 'target_types': ['brick:Equipment'],
                                   'deferred': ['Point classification']}},
        {'action': 'propose', 'operations': [
            {'op': 'create_point', 'label': 'T-1', 'point_type': 'brick:Temperature_Sensor'}]},
        {'action': 'propose', 'operations': [
            {'op': 'create_equipment', 'label': 'P-1', 'type': 'brick:Pump'}]},
    ])
    out = run_source_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(),
                           [SourceRegion(source_id=src.id, role='input')], 'Inventory assets', None,
                           lambda *_: None, CancelToken(), AgentConfig())
    assert out.proposal and out.steps == 3 and not llm.steps
    assert all(op.op != 'create_point' for op in out.proposal.operations)
    assert any('modeling' in message['content'] for message in llm.seen[2] if message['role'] == 'user')


def test_optional_enrichment_keeps_planned_entities_and_does_not_duplicate_them(workspace):
    p = workspace.create('Staged draft', 'brick')
    src = source(p, ['North/unit-1/Temp', 'South/unit-1/Temp'])
    def with_points(messages):
        data = overview(messages)
        data['plan']['map_points'] = True
        data['plan']['target_types'].append('brick:Point')
        return data
    llm = ScriptedLLM([with_points, {
        'pattern': r'(?P<equipment>[^/]+/[^/]+)/(?P<point>.+)',
        'equipment_from': 'group:equipment', 'token_from': 'group:point',
    }, {'action': 'map', 'mappings': [{'id': 'T1', 'point_type': 'brick:Temperature_Sensor'}]}])
    out = run_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                    'Inventory the assets and classify their signals', None, lambda *_: None, CancelToken())
    assert out.steps == 3 and not llm.steps
    assert out.proposal.build_summary['equipment_created'] == 2
    assert out.proposal.build_summary['points_created'] == 2
    view = p.view(p.apply_proposal(out.proposal.id).id)
    assert len(view.equipment) == 2 and len(view.spaces) == 2 and len(view.points) == 2
    assert {pt.equipment.label for pt in view.points} == {'North/unit-1', 'South/unit-1'}


def test_detailed_worker_cannot_exceed_entity_limit_with_one_owner_per_record(workspace):
    p = workspace.create('Expansion limit', 'brick')
    src = source(p, [f'A{i}:Temp' for i in range(10)])
    llm = ScriptedLLM([point_plan, {
        'pattern': r'(?P<equipment>A\d+):(?P<point>.+)',
        'equipment_from': 'group:equipment', 'token_from': 'group:point',
    }, {'action': 'map', 'mappings': [{'id': 'T1', 'point_type': 'brick:Temperature_Sensor'}]},
       {'action': 'map', 'mappings': [{'id': 'G1', 'type': 'brick:AHU'}]}])
    out = run_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(), [src.id],
                    'Build the selected points', None, lambda *_: None, CancelToken(),
                    agent=AgentConfig(build_max_entities=3))
    assert sum(op.op.startswith('create_') for op in out.proposal.operations) <= 3
    assert out.questions and not llm.steps


def test_long_document_returns_first_draft_when_later_batches_hit_the_budget(workspace):
    from test_documents import text_pdf
    from workbench.agent.multisource import run_source_build
    from workbench.schemas import SourceRegion
    p = workspace.create('Progressive document', 'brick')
    src = p.add_source('assets.pdf', text_pdf(*[f'Asset A{i} is an air handler' for i in range(9)]))
    llm = ScriptedLLM([point_plan, {'action': 'propose', 'operations': [
        {'op': 'create_equipment', 'label': 'A0', 'type': 'brick:AHU'}]}])
    out = run_source_build(p, llm, SkillGuidance(load_settings().skill_dir), p.head(),
                           [SourceRegion(source_id=src.id, role='input')], 'Inventory assets', None,
                           lambda *_: None, CancelToken(), AgentConfig(build_max_calls=2))
    assert out.proposal and out.steps == 2 and not llm.steps
    assert len(out.proposal.operations) == 1
    assert any('budget' in question for question in out.questions)
