"""Offline checks. No engine, network, real credentials or model weights required."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import bootstrap, prepare_models


class SecretsTest(unittest.TestCase):
    def test_independent_stable_secrets(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as logs:
            base = Path(tmp)
            bootstrap.provision(base)
            original = {path: path.read_text() for path in base.rglob("*") if path.is_file()}
            bootstrap.provision(base)
            self.assertEqual(original, {path: path.read_text() for path in original})
            accounts = list(bootstrap.credentials(base))
            self.assertEqual({role for role, _, _ in accounts}, {"admin", "user", "viewer"})
            values = [key for _, _, key in accounts] + [
                original[base / name] for name in ("db-keys/root", "app-keys/mysql", "app-keys/redis", "app-keys/jwt")
            ]
            self.assertEqual(len(set(values)), 7)
            for secret in values:
                self.assertRegex(secret, r"^[a-f0-9]{64}$")
                self.assertNotIn(secret, logs.getvalue())
            self.assertEqual(original[base / "db-keys/password"], original[base / "app-keys/mysql"])
            self.assertEqual(original[base / "redis-keys/redis.conf"], "requirepass " + original[base / "app-keys/redis"] + "\n")

    def test_do_not_overwrite_inconsistent_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "key"
            path.write_text("bad")
            with self.assertRaises(ValueError):
                bootstrap.token(path)
            with self.assertRaises(ValueError):
                bootstrap.write_once(path, "replacement")
            self.assertEqual(path.read_text(), "bad")


class ModelsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "weights"
        self.manifest = Path(tmp.name) / "models.json"
        self.metadata = json.loads(prepare_models.MANIFEST.read_text(encoding="utf-8"))
        for name, model in self.metadata.items():
            model["sha256"] = hashlib.sha256(name.encode()).hexdigest()
        self.manifest.write_text(json.dumps(self.metadata))

    @staticmethod
    def response(data):
        stream = io.BytesIO(data)
        stream.geturl = lambda: "https://example.invalid/test"
        return stream

    @patch("deploy.prepare_models.urllib.request.urlopen")
    def test_first_download_then_cached_and_offline(self, request):
        request.side_effect = [self.response(b"detector"), self.response(b"recognizer")]
        prepare_models.prepare(self.manifest, self.dest, False)
        prepare_models.prepare(self.manifest, self.dest, False)
        prepare_models.prepare(self.manifest, self.dest, True)
        self.assertEqual(request.call_count, 2)

    @patch("deploy.prepare_models.urllib.request.urlopen")
    def test_corruption_fails_closed(self, request):
        self.dest.mkdir()
        target = self.dest / self.metadata["detector"]["file"]
        target.write_bytes(b"old")
        with self.assertRaises(ValueError):
            prepare_models.prepare(self.manifest, self.dest, True)
        request.assert_not_called()
        request.return_value = self.response(b"corrupt")
        with self.assertRaises(ValueError):
            prepare_models.prepare(self.manifest, self.dest, False)
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(list(self.dest.glob("*.part")), [])


class ComposeTest(unittest.TestCase):
    def test_isolation_and_dependencies(self):
        root = Path(__file__).resolve().parents[2]
        cfg = json.loads(subprocess.check_output(
            ["docker", "compose", "-f", "compose.yaml", "config", "--format", "json"], cwd=root))
        services = cfg["services"]
        self.assertEqual([s for s, v in services.items() if v.get("ports")], ["web"])
        self.assertEqual(services["web"]["ports"][0]["host_ip"], "127.0.0.1")
        for name in ("web", "api", "worker", "mysql", "redis"):
            self.assertIn("healthcheck", services[name])
        for service in services.values():
            self.assertTrue(all(v["type"] == "volume" for v in service.get("volumes", [])))
        for name in ("worker", "api"):
            mounts = {m["target"]: m for m in services[name]["volumes"]}
            self.assertTrue(mounts["/models"]["read_only"])
            self.assertEqual(mounts["/data"]["source"], "storage")
            self.assertNotIn("/run/db-keys", mounts)
            self.assertNotIn("/run/accounts", mounts)
            self.assertEqual(services[name]["depends_on"]["init"]["condition"], "service_completed_successfully")
        self.assertEqual(services["worker"]["depends_on"]["models"]["condition"], "service_completed_successfully")
        self.assertEqual(services["worker"]["environment"]["PDF_OCR_DEVICE"], "cpu")
        for model in json.loads(prepare_models.MANIFEST.read_text(encoding="utf-8")).values():
            self.assertIn("/models/" + model["file"], services["worker"]["environment"].values())
