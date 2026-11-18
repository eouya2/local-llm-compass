"""Read-only Korean guidebook, independent of hosts, models and jobs."""
from importlib.resources import files

from fastapi import APIRouter
from starlette.exceptions import HTTPException

import catalog as c
import models as m

router = APIRouter(prefix="/api/v1", include_in_schema=False)


def load_guidebook() -> m.Guidebook:
    return m.Guidebook.model_validate_json(
        files("compass_guidebook").joinpath("guidebook.ko.json").read_text(encoding="utf-8")
    )


@router.get("/guidebook", response_model=m.Guidebook)
def get_guidebook(actor: c.Actor) -> m.Guidebook:
    if actor.role != "user":
        raise HTTPException(403, "Caller role is not allowed")
    return load_guidebook()
