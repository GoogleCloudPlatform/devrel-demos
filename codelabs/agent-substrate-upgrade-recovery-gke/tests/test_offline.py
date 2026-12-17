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

"""Offline unit tests for agent-substrate-upgrade-recovery-gke sample repo."""

import glob
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import urllib.request

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "reference"))

import idle_gateway  # noqa: E402


class SeedRepoTests(unittest.TestCase):
  def test_seed_billing_has_intentional_boundary_bug(self):
    spec = importlib.util.spec_from_file_location(
        "seed_billing", ROOT / "agent" / "seed_repo" / "billing.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    result = mod.run_self_check()
    self.assertFalse(result["passed"])
    self.assertEqual(result["total"], 3)
    self.assertEqual(len(result["failures"]), 1)
    self.assertEqual(result["failures"][0]["case"], "pro_boundary_100")


class AgentSafetyTests(unittest.TestCase):
  def _load_agent_module(self, workspace_dir: Path):
    fake_google = types.ModuleType("google")
    fake_adk = types.ModuleType("google.adk")
    fake_adk_models = types.ModuleType("google.adk.models")
    fake_oauth2 = types.ModuleType("google.oauth2")
    fake_creds = types.ModuleType("google.oauth2.credentials")

    class _Dummy:
      def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    fake_adk.Agent = _Dummy
    fake_adk_models.Gemini = _Dummy
    fake_creds.Credentials = _Dummy
    fake_stubs = {
        "google": fake_google,
        "google.adk": fake_adk,
        "google.adk.models": fake_adk_models,
        "google.oauth2": fake_oauth2,
        "google.oauth2.credentials": fake_creds,
    }
    with mock.patch.dict(sys.modules, fake_stubs), mock.patch.dict(
        os.environ, {"WORKSPACE_DIR": str(workspace_dir)}
    ):
      spec = importlib.util.spec_from_file_location(
          "triage_agent_under_test", ROOT / "agent" / "agent.py"
      )
      mod = importlib.util.module_from_spec(spec)
      spec.loader.exec_module(mod)
      return mod

  def test_check_external_url_blocks_non_https_and_unlisted_urls(self):
    with tempfile.TemporaryDirectory() as tmp:
      mod = self._load_agent_module(Path(tmp))
      with mock.patch.object(
          mod.urllib.request, "urlopen", side_effect=AssertionError("must not call urlopen")
      ):
        for bad in (
            "file:///etc/passwd",
            "http://api.github.com/zen",
            "https://169.254.169.254/latest/meta-data/",
            "https://example.com/probe",
        ):
          res = mod.check_external_url(bad)
          self.assertFalse(res["ok"], msg=f"expected rejection for {bad}")
          self.assertEqual(res["status"], 400)

  def test_check_external_url_allows_canonical_github_zen(self):
    with tempfile.TemporaryDirectory() as tmp:
      mod = self._load_agent_module(Path(tmp))

      class _FakeResp:
        status = 200

        def read(self, n=-1):
          del n
          return b"Mind your words, they are important."

        def __enter__(self):
          return self

        def __exit__(self, *args):
          return False

      with mock.patch.object(
          mod.urllib.request, "urlopen", return_value=_FakeResp()
      ) as mocked_open:
        res = mod.check_external_url(" https://api.github.com/zen ")
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], 200)
        self.assertEqual(res["url"], "https://api.github.com/zen")
        req = mocked_open.call_args[0][0]
        self.assertEqual(req.full_url, "https://api.github.com/zen")

  def test_run_repo_check_handles_syntax_error_gracefully(self):
    with tempfile.TemporaryDirectory() as tmp:
      ws = Path(tmp)
      repo = ws / "repo"
      repo.mkdir(parents=True)
      (repo / "billing.py").write_text("def broken(:\n", encoding="utf-8")
      mod = self._load_agent_module(ws)
      res = mod.run_repo_check()
      self.assertFalse(res["passed"])
      self.assertIn("SyntaxError", res["error"])


class IdleGatewayTests(unittest.TestCase):
  def setUp(self):
    self.tmpdir = tempfile.TemporaryDirectory()
    self.log_path = Path(self.tmpdir.name) / "kubectl.log"
    self.stub_kubectl = Path(self.tmpdir.name) / "kubectl"
    self.stub_kubectl.write_text(
        f'#!/usr/bin/env bash\necho "$*" >> "{self.log_path}"\nexit 0\n',
        encoding="utf-8",
    )
    self.stub_kubectl.chmod(0o755)

    self.backend_response = {"boot_id": "abcd1234", "eviction_pending": False}

    parent = self

    class MockActorHandler(BaseHTTPRequestHandler):
      def log_message(self, fmt, *args):
        del fmt, args

      def do_GET(self):  # noqa: N802
        body = json.dumps(parent.backend_response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

      def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        self.do_GET()

    self.mock_actor = HTTPServer(("127.0.0.1", 0), MockActorHandler)
    self.actor_port = self.mock_actor.server_address[1]
    self.mock_thread = threading.Thread(
        target=self.mock_actor.serve_forever, daemon=True
    )
    self.mock_thread.start()

    self.manager = idle_gateway.ActorLifecycleManager(
        atespace="triage-lab",
        actor_ports={"dev-alice": self.actor_port},
        idle_after=0.35,
        suspend_mode="async",
        kubectl_bin=str(self.stub_kubectl),
        reap_interval=0.1,
    )
    self.manager.start()
    self.gw = idle_gateway.ThreadingHTTPServer(
        ("127.0.0.1", 0), idle_gateway.make_handler(self.manager)
    )
    self.gw_port = self.gw.server_address[1]
    self.gw_thread = threading.Thread(target=self.gw.serve_forever, daemon=True)
    self.gw_thread.start()

  def tearDown(self):
    self.gw.shutdown()
    self.gw.server_close()
    self.manager.stop()
    self.mock_actor.shutdown()
    self.mock_actor.server_close()
    self.tmpdir.cleanup()

  def test_healthz_and_idle_auto_suspend(self):
    with urllib.request.urlopen(
        f"http://127.0.0.1:{self.gw_port}/healthz", timeout=3
    ) as resp:
      data = json.loads(resp.read())
      self.assertEqual(data["status"], "ok")
      self.assertEqual(data["atespace"], "triage-lab")

    with urllib.request.urlopen(
        f"http://127.0.0.1:{self.gw_port}/actors/dev-alice/state", timeout=3
    ) as resp:
      body = json.loads(resp.read())
      self.assertEqual(body["boot_id"], "abcd1234")

    # Wait past idle_after (0.35s) and verify kubectl ate suspend was invoked.
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
      if self.log_path.exists() and "suspend actor dev-alice -a triage-lab" in self.log_path.read_text():
        break
      time.sleep(0.05)
    self.assertTrue(self.log_path.exists())
    self.assertIn(
        "ate suspend actor dev-alice -a triage-lab",
        self.log_path.read_text(encoding="utf-8"),
    )

  def test_eviction_pending_triggers_immediate_sync_suspend(self):
    self.backend_response = {"boot_id": "abcd1234", "eviction_pending": True}
    with urllib.request.urlopen(
        f"http://127.0.0.1:{self.gw_port}/actors/dev-alice/state", timeout=3
    ) as resp:
      self.assertEqual(resp.status, 200)

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
      if self.log_path.exists() and "--mode=sync" in self.log_path.read_text():
        break
      time.sleep(0.05)
    self.assertTrue(self.log_path.exists())
    self.assertIn(
        "ate suspend actor dev-alice -a triage-lab --mode=sync",
        self.log_path.read_text(encoding="utf-8"),
    )


class ScriptAndSyntaxTests(unittest.TestCase):
  def test_all_python_files_compile(self):
    for py_path in sorted(ROOT.rglob("*.py")):
      compile(py_path.read_text(encoding="utf-8"), str(py_path), "exec")

  def test_all_shell_scripts_pass_bash_n_and_bash32_heredoc_rule(self):
    for sh_path in sorted(glob.glob(str(ROOT / "scripts" / "*.sh"))):
      proc = subprocess.run(
          ["bash", "-n", sh_path], capture_output=True, text=True, check=False
      )
      self.assertEqual(proc.returncode, 0, msg=f"{sh_path}: {proc.stderr}")
      text = Path(sh_path).read_text(encoding="utf-8")
      self.assertIsNone(
          re.search(r'\$\([^)\n]*<<-?\s*[\'"]?[A-Za-z_]', text),
          msg=f"Bash 3.2 incompatible heredoc-in-$() found in {sh_path}",
      )

  def test_starter_is_v1_and_reference_overrides_uvicorn_handle_exit(self):
    """Ensure starter agent/ is v1 with no pre-baked gateway/ while reference/ holds solutions."""
    self.assertFalse((ROOT / "agent" / "server.py").exists())
    self.assertFalse((ROOT / "agent" / "Dockerfile.v2").exists())
    self.assertFalse((ROOT / "gateway").exists())
    self.assertTrue((ROOT / "reference" / "idle_gateway.py").is_file())
    v1_df = (ROOT / "agent" / "Dockerfile").read_text(encoding="utf-8")
    self.assertIn('"uvicorn"', v1_df)
    server_src = (ROOT / "reference" / "server.py").read_text(encoding="utf-8")
    self.assertIn("def handle_exit(", server_src)
    self.assertNotIn("install_signal_handlers", server_src)

  def test_v2_sigterm_handler_contract_stays_alive(self):
    """Verify the SIGTERM handler pattern keeps PID 1 alive and writes eviction marker."""
    with tempfile.TemporaryDirectory() as tmp:
      probe = (
          "import json, pathlib, signal, sys, time\n"
          f"marker = pathlib.Path({tmp!r}) / '.eviction-pending'\n"
          "def h(s, f):\n"
          "  marker.write_text(json.dumps({'eviction_pending': True}))\n"
          "  print('SIGNAL_HANDLED', flush=True)\n"
          "signal.signal(signal.SIGTERM, h)\n"
          "print('READY', flush=True)\n"
          "time.sleep(5)\n"
      )
      proc = subprocess.Popen(
          [sys.executable, "-c", probe],
          stdout=subprocess.PIPE,
          stderr=subprocess.PIPE,
          text=True,
      )
      try:
        self.assertEqual(proc.stdout.readline().strip(), "READY")
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.stdout.readline().strip(), "SIGNAL_HANDLED")
        time.sleep(0.2)
        self.assertIsNone(proc.poll(), "PID 1 must remain alive after SIGTERM")
        data = json.loads((Path(tmp) / ".eviction-pending").read_text())
        self.assertTrue(data["eviction_pending"])
      finally:
        proc.kill()
        proc.wait(timeout=3)
        proc.stdout.close()
        proc.stderr.close()


if __name__ == "__main__":
  unittest.main()
