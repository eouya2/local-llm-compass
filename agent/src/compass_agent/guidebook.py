"""Load the packaged Korean guidebook without networking or runtime state."""
import json
from importlib.resources import files


def load_guidebook() -> dict:
    """Return a fresh copy of the shared guidebook-v1 payload."""
    return json.loads(files("compass_agent").joinpath("guidebook.ko.json").read_text(encoding="utf-8"))
