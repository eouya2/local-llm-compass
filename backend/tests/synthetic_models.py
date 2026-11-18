"""Test-only catalog records for speculative-decoding refusals.

Both records are synthetic variants of pinned demo rows (fake ids, revisions, checksums and test-only repos):
they exist to exercise refusal reasons the shipped catalog no longer reaches, never to be downloaded.
"""
from catalog_seed import load_demo_models
import model_manifests

DEMO = {record["model_id"]: record for record in load_demo_models()}
FOREIGN_TOKENIZER = "sha256:" + "e" * 64


def foreign_tokenizer_mlx(monkeypatch):
    """An MLX record bound by its own pinned manifest whose tokenizer.json differs from Qwen3's.

    Copies the qwen3-4b-mlx manifest under a test-only repo, swaps the tokenizer.json checksum and pins the
    entry for the duration of the test (MANIFESTS is restored by monkeypatch)."""
    base = DEMO["qwen3-4b-mlx"]
    model_id, revision, repo = "foreign-tokenizer-mlx", "f" * 40, "test-only/foreign-tokenizer-4bit"
    files = [item | {"source": model_manifests.RESOLVE.format(repo=repo, revision=revision, path=item["path"])}
             | ({"checksum": FOREIGN_TOKENIZER} if item["path"] == "tokenizer.json" else {})
             for item in model_manifests.MANIFESTS[(base["model_id"], base["revision"])]["files"]]
    entry = {"model_id": model_id, "revision": revision, "repo": repo, "files": files}
    monkeypatch.setitem(model_manifests.MANIFESTS, (model_id, revision), entry)
    return base | {"model_id": model_id, "revision": revision, "checksum": model_manifests.digest(entry),
                   "size_bytes": sum(item["size_bytes"] for item in files),
                   "source": model_manifests.TREE.format(repo=repo, revision=revision)}


def unpaired_gguf():
    """A GGUF record no speculative-pairs entry lists as a target (its checksum is unknown to the table)."""
    revision = "d" * 40
    return DEMO["qwen3-4b"] | {
        "model_id": "unpaired-gguf", "revision": revision, "checksum": "sha256:" + "d" * 64,
        "source": f"https://huggingface.co/test-only/unpaired-GGUF/resolve/{revision}/unpaired-Q4_K_M.gguf"}
