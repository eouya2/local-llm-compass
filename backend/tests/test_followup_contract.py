import copy
import json

import pytest

from contract import ROOT, authorization_markdown, authorize, openapi_contract, plan_digest
from validation import validate_payload

EXAMPLES = json.loads((ROOT / 'examples/api.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('name', list(EXAMPLES))
def test_examples_through_boundary(name):
    assert validate_payload(name, EXAMPLES[name], allow_example=True) == []


@pytest.mark.parametrize('field,value', [
    ('checksum', 'bad'), ('revision', 'main'), ('license', ''),
    ('support_evidence', [{'source': 'https://example.com', 'checked_at': 'yesterday', 'workload': 'lora', 'verdict': 'unknown', 'explanation': 'test'}]),
])
def test_catalog_rejects_invalid_metadata(field, value):
    data = {**EXAMPLES['Model'], field: value}
    assert validate_payload('Model', data)


def test_catalog_mutation_requires_separate_permission():
    assert authorize('user', ['user'], required_permissions=['catalog:write']) == 403
    assert authorize('user', ['user'], required_permissions=['catalog:write'], permissions=['catalog:write']) == 200
    spec = openapi_contract()
    for path in ['/api/v1/models', '/api/v1/models/{model_id}/revisions/{revision}/deactivate']:
        assert spec['paths'][path]['post']['x-required-permissions'] == ['catalog:write']


@pytest.mark.parametrize('change', ['backend', 'backend_version', 'model_revision', 'context_length', 'quantization', 'package_version'])
def test_execution_change_invalidates_plan_digest(change):
    plan = copy.deepcopy(EXAMPLES['PlanCreate'])
    digest = plan_digest(plan)
    if change == 'package_version':
        plan['changes'][0]['version'] = 'different-version'
    else:
        plan['configuration'][change] = {
            'backend': 'mlx', 'backend_version': 'example-2.0', 'model_revision': 'd'*40,
            'context_length': 1024, 'quantization': '4bit',
        }[change]
    assert plan_digest(plan) != digest


def test_plan_digest_ignores_object_key_order():
    plan = EXAMPLES['PlanCreate']
    assert plan_digest(dict(reversed(list(plan.items())))) == plan_digest(plan) == EXAMPLES['ConsentCreate']['plan_digest']


@pytest.mark.parametrize('name,changes', [
    ('RetryCreate', {'configuration': EXAMPLES['Configuration']}),
    ('RetryCreate', {'dataset': EXAMPLES['Dataset']}),
    ('ConsentCreate', {'owner_id': 'other-user'}),
    ('JobEvent', {'status': 'succeeded'}),
    ('ResultUpload', {'status': 'timed_out'}),
    ('LogUpload', {'entries': []}),
    ('LogEntry', {'recorded_at': '2026-11-08T12:00:00'}),
    ('Model', {'active': True}),
    ('Lease', {'lease_id': 'unassigned'}),
    ('DiagnosticEvent', {'error_code': None}),
])
def test_new_boundary_failures(name, changes):
    assert validate_payload(name, {**EXAMPLES[name], **changes})


def test_live_upload_rejects_example_and_errors_do_not_echo_values():
    assert validate_payload('ReportUpload', EXAMPLES['ReportUpload'])
    bad = {**EXAMPLES['Dataset'], 'revision': 'PRIVATE_TOKEN_SENTINEL'}
    details = validate_payload('Dataset', bad)
    assert details
    assert 'PRIVATE_TOKEN_SENTINEL' not in json.dumps(details)
    missing = dict(EXAMPLES['Dataset'])
    del missing['revision']
    assert {'field': '/revision', 'code': 'REQUIRED'} in validate_payload('Dataset', missing)


def test_paths_cover_next_issue_handoffs():
    spec = openapi_contract()
    for path, method in [
        ('/models', 'post'), ('/models/{model_id}/revisions/{revision}/deactivate', 'post'),
        ('/datasets/{dataset_id}/revisions/{revision}/deactivate', 'post'),
        ('/consents/{consent_id}/revoke', 'post'), ('/jobs/{job_id}/retry', 'post'),
        ('/jobs/{job_id}/logs', 'get'), ('/jobs/{job_id}/result', 'get'),
    ]:
        assert method in spec['paths']['/api/v1' + path]


def test_authorization_table_matches_operations():
    assert (ROOT / 'AUTHORIZATION.md').read_text(encoding='utf-8') == authorization_markdown()
