"""tools/eval_quality.py: answer extraction, Wilson interval, sample and scoring (no model runs)."""

import importlib.util
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("eval_quality", ROOT / "tools/eval_quality.py")
eval_quality = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eval_quality)


@pytest.mark.parametrize(("reply", "letter"), [
    ("B", "B"), ("B.", "B"), (" (C) photosynthesis", "C"), ("Answer: D", "D"), ("정답: A", "A"),
    ("<think>\nA or B?\n</think>\n\nC", "C"), ("<think>unfinished A", None), ("I don't know", None),
    ("Both", None), ("", None), (None, None),
])
def test_answer_is_the_first_standalone_letter_outside_a_think_block(reply, letter):
    assert eval_quality.extract_answer(reply) == letter


def test_wilson_interval_matches_the_closed_form():
    assert eval_quality.wilson(0, 0) == [0.0, 1.0]
    low, high = eval_quality.wilson(300, 400)                 # p = 0.75, n = 400
    assert (low, high) == (0.7053, 0.7899)  # centre 0.7476, half-width 0.0423
    assert eval_quality.wilson(400, 400)[1] == 1.0 and eval_quality.wilson(0, 400)[0] == 0.0


def test_sample_is_seeded_and_independent_of_input_order():
    ids = [f"subject/test/{index}" for index in range(1000)]
    first = eval_quality.sample_ids(ids)
    assert first == eval_quality.sample_ids(list(reversed(ids))) and len(set(first)) == 200
    assert first != eval_quality.sample_ids(ids, seed=1)


def test_score_counts_per_language_and_unanswered():
    items = [{"id": "ko:a", "language": "ko", "answer": "A"}, {"id": "ko:b", "language": "ko", "answer": "B"},
             {"id": "en:a", "language": "en", "answer": "A"}, {"id": "en:b", "language": "en", "answer": "B"}]
    result = eval_quality.score(items, [(reply, "p") for reply in ["A", "nothing", "A.", "C"]])
    assert (result["correct"], result["total"], result["accuracy"], result["unanswered"]) == (2, 4, 0.5, 1)
    assert result["by_language"]["ko"]["accuracy"] == 0.5 and result["by_language"]["en"]["correct"] == 1
    assert result["items"][1] == {"id": "ko:b", "predicted": None, "correct": False, "reply": "nothing"}
    with pytest.raises(ValueError):
        eval_quality.score(items, [("A", "p")])


def test_mlx_snapshot_must_match_the_catalog_checksum(tmp_path):
    (tmp_path / "config.json").write_bytes(b"{}")
    entry = {"model_id": "m-mlx", "repo": "org/m", "revision": "r" * 40, "files": [
        {"path": "config.json", "checksum": "sha256:" + hashlib.sha256(b"{}").hexdigest(), "size_bytes": 2}]}
    record = {"model_id": "m-mlx", "format": "mlx", "checksum": eval_quality.canonical_digest(entry)}
    eval_quality.verify_model(record, tmp_path, {"manifests": [entry]})
    (tmp_path / "config.json").write_bytes(b"[]")
    with pytest.raises(eval_quality.EvalError, match="does not match"):
        eval_quality.verify_model(record, tmp_path, {"manifests": [entry]})
    with pytest.raises(eval_quality.EvalError, match="no manifest"):
        eval_quality.verify_model(record | {"checksum": "sha256:" + "0" * 64}, tmp_path, {"manifests": [entry]})


def test_prompts_name_the_subject_and_list_four_options():
    row = {"subject": "high_school_biology", "question": " Q? ", "option_a": "w", "option_b": "x",
           "option_c": "y", "option_d": "z"}
    assert eval_quality.render("en", row).startswith("The following is a multiple choice question about high school"
                                                      " biology.\n\nQ?\nA. w\nB. x\nC. y\nD. z\n\n")
    assert "A, B, C, D" in eval_quality.render("ko", row)
    assert eval_quality.completion_request("p")["temperature"] == 0
    assert set(eval_quality.ANSWER_PREFIX) == set(eval_quality.LANGUAGES)
