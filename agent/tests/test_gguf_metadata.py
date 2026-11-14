"""Synthetic GGUF headers: chat-template lookup, prompt mode, llama.cpp perf parsing, log line."""
import struct

import pytest

from compass_agent.gguf_metadata import chat_template
from compass_agent.job_worker import _output, performance_line
from compass_agent.runner import performance, prompt_arguments, prompt_format

QWEN3_LIKE = "{%- if enable_thinking is defined and enable_thinking is false %}<think>\n\n</think>{%- endif %}"


def _string(text):
    data = text.encode("utf-8")
    return struct.pack("<Q", len(data)) + data


def gguf(pairs, version=3):
    """GGUF bytes with the given (key, type, encoded value) metadata and no tensors."""
    body = b"".join(_string(key) + struct.pack("<I", kind) + value for key, kind, value in pairs)
    return b"GGUF" + struct.pack("<IQQ", version, 0, len(pairs)) + body


def tokens(words):
    return struct.pack("<IQ", 8, len(words)) + b"".join(_string(word) for word in words)


def write(tmp_path, data):
    path = tmp_path / "model.gguf"
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("version", [2, 3])
def test_chat_template_is_found_after_skipping_other_values(tmp_path, version):
    data = gguf([("general.architecture", 8, _string("qwen3")),
                 ("qwen3.block_count", 4, struct.pack("<I", 28)),
                 ("tokenizer.ggml.tokens", 9, tokens(["a", "b", "<think>"])),
                 ("tokenizer.ggml.scores", 9, struct.pack("<IQ", 6, 2) + struct.pack("<2f", 0.0, 1.0)),
                 ("general.flag", 7, b"\x01"),
                 ("tokenizer.chat_template", 8, _string(QWEN3_LIKE))], version)
    assert chat_template(write(tmp_path, data)) == QWEN3_LIKE


def test_model_without_template_has_none(tmp_path):
    assert chat_template(write(tmp_path, gguf([("general.architecture", 8, _string("llama"))]))) is None
    assert chat_template(write(tmp_path, struct.pack("<4sIQQ", b"GGUF", 3, 0, 0))) is None


@pytest.mark.parametrize("data", [
    b"GGUX" + bytes(20),
    struct.pack("<4sIQQ", b"GGUF", 1, 0, 0),
    gguf([("tokenizer.chat_template", 4, struct.pack("<I", 1))]),
    gguf([("x", 99, b"")]),
    gguf([("tokenizer.chat_template", 8, _string(QWEN3_LIKE))])[:-5],
])
def test_malformed_metadata_is_an_error(tmp_path, data):
    with pytest.raises(ValueError):
        chat_template(write(tmp_path, data))


def test_metadata_read_is_bounded(tmp_path):
    data = gguf([("tokenizer.ggml.tokens", 9, tokens(["x" * 100] * 100)),
                 ("tokenizer.chat_template", 8, _string(QWEN3_LIKE))])
    with pytest.raises(ValueError, match="budget"):
        chat_template(write(tmp_path, data), budget=1024)


@pytest.mark.parametrize("template,expected,arguments", [
    (None, {"mode": "raw", "thinking": "not_applicable"}, ["--no-conversation"]),
    ("{{ messages }}", {"mode": "chat_template", "thinking": "not_applicable"},
     ["--conversation", "--single-turn", "--jinja"]),
    (QWEN3_LIKE, {"mode": "chat_template", "thinking": "disabled"},
     ["--conversation", "--single-turn", "--jinja", "--system-prompt", "/no_think"]),
    ("{% if '/no_think' in system %}", {"mode": "chat_template", "thinking": "disabled"},
     ["--conversation", "--single-turn", "--jinja", "--system-prompt", "/no_think"]),
])
def test_prompt_format_follows_the_embedded_template(template, expected, arguments):
    assert prompt_format(template) == expected
    assert prompt_arguments(expected) == arguments


LOG = """0.03.620.430 I load_tensors: offloaded 29/29 layers to GPU
0.03.846.559 I common_perf_print:        load time =      21.81 ms
0.03.846.560 I common_perf_print: prompt eval time =      20.20 ms /    30 tokens (    0.67 ms per token,  1485.44 tokens per second)
0.03.846.561 I common_perf_print:        eval time =     172.47 ms /    64 runs   (    2.69 ms per token,   371.08 tokens per second)
0.03.846.562 I common_perf_print:       total time =     200.00 ms /    94 tokens
"""


def test_performance_uses_llama_cpp_own_figures():
    assert performance(LOG) == {
        "load_ms": 21.81, "prompt_tokens": 30, "prompt_ms": 20.2, "prompt_tokens_per_second": 1485.44,
        "generated_tokens": 64, "generation_ms": 172.47, "generation_tokens_per_second": 371.08,
        "offloaded_layers": 29, "total_layers": 29}
    assert set(performance("").values()) == {None}


def test_performance_log_line_format():
    manifest = {"performance": performance(LOG), "prompt_format": {"mode": "chat_template", "thinking": "disabled"}}
    accelerator = {"backend": "metal", "device": "MTL0"}
    assert performance_line(accelerator, manifest) == (
        "Performance: backend=metal device=MTL0 offloaded_layers=29/29 prompt_tokens=30 "
        "prompt_tokens_per_second=1485.44 generated_tokens=64 generation_tokens_per_second=371.08 "
        "load_ms=21.81 prompt_format=chat_template thinking=disabled speculative=none")
    cpu = {"performance": performance(""), "prompt_format": {"mode": "raw", "thinking": "not_applicable"}}
    assert performance_line(None, cpu) == (
        "Performance: backend=cpu device=none offloaded_layers=unknown prompt_tokens=unknown "
        "prompt_tokens_per_second=unknown generated_tokens=unknown generation_tokens_per_second=unknown "
        "load_ms=unknown prompt_format=raw thinking=not_applicable speculative=none")
    speculative = {"draft": {"name": "qwen3-0-6b-mlx"}, "num_draft_tokens": 3}
    assert performance_line(None, cpu, speculative).endswith(" speculative=draft:qwen3-0-6b-mlx/3")
    assert performance_line(None, {}) is None


def test_preview_drops_chat_markers_but_checksums_the_raw_output(tmp_path):
    raw = b"<think>\n\n</think>\n\nThe sky is blue. [end of text]\n\n\n"
    path = tmp_path / "stdout.log"
    path.write_bytes(raw)
    checksum, size, preview, truncated = _output(path, set())
    assert preview == "The sky is blue." and size == len(raw) and not truncated
    path.write_bytes(b"<think>\nreal reasoning\n</think>\nanswer")
    assert _output(path, set())[2].startswith("<think>")  # only an empty block is a marker


def _tokenizer(model="gpt2", vocabulary=("a", "b"), merges=("a b",), extra=()):
    pairs = [("general.architecture", 8, _string("qwen3")), *extra, ("tokenizer.ggml.model", 8, _string(model)),
             ("tokenizer.ggml.tokens", 9, tokens(list(vocabulary)))]
    if merges is not None:
        pairs.append(("tokenizer.ggml.merges", 9, tokens(list(merges))))
    return gguf(pairs)


def test_tokenizer_identity_covers_model_vocabulary_and_merges_only(tmp_path):
    from compass_agent.gguf_metadata import tokenizer_identity

    def identity(data):
        return tokenizer_identity(write(tmp_path, data))

    base = identity(_tokenizer())
    assert (base["model"], base["tokens"], base["merges"]) == ("gpt2", 2, 1)
    # Other metadata (architecture, chat template, quantization) does not matter.
    assert identity(_tokenizer(extra=[("tokenizer.chat_template", 8, _string(QWEN3_LIKE))]))["digest"] == base["digest"]
    for changed in (_tokenizer(model="llama"), _tokenizer(vocabulary=("a", "c")), _tokenizer(vocabulary=("ab",)),
                    _tokenizer(merges=("b a",)), _tokenizer(merges=None), _tokenizer(merges=())):
        assert identity(changed)["digest"] != base["digest"]
    assert identity(_tokenizer(merges=None))["merges"] is None


@pytest.mark.parametrize("data", [
    gguf([("tokenizer.ggml.model", 8, _string("gpt2"))]),  # no vocabulary
    gguf([("tokenizer.ggml.tokens", 9, tokens(["a"]))]),  # no tokenizer model
    gguf([("tokenizer.ggml.model", 4, struct.pack("<I", 1)), ("tokenizer.ggml.tokens", 9, tokens(["a"]))]),
    gguf([("tokenizer.ggml.model", 8, _string("gpt2")), ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 4, 0))]),
])
def test_tokenizer_identity_rejects_missing_or_mistyped_keys(tmp_path, data):
    from compass_agent.gguf_metadata import tokenizer_identity

    with pytest.raises(ValueError):
        tokenizer_identity(write(tmp_path, data))
