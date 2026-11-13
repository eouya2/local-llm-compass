"""Both contracts must coexist regardless of import order or search path order."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_wire_contract import contract_file, BE_REVISION

REC = Path(__file__).resolve().parents[1]
BE_IMPORT = "from contract import openapi_contract; assert openapi_contract()['openapi']"
REC_IMPORT = "from rec07_contract import Request, Response; assert Request.model_json_schema(); assert Response.json_schema()"


class ImportNamespaceTests(unittest.TestCase):
    def test_real_contracts_in_isolated_interpreters(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Path(directory) / "backend"
            backend.mkdir()
            for name in ("contract.py", "models.py", "vendor/hw01/schema.json", "examples/api.json"):
                target = backend / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(contract_file(name))
            cases = [
                ([backend], BE_IMPORT),
                ([REC], REC_IMPORT),
            ]
            for paths in ([REC, backend], [backend, REC]):
                cases.extend((paths, code) for code in (
                    REC_IMPORT + "; " + BE_IMPORT,
                    BE_IMPORT + "; " + REC_IMPORT,
                ))
            for paths, code in cases:
                with self.subTest(paths=paths, code=code, backend_revision=BE_REVISION):
                    environment = os.environ.copy()
                    environment["PYTHONPATH"] = os.pathsep.join(map(str, paths))
                    environment["PYTHONDONTWRITEBYTECODE"] = "1"
                    result = subprocess.run([sys.executable, "-c", code], cwd=directory,
                                            env=environment, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)