"""Exercise the normal DB-backed owner/report check; the metadata reader is the only network stub."""
import pytest

import test_database
import test_job_control_database
from test_gpu_dispatch_database import store_report
from test_job_control_database import fixture
from test_job_dispatch_database import call, policy
from test_vllm_card import SHA, REPO, HubFixture, hardware
from test_workload_availability_database import counts, report_id
import vllm_card

pytestmark = pytest.mark.database
db = test_database.db
backend = test_job_control_database.backend


def test_owner_report_is_current_and_preview_never_creates_privileges(backend, monkeypatch):
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy())
    item, other = fixture(backend), fixture(backend, age=601)
    path = f"/hosts/{item.host}/card-routes/vllm"
    value = dict(report_id=report_id(backend, item), revision=SHA, repo=REPO, context_length=2048)
    monkeypatch.setattr(vllm_card, "fetch", lambda *_: pytest.fail("must check host/report before reaching HF"))
    assert call(backend, "POST", path, value, token="bob").status_code == 404
    assert call(backend, "POST", path, value, token=item.runner).status_code == 403
    other_path = f"/hosts/{other.host}/card-routes/vllm"
    assert call(backend, "POST", other_path, value).status_code == 404
    assert call(backend, "POST", other_path, value | {"report_id": report_id(backend, other)}).status_code == 409
    current = hardware()
    store_report(backend, item, current)
    assert call(backend, "POST", path, value).status_code == 409
    value["report_id"] = current["report_id"]
    hub = HubFixture()
    monkeypatch.setattr(vllm_card, "fetch", lambda client, url, cap, deadline: hub.read(url, cap))
    before = counts(backend)
    response = call(backend, "POST", path, value)
    assert response.status_code == 200, response.text
    assert response.json()["report_id"] == current["report_id"]
    assert counts(backend) == before
