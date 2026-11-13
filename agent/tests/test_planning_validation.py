"""Producer-compatible strict identifiers prevent ambiguous plan references."""

import pytest

from compass_agent.planning import build_plan
from compass_agent.planning_validation import PlanError
from test_planning import NOW, make_request


@pytest.mark.parametrize("field", ["host_id", "recommendation_id"])
def test_trailing_newline_cannot_become_a_planned_backend_identifier(field):
    request = make_request()
    request[field] += "\n"
    with pytest.raises(PlanError):
        build_plan(request, now=NOW)


@pytest.mark.parametrize("field", ["catalog_revision", "algorithm_revision"])
def test_matched_but_newline_terminated_revisions_are_rejected(field):
    request = make_request()
    request["recommendation_request"][field] += "\n"
    request["recommendation_response"][field] += "\n"
    if field == "catalog_revision":
        request["catalog"]["revision"] += "\n"
    with pytest.raises(PlanError):
        build_plan(request, now=NOW)
