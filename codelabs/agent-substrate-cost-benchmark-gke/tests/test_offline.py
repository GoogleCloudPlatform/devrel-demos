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

"""Offline unit tests for Episode 3 agent, in-cluster mTLS gateway, and manifests."""

import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gateway"))
sys.path.insert(0, str(ROOT / "agent" / "seed_repo"))

import billing  # noqa: E402
import gateway  # noqa: E402


class BillingSeedTests(unittest.TestCase):
  def test_billing_post_inc101_rules_pass(self):
    res = billing.run_self_check()
    self.assertTrue(res["passed"])
    self.assertEqual(res["checked_cases"], 6)
    self.assertEqual(billing.calculate_discount_cents(10000, "pro"), 1000)
    self.assertEqual(billing.calculate_discount_cents(5000, "enterprise"), 750)


class GatewayRoutingAndSecurityTests(unittest.TestCase):
  def test_parse_actor_route_allows_known_paths_and_blocks_ssrf_traversal(self):
    self.assertEqual(gateway.parse_actor_route("/actors/eng-01/triage"), ("eng-01", "/triage"))
    self.assertEqual(gateway.parse_actor_route("/actors/eng-24/state?x=1"), ("eng-24", "/state"))
    self.assertEqual(gateway.parse_actor_route("/actors/dev-alice/chat"), ("dev-alice", "/chat"))
    # Reject path traversal, unknown endpoints, and invalid actor IDs
    self.assertIsNone(gateway.parse_actor_route("/actors/eng-01/admin"))
    self.assertIsNone(gateway.parse_actor_route("/actors/../kube-system/state"))
    self.assertIsNone(gateway.parse_actor_route("/actors/ENG_BAD/triage"))
    self.assertIsNone(gateway.parse_actor_route("/other/eng-01/triage"))

  def test_gateway_reaper_async_idle_and_sync_eviction_override(self):
    calls = []
    done_evt = threading.Event()

    def fake_suspend(actor: str, mode: str) -> bool:
      calls.append((actor, mode))
      if len(calls) >= 2:
        done_evt.set()
      return True

    st = gateway.GatewayState(
        atespace="triage-bench",
        idle_after=0.05,
        suspend_mode="async",
        suspend_fn=fake_suspend,
    )

    # Normal request: after idle_after, reaper must suspend with configured async mode
    st.record_request_start("eng-01")
    st.record_request_end("eng-01", 200, eviction_pending=False)
    time.sleep(0.08)
    reaped = st.reap_idle_once()
    self.assertEqual(reaped, 1)

    # Eviction signal: MUST force --mode=sync even when gateway is configured for async!
    st.record_request_start("eng-02")
    st.record_request_end("eng-02", 200, eviction_pending=True)
    self.assertTrue(done_evt.wait(timeout=3.0), f"Expected 2 suspends, got {calls}")
    self.assertIn(("eng-01", "async"), calls)
    self.assertIn(("eng-02", "sync"), calls)

    # Metrics MUST NOT leak high-cardinality actor IDs
    metrics_txt = st.prometheus_metrics()
    self.assertIn('triage_gateway_requests_total{outcome="200"} 2', metrics_txt)
    self.assertNotIn("eng-01", metrics_txt)
    self.assertNotIn("eng-02", metrics_txt)

  def test_gateway_reaps_non_503_errors_and_handles_suspend_exceptions(self):
    calls = []
    done_evt = threading.Event()

    def flaky_suspend(actor: str, mode: str) -> bool:
      calls.append((actor, mode))
      done_evt.set()
      raise RuntimeError("simulated kubectl-ate timeout")

    st = gateway.GatewayState(
        atespace="triage-bench",
        idle_after=0.05,
        suspend_mode="async",
        suspend_fn=flaky_suspend,
    )

    # HTTP 500 still resumed the actor -> MUST be marked for idle suspend
    st.record_request_start("eng-03")
    st.record_request_end("eng-03", 500, eviction_pending=False)
    # HTTP 503 means actor was never resumed -> MUST NOT be marked for idle suspend
    st.record_request_start("eng-04")
    st.record_request_end("eng-04", 503, eviction_pending=False)

    time.sleep(0.08)
    reaped = st.reap_idle_once()
    self.assertEqual(reaped, 1)
    self.assertTrue(done_evt.wait(timeout=3.0))
    # Give finally block a moment to update counters after raising
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
      stats = st.stats_dict()
      if any(s["status"] == "error" for s in stats["suspends"]):
        break
      time.sleep(0.02)

    self.assertEqual(calls, [("eng-03", "async")])
    stats = st.stats_dict()
    self.assertIn(
        {"mode": "async", "reason": "idle_timeout", "status": "error", "count": 1},
        stats["suspends"],
    )

  def test_gateway_http_endpoints_and_503_counting(self):
    st = gateway.GatewayState(
        atespace="triage-bench",
        idle_after=30.0,
        suspend_mode="sync",
        suspend_fn=lambda a, m: True,
    )

    def fake_forward(actor, path, method, body):
      del path, method, body
      if actor == "eng-02":
        return 503, "text/plain", b"no worker has room for the actor"
      return 200, "application/json", json.dumps({"boot_id": "abcd1234", "eviction_pending": False}).encode()

    srv = gateway.ThreadingHTTPServer(("127.0.0.1", 0), gateway.make_handler(st, fake_forward))
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
      conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
      conn.request("POST", "/actors/eng-01/triage", body=b'{"case_id":"INC-1"}')
      r1 = conn.getresponse()
      self.assertEqual(r1.status, 200)
      r1.read()

      conn.request("POST", "/actors/eng-02/triage", body=b"{}")
      r2 = conn.getresponse()
      self.assertEqual(r2.status, 503)
      r2.read()

      conn.request("GET", "/stats")
      r3 = conn.getresponse()
      self.assertEqual(r3.status, 200)
      stats = json.loads(r3.read().decode())
      self.assertEqual(stats["requests"]["200"], 1)
      self.assertEqual(stats["requests"]["503"], 1)
      actors_by_name = {a["name"]: a for a in stats["actors"]}
      self.assertEqual(actors_by_name["eng-01"]["state"], "warm_idle")
      self.assertEqual(actors_by_name["eng-02"]["state"], "saturated_503")

      conn.request("GET", "/")
      r_ui = conn.getresponse()
      self.assertEqual(r_ui.status, 200)
      ui_html = r_ui.read().decode()
      self.assertIn("Live 24-Actor Fleet Visualizer", ui_html)
      self.assertNotIn("innerHTML", ui_html)

      conn.request("GET", "/metrics")
      r4 = conn.getresponse()
      self.assertEqual(r4.status, 200)
      metrics = r4.read().decode()
      self.assertIn('triage_gateway_requests_total{outcome="503"} 1', metrics)
      self.assertNotIn("eng-01", metrics)
      self.assertNotIn("eng-02", metrics)
      conn.close()
    finally:
      srv.shutdown()
      srv.server_close()


class ManifestSanityTests(unittest.TestCase):
  def test_manifests_and_references_exist_and_avoid_deprecated_patterns(self):
    expected_files = [
        "manifests/workerpool-pilot.yaml.tmpl",
        "manifests/actor-template-pilot.yaml.tmpl",
        "manifests/gateway.yaml.tmpl",
        "manifests/egress-policy.yaml",
        "manifests/namespace-policy.yaml",
        "manifests/token-refresher.yaml.tmpl",
        "reference/actor-template-dense.yaml.tmpl",
        "reference/workerpool-dense.yaml.tmpl",
        "reference/computeclass-gvisor.yaml",
        "reference/standby-capacity-buffer.yaml",
        "reference/gmp-cluster-rules.yaml",
    ]
    for rel in expected_files:
      p = ROOT / rel
      self.assertTrue(p.is_file(), f"Missing {rel}")
      txt = p.read_text(encoding="utf-8")
      self.assertNotIn(":latest", txt, f"Mutable :latest in {rel}")
      self.assertNotIn("readyz:", txt, f"Obsolete readyz field in {rel}")
      self.assertNotIn("podFamily", txt, f"Unsupported podFamily in {rel}")
      self.assertNotIn("e2-standard", txt, f"Unsupported e2 machine type in {rel}")


if __name__ == "__main__":
  unittest.main()
