"""Copy canonical guidebook bytes into the offline agent package."""
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]


def sync() -> None:
    source = ROOT / "backend" / "guidebook.ko.json"
    for destination in (
        ROOT / "agent" / "src" / "compass_agent" / "guidebook.ko.json",
        ROOT / "backend" / "compass_guidebook" / "guidebook.ko.json",
    ):
        shutil.copyfile(source, destination)


if __name__ == "__main__":
    sync()
