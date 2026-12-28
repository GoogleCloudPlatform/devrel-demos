# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Offline unit tests for Episode 4 (agent-substrate-coding-fleet-gke)."""

import base64
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

LAB_DIR = Path(__file__).resolve().parent.parent


def _load_module(name: str, rel_path: str):
  spec = importlib.util.spec_from_file_location(name, LAB_DIR / rel_path)
  mod = importlib.util.module_from_spec(spec)
  assert spec.loader is not None
  spec.loader.exec_module(mod)
  return mod


class SeedRepoAndRunnerTests(unittest.TestCase):
  def setUp(self):
    self.tmp = Path(tempfile.mkdtemp(prefix="ep4-repo-"))
    self.repo = self.tmp / "repo"
    shutil.copytree(LAB_DIR / "agent" / "seed_repo", self.repo)

  def tearDown(self):
    shutil.rmtree(self.tmp, ignore_errors=True)

  def test_seed_repo_bugs_fail_initially(self):
    for mod in ("billing", "tax", "discount"):
      proc = subprocess.run(
          [sys.executable, str(self.repo / "test_suite.py"), mod],
          cwd=str(self.repo),
          capture_output=True,
          text=True,
          check=False,
      )
      self.assertNotEqual(proc.returncode, 0, f"Expected {mod} bug to fail before patch")

  def test_deterministic_fixes_make_all_suites_pass(self):
    # Apply the exact same replacements declared in agent/app.py MODULE_FIXES.
    src_b = (self.repo / "billing.py").read_text(encoding="utf-8")
    (self.repo / "billing.py").write_text(
        src_b.replace("if subtotal_cents > 10000:", "if subtotal_cents >= 10000:"),
        encoding="utf-8",
    )
    src_t = (self.repo / "tax.py").read_text(encoding="utf-8")
    (self.repo / "tax.py").write_text(
        src_t.replace(
            "  _ = (Decimal, ROUND_HALF_UP)\n  return (amount_cents * rate_bps) // 10000",
            "  raw = (Decimal(amount_cents) * Decimal(rate_bps)) / Decimal(10000)\n"
            "  return int(raw.quantize(Decimal('1'), rounding=ROUND_HALF_UP))",
        ),
        encoding="utf-8",
    )
    src_d = (self.repo / "discount.py").read_text(encoding="utf-8")
    (self.repo / "discount.py").write_text(
        src_d.replace("return subtotal_cents - credit_cents", "return max(0, subtotal_cents - credit_cents)"),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(self.repo / "test_suite.py"), "all"],
        cwd=str(self.repo),
        capture_output=True,
        text=True,
        check=False,
    )
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

  def test_runner_cgroup_reader_does_not_crash(self):
    runner = _load_module("test_runner_mod", "test-runner/runner.py")
    stats = runner.read_cgroup_stats()
    self.assertIn("cgroup_version", stats)
    self.assertIn("memory_max_bytes", stats)
    self.assertIn("oom_kills", stats)


class FleetGatewayTests(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.gw = _load_module("fleet_gateway_mod", "gateway/gateway.py")

  def test_parse_actor_route_ssrf_and_allowlist(self):
    self.assertEqual(self.gw.parse_actor_route("/actors/coder-inc-201/solve"), ("coder-inc-201", "/solve"))
    self.assertEqual(self.gw.parse_actor_route("/actors/coder-inc-201/oom-test?x=1"), ("coder-inc-201", "/oom-test"))
    self.assertEqual(self.gw.parse_actor_route("/actors/coder-inc-201/upload-gcs"), ("coder-inc-201", "/upload-gcs"))
    self.assertIsNone(self.gw.parse_actor_route("/actors/coder-inc-201/admin"))
    self.assertIsNone(self.gw.parse_actor_route("/actors/../ate-system/state"))
    self.assertIsNone(self.gw.parse_actor_route("/actors/BAD_NAME/state"))

  def test_eviction_pending_forces_sync_suspend_and_bounded_metrics(self):
    calls = []

    def fake_suspend(actor, mode):
      calls.append((actor, mode))
      return True

    state = self.gw.FleetGatewayState(
        atespace="coding-fleet",
        idle_after=0.0,
        suspend_mode="async",
        suspend_fn=fake_suspend,
    )
    state.record_request_start("coder-inc-201")
    state.record_request_end(
        "coder-inc-201",
        "/solve",
        200,
        doc={
            "runtime_hint": "microvm",
            "kernel_release": "6.12.9-kata",
            "boot_id": "abc12345",
            "ticket": "INC-201",
            "module": "billing",
            "tests_passed": True,
            "oom_isolated": True,
            "pr_sub": "actor/coding-fleet/coder-inc-201",
            "jwt_kid": "kid-old-123456",
            "gcs_status": 200,
            "eviction_pending": True,
        },
        latency_ms=42.5,
    )
    # Wait briefly for background suspend pool
    for _ in range(20):
      if calls:
        break
      time.sleep(0.05)
    self.assertEqual(calls, [("coder-inc-201", "sync")])

    metrics = state.prometheus_metrics()
    self.assertIn('fleet_gateway_requests_total{outcome="2xx"} 1', metrics)
    self.assertIn("fleet_gateway_oom_isolated_total 1", metrics)
    self.assertIn('fleet_gateway_gcs_uploads_total{status="200"} 1', metrics)
    # Cardinality guardrail: never leak actor names or kids into Prometheus labels!
    self.assertNotIn("coder-inc-201", metrics)
    self.assertNotIn("kid-old-123456", metrics)

  def test_dashboard_html_has_zero_innerhtml_and_zero_external_cdn(self):
    html = (LAB_DIR / "gateway" / "dashboard.html").read_text(encoding="utf-8")
    self.assertNotIn("innerHTML", html)
    self.assertNotIn("https://cdn.", html)
    self.assertNotIn("fonts.googleapis.com", html)


class PrGateJwtTests(unittest.TestCase):
  @staticmethod
  def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

  def _make_es256_jwk_and_signer(self, kid: str):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_numbers()
    jwk = {
        "kty": "EC",
        "crv": "P-256",
        "use": "sig",
        "alg": "ES256",
        "kid": kid,
        "x": self._b64u(pub.x.to_bytes(32, "big")),
        "y": self._b64u(pub.y.to_bytes(32, "big")),
    }

    def sign(claims: dict) -> str:
      hdr = self._b64u(json.dumps({"typ": "JWT", "alg": "ES256", "kid": kid}).encode("utf-8"))
      pld = self._b64u(json.dumps(claims).encode("utf-8"))
      signing_input = f"{hdr}.{pld}".encode("ascii")
      der_sig = priv.sign(signing_input, ec.ECDSA(hashes.SHA256()))
      r, s = utils.decode_dss_signature(der_sig)
      raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
      return f"{hdr}.{pld}.{self._b64u(raw_sig)}"

    return jwk, sign

  def test_es256_verify_rotation_and_rejections(self):
    try:
      import cryptography  # noqa: F401
    except ImportError:
      self.skipTest("cryptography package not installed in local test interpreter")

    pr_gate = _load_module("pr_gate_mod", "pr-gate/pr_gate.py")
    jwk_old, sign_old = self._make_es256_jwk_and_signer("kid-v1-alpha")
    jwk_new, sign_new = self._make_es256_jwk_and_signer("kid-v2-beta")
    current_jwks = {"keys": [jwk_old]}

    verifier = pr_gate.ActorJwtVerifier(
        expected_issuer="https://idp.ate-system.svc",
        expected_audience="https://pr-gate.coding-fleet.svc",
        jwks_fetcher=lambda: current_jwks,
        min_refetch_interval=0.0,
    )
    now = time.time()
    base_claims = {
        "iss": "https://idp.ate-system.svc",
        "sub": "actor/coding-fleet/coder-inc-201",
        "aud": ["https://pr-gate.coding-fleet.svc"],
        "iat": int(now),
        "nbf": int(now - 60),
        "exp": int(now + 300),
        "actor.ate.dev": {"atespace": "coding-fleet", "actorName": "coder-inc-201", "actorUID": "uid-1"},
    }

    # 1. Valid ES256 Actor JWT accepted
    hdr, claims = verifier.verify(sign_old(base_claims), now_ts=now)
    self.assertEqual(hdr["kid"], "kid-v1-alpha")
    self.assertEqual(claims["sub"], "actor/coding-fleet/coder-inc-201")

    # 2. worker-for-actor/* impersonation MUST be rejected
    worker_claims = dict(base_claims, sub="worker-for-actor/coding-fleet/coder-inc-201")
    with self.assertRaisesRegex(ValueError, "worker-for-actor"):
      verifier.verify(sign_old(worker_claims), now_ts=now)

    # 3. Wrong audience rejected
    bad_aud = dict(base_claims, aud=["https://wrong.example.com"])
    with self.assertRaisesRegex(ValueError, "Audience"):
      verifier.verify(sign_old(bad_aud), now_ts=now)

    # 4. Zero-downtime key rotation: publish new key in JWKS -> verifier refetches and accepts new kid
    current_jwks["keys"] = [jwk_old, jwk_new]
    hdr2, _ = verifier.verify(sign_new(base_claims), now_ts=now)
    self.assertEqual(hdr2["kid"], "kid-v2-beta")


class ManifestsAndTasksValidationTests(unittest.TestCase):
  def test_tasks_json_schema(self):
    tasks = json.loads((LAB_DIR / "reference" / "tasks.json").read_text(encoding="utf-8"))
    self.assertEqual(len(tasks), 3)
    self.assertEqual([t["actor"] for t in tasks], ["coder-inc-201", "coder-inc-202", "coder-inc-203"])
    self.assertEqual([t["body"]["module"] for t in tasks], ["billing", "tax", "discount"])

  def test_shell_scripts_syntax(self):
    for name in ("bootstrap.sh", "deploy-base.sh", "cleanup.sh"):
      proc = subprocess.run(
          ["bash", "-n", str(LAB_DIR / "scripts" / name)],
          capture_output=True,
          text=True,
          check=False,
      )
      self.assertEqual(proc.returncode, 0, f"{name}: {proc.stderr}")

  def test_agent_patch_allowlist_blocks_path_traversal(self):
    src = (LAB_DIR / "agent" / "app.py").read_text(encoding="utf-8")
    self.assertIn("ALLOWED_TICKET_PATCHES", src)
    self.assertIn("def _resolve_patch_file", src)
    try:
      import fastapi  # noqa: F401
      import uvicorn  # noqa: F401
    except ImportError:
      return
    agent_mod = _load_module("ep4_agent_mod", "agent/app.py")
    name, path = agent_mod._resolve_patch_file("INC-201")
    self.assertEqual(name, "INC-201.patch")
    self.assertEqual(path.name, "INC-201.patch")
    with self.assertRaises(agent_mod.HTTPException) as ctx:
      agent_mod._resolve_patch_file("../../etc/passwd")
    self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
  unittest.main()
