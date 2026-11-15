"""Hugging Face discovery: C6 catalog metadata and stored discovery results.

Model revisions gain `origin` (curated | discovered), `architecture`, `hf` and `files` (a discovered MLX
snapshot's own file list). They stay immutable with the revision. Curated demo revisions registered
before this migration get the architecture their pinned files record (the same values as
backend/examples/demo-models.json), so the demo seed keeps matching them. `model_discoveries` holds an
owner's search result for 24 hours so an import adds exactly what the owner saw.
"""
import json

from alembic import op

revision = "0008_model_discovery"
down_revision = "0007_chat_messages"
branch_labels = None
depends_on = None

QWEN3 = {"family": "qwen3", "kv_heads": 8, "head_dim": 128, "context_length": 40960}
# (model_id, revision, checksum, parameters, layers, bits_per_weight) of the curated demo revisions.
CURATED = [
    ("qwen3-0-6b", "afe8ad3577aa22500b3cd1c880f153b3b0e1cae8",
     "sha256:361cc68159042c36ebff7715dc5a2e4612153e88f3e9c9c234820849d6dc9e1d", 751632384, 28, 8.5654),
    ("qwen3-1-7b", "daeb8e2d528a760970442092f6bf1e55c3b659eb",
     "sha256:d2387ca2dbfee2ffabce7120d3770dadca0b293052bc2f0e138fdc940d9bc7b5", 2031739904, 28, 5.0496),
    ("qwen3-4b", "2f3b082b1356a6123f7ed71e65aea340da25d53c",
     "sha256:ab27b9bfa375a178d6cba48f3ad892b94b7739659dcc7aae8058ce0ffed6b328", 4022468096, 36, 4.9667),
    ("qwen3-8b", "7c41481f57cb95916b40956ab2f0b139b296d974",
     "sha256:d98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785", 8190735360, 36, 4.9107),
    ("qwen3-14b", "af3732ec4e23a1dfff21a0479cd3545ace763e38",
     "sha256:5ff1fe7a07aebc8d090682d01b17cf268a1b4680c6477050ce75a600aecb9efb", 14768307200, 40, 4.8763),
    ("qwen3-0-6b-mlx", "11de96878523501bcaa86104e3c186de07ff9068",
     "sha256:33e90b7fa9daffdf3361e67dc49e9fdc5a7f3dd072a9804a3c84139159e8e495", 596049920, 28, 8.7157),
    ("qwen3-1-7b-mlx", "3b1b1768f8f8cf8351c712464f906e86c2b8269e",
     "sha256:a83a37e994ae412ea771f12f50c6f80a796c2f7ce6d50ccb2fa15eecd151b311", 1720574976, 28, 4.5753),
    ("qwen3-4b-mlx", "4dcb3d101c2a062e5c1d4bb173588c54ea6c4d25",
     "sha256:130477bd579e850847691e40ea676a5dce389b7fbc7b8fb14d4987eed796797f", 4022468096, 36, 4.5325),
    ("qwen3-8b-mlx", "545dc4251c05440727734bcd94334791f6ab0192",
     "sha256:b1fefe1bd94e9c2cef28519ac9cd72dc8a149439bc00008365c519183cef19a6", 8190735360, 36, 4.5161),
    ("qwen3-14b-mlx", "a4d9b2df59d2c150bef02fcbe0d91046b7ca33a4",
     "sha256:afc69da92a41577fd7d13a467bc2103e9cfb0d42f14ef12dfd3bcfb14c05b3c9", 14768307200, 40, 4.509),
]


def curated_architecture(parameters, layers, bits):
    return {"family": QWEN3["family"], "parameters": parameters, "layers": layers, "kv_heads": QWEN3["kv_heads"],
            "head_dim": QWEN3["head_dim"], "context_length": QWEN3["context_length"], "bits_per_weight": bits}


def upgrade():
    op.execute("""
ALTER TABLE model_revisions
  ADD COLUMN origin text NOT NULL DEFAULT 'curated' CHECK (origin IN ('curated','discovered')),
  ADD COLUMN architecture jsonb CHECK (architecture IS NULL OR jsonb_typeof(architecture) = 'object'),
  ADD COLUMN hf jsonb CHECK (hf IS NULL OR jsonb_typeof(hf) = 'object'),
  ADD COLUMN files jsonb CHECK (files IS NULL OR jsonb_typeof(files) = 'array'),
  ADD CONSTRAINT ck_model_revisions_discovered
    CHECK (origin = 'curated' OR (architecture IS NOT NULL AND hf IS NOT NULL)),
  ADD CONSTRAINT ck_model_revisions_files CHECK (files IS NULL OR (origin = 'discovered' AND format = 'mlx'));

CREATE TABLE model_discoveries (
  id compass_id PRIMARY KEY,
  owner_id compass_id NOT NULL REFERENCES users(id),
  format text NOT NULL CHECK (format IN ('gguf','mlx')),
  result jsonb NOT NULL CHECK (jsonb_typeof(result) = 'object' AND jsonb_typeof(result->'found') = 'array'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL CHECK (expires_at > created_at)
);
CREATE INDEX ix_model_discoveries_expiry ON model_discoveries(expires_at);
""")
    # Revisions are immutable (guard_catalog_revision); this one-time backfill adds metadata only.
    op.execute("ALTER TABLE model_revisions DISABLE TRIGGER model_revision_immutable")
    connection = op.get_bind()
    for model_id, revision_id, checksum, parameters, layers, bits in CURATED:
        connection.exec_driver_sql(
            "UPDATE model_revisions SET architecture=%(architecture)s::jsonb "
            "WHERE model_id=%(id)s AND revision=%(rev)s AND checksum=%(checksum)s AND architecture IS NULL",
            {"architecture": json.dumps(curated_architecture(parameters, layers, bits)), "id": model_id,
             "rev": revision_id, "checksum": checksum})
    op.execute("ALTER TABLE model_revisions ENABLE TRIGGER model_revision_immutable")


def downgrade():
    # For disposable DBs: discovered revisions stay as plain catalog rows without their metadata.
    op.execute("""
DROP TABLE model_discoveries;
ALTER TABLE model_revisions DROP CONSTRAINT ck_model_revisions_files,
  DROP CONSTRAINT ck_model_revisions_discovered,
  DROP COLUMN files, DROP COLUMN hf, DROP COLUMN architecture, DROP COLUMN origin;
""")
