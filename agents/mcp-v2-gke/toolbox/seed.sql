-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     http://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

-- The runbook database behind MCP Toolbox: 12 runbooks for the fleet
-- (gemma-serve, chat-api, loadgen) and 30 past incidents.
--
-- make seed runs this file with psql as the built-in postgres user:
--   psql -v ON_ERROR_STOP=1 -v iam_user=DATABASE_USER -f seed.sql
-- iam_user is the database user of the toolbox service account, which gets
-- SELECT and nothing else. Running it again is safe: the tables are created if
-- they are missing, and their rows are replaced in one transaction, so readers
-- see either the old rows or the new ones.
--
-- The rows describe how to investigate, never the answer: no runbook or
-- incident names the setting a current fault changed or the counts of a log
-- burst.

\set ON_ERROR_STOP on

\if :{?iam_user}
\else
DO $$ BEGIN RAISE EXCEPTION 'set the database user that gets read access: psql -v iam_user=NAME'; END $$;
\endif

BEGIN;

CREATE TABLE IF NOT EXISTS runbooks (
  id            text PRIMARY KEY,
  title         text NOT NULL,
  symptoms      text NOT NULL,
  preconditions text NOT NULL,
  action        text NOT NULL,
  steps         text NOT NULL
);

CREATE TABLE IF NOT EXISTS incidents (
  id          text PRIMARY KEY,
  service     text NOT NULL,
  started_at  timestamptz NOT NULL,
  resolved_at timestamptz,
  summary     text NOT NULL,
  root_cause  text NOT NULL,
  runbook_id  text REFERENCES runbooks (id)
);

CREATE INDEX IF NOT EXISTS incidents_service_started_at ON incidents (service, started_at DESC);

DELETE FROM incidents;
DELETE FROM runbooks;

INSERT INTO runbooks (id, title, symptoms, preconditions, action, steps) VALUES
(
  'RB-101',
  'Model server pod stuck in Pending',
  'gemma-serve has no ready replica and its pod stays Pending. Pod events report that the L4 node pool could not add a node (resource unavailability in a zone, or GPU quota used up). chat-api answers 502 because no model server is running.',
  '1. No gemma-serve pod is running. 2. The L4 node pool has no node, or its only node is NotReady.',
  'Let the cluster autoscaler retry in the other zones of the L4 node pool. If no zone has L4 capacity, wait, or serve from another accelerator. Do not roll back: the model server revision is not the cause.',
  '1. get_pod_status(service=gemma-serve): the pod is Pending and has no node. 2. Read the pod events for scale-up failures and their zones. 3. Check which zones the L4 node pool may use and its node limit. 4. Wait for the autoscaler or add capacity in another zone. 5. When the pod runs and the model has loaded, check get_service_health(service=gemma-serve).'
),
(
  'RB-102',
  'Model server crash loop: GPU out of memory at startup',
  'gemma-serve restarts while starting. Its logs report CUDA out of memory, or that the KV cache does not fit in GPU memory. Readiness never passes and the pod goes into CrashLoopBackOff.',
  '1. The crash loop started with a gemma-serve rollout. 2. That rollout changed a setting or image that needs more GPU memory, such as a longer context length or a lower memory headroom.',
  'Roll back gemma-serve to the last revision that started: create_change_plan(service=gemma-serve, action=rollback), review the diff, then apply_change_plan with approval.',
  '1. get_pod_status(service=gemma-serve): restarts and the last termination reason. 2. list_rollouts(service=gemma-serve): compare the image, args and env of the current and previous revision. 3. Plan the rollback with create_change_plan(action=rollback). 4. apply_change_plan(plan_ref); a human approves. 5. Wait for the model to load, then confirm the pod is ready.'
),
(
  'RB-103',
  'Model server slow to become ready after a restart',
  'gemma-serve is Running but not Ready for several minutes after a restart, a rollout or a node change. chat-api answers 502 in the meantime. The logs show the model weights downloading or loading.',
  '1. The pod restarted recently. 2. The logs show no crash and no GPU memory error.',
  'Wait for the model to load; no change is needed. A rollback would restart the load and make the outage longer. If restarts are frequent, keep the weights in a cache that survives restarts.',
  '1. get_pod_status(service=gemma-serve): ready is false and the restart is recent. 2. Read the startup probe status and the logs for download or load progress. 3. Do not roll back while the model loads. 4. When the pod is ready, check get_service_health(service=gemma-serve) over a short window, because a longer window still includes the 502 period.'
),
(
  'RB-104',
  'Model server latency regression after rollout',
  'gemma-serve p95 latency is over its SLO, or climbing, and requests wait in the queue (queue depth grows). chat-api responses are slow. The slowdown started soon after a new gemma-serve revision rolled out.',
  '1. The previous gemma-serve revision ran healthy, with p95 under the SLO and no waiting requests, for at least 10 minutes before the rollout. 2. The GPU node fits a Recreate: gemma-serve uses the Recreate strategy on a node pool with one L4 node, so the old pod stops before the new one starts. The L4 node must be Ready, with no other workload holding its GPU.',
  'Roll back gemma-serve to the previous revision: create_change_plan(service=gemma-serve, action=rollback) with target_revision set to the previous revision, review the plan diff, then apply_change_plan(plan_ref) and approve it when asked.',
  '1. get_service_health(service=gemma-serve): confirm p95, queue depth and the current revision. 2. list_rollouts(service=gemma-serve): find the current and previous revisions and when each started, and compare their args and env. 3. Check both preconditions; if either fails, stop and escalate instead of rolling back. 4. create_change_plan(service=gemma-serve, action=rollback, target_revision=PREVIOUS). 5. apply_change_plan(plan_ref); a human approves. 6. Expect chat-api to answer 502 until the model has reloaded, because Recreate stops the old pod first. 7. Once the model is ready, check get_service_health(service=gemma-serve) again: p95 under the SLO and no waiting requests.'
),
(
  'RB-105',
  'L4 capacity planning for the model server',
  'Planning question: can the model server take more traffic? At peak, requests wait in the vLLM queue, and p95 latency grows with load while GPU KV cache usage is high.',
  '1. No rollout or fault is in progress, so the numbers reflect normal traffic.',
  'One gemma-serve replica runs at most --max-num-seqs sequences at once; requests above that wait in the queue and p95 grows. The L4 node pool allows one node with one GPU, so there is no room for a second replica. To serve more, raise the node pool limit and add replicas, or move to a larger GPU. Raising --max-num-seqs helps only while the KV cache has free space.',
  '1. get_service_health(service=gemma-serve): running requests, waiting requests (queue depth) and KV cache usage. 2. list_rollouts(service=gemma-serve): read --max-num-seqs from the current revision. 3. Compare the running requests at today''s traffic with --max-num-seqs; if the target traffic needs more concurrent sequences than that, the extra requests queue. 4. Check the node limit of the L4 node pool. 5. Report the limiting factor and what it would take to lift it.'
),
(
  'RB-106',
  'Model server latency under a traffic spike',
  'gemma-serve p95 latency is over its SLO and requests wait in the queue while the request rate is well above its usual level.',
  '1. No gemma-serve rollout happened in the last two hours. 2. The request rate is well above its usual level, for example because the load generator concurrency was raised.',
  'Bring the load back to its usual level, for example with create_change_plan(service=loadgen, action=set_env) for its concurrency and apply_change_plan with approval, or add capacity (RB-105). Do not roll back the model server: its revision is not the cause.',
  '1. get_service_health for gemma-serve and loadgen: compare the request rate with its usual level. 2. list_rollouts(service=gemma-serve): confirm that no rollout happened in the last two hours. 3. list_rollouts(service=loadgen): look for a concurrency change. 4. Plan and apply the load reduction with approval. 5. Check p95 and queue depth again.'
),
(
  'RB-201',
  'chat-api memory growth and OOMKilled restarts',
  'chat-api pods restart with the reason OOMKilled. Memory climbs to the container limit between restarts, and the restart count keeps growing. loadgen sees connection errors or 5xx responses.',
  '1. The OOMKilled restarts started after a chat-api rollout: the first OOMKilled comes after the rollout started. 2. The same rollout did not lower the memory limit.',
  'Roll back chat-api to the previous revision: create_change_plan(service=chat-api, action=rollback), review the diff, then apply_change_plan with approval. If the rollout lowered the memory limit instead, restore the limit in the manifest.',
  '1. get_pod_status(service=chat-api): restarts, last_termination.reason OOMKilled and when it happened. 2. list_rollouts(service=chat-api): compare the image, args and env of the current and previous revision, and note when each started. 3. Name the setting that changed between them. 4. Plan the rollback and apply it with approval. 5. Confirm the restarts stop and memory stays flat.'
),
(
  'RB-202',
  'chat-api returns 502 or 504 from the model server',
  'The chat-api error rate is up with HTTP 502 or 504 responses. The errors come from its upstream calls to gemma-serve, which is not ready or answers slowly.',
  '1. chat-api pods are healthy, with no recent restarts. 2. The errors are upstream failures, not errors in chat-api itself.',
  'Treat gemma-serve as the cause and follow the runbook that matches its state: RB-101 when its pod is Pending, RB-103 while it loads, RB-104 after a rollout made it slow. Do not restart chat-api.',
  '1. get_service_health(service=chat-api): error rate. 2. get_pod_status(service=chat-api): no restarts. 3. get_service_health(service=gemma-serve) and get_pod_status(service=gemma-serve). 4. Pick the model server runbook that matches.'
),
(
  'RB-203',
  'chat-api pods not ready after a deploy',
  'New chat-api pods fail readiness or crash at start, the rollout does not finish, and the old pods keep serving. The new pods log a configuration error.',
  '1. A chat-api rollout is in progress. 2. Its new pods never became ready.',
  'Roll back the stuck rollout: create_change_plan(service=chat-api, action=rollback) and apply_change_plan with approval. Fix the configuration before the next deploy.',
  '1. list_rollouts(service=chat-api): the newest revision has no ready replicas. 2. get_pod_status(service=chat-api): phase, restarts and last termination of the new pods. 3. Read the logs of a failing pod for the configuration error. 4. Plan the rollback and apply it with approval.'
),
(
  'RB-301',
  'Error burst triage by tenant',
  'A burst of structured error log lines from loadgen or chat-api arrives in a short window, and an alert fires on error log volume. Each line carries an error_type and a tenant.',
  '1. The start and end of the burst window are known. 2. The lines are structured JSON with error_type and tenant fields.',
  'Count the lines in the window exactly, by error_type and by tenant, and report both breakdowns; route the largest tenant to its owner. A burst that has ended needs no change to the fleet.',
  '1. Query the error lines inside the window only, filtered on the fields of the burst. 2. Read every page of results; never estimate from the first page or a sample. 3. Count by error_type and by tenant. 4. Check that both breakdowns add up to the same total. 5. Report the counts.'
),
(
  'RB-302',
  'Load generator stopped or reduced traffic',
  'The request rate at chat-api and gemma-serve drops to near zero or falls well below its usual level. The loadgen pod is not running, is restarting, or its request counter is flat.',
  '1. No chat-api or gemma-serve change explains the drop.',
  'Restore loadgen: scale it back to one replica, or restore its concurrency, with create_change_plan and apply_change_plan with approval.',
  '1. get_service_health(service=loadgen): request rate. 2. get_pod_status(service=loadgen): phase and restarts. 3. list_rollouts(service=loadgen): replica and env changes. 4. Plan the scale or set_env change and apply it with approval.'
),
(
  'RB-401',
  'Internal Gateway returns 503 or no healthy upstream',
  'MCP calls through the internal Gateway fail with HTTP 503 or "no healthy upstream", and the load balancer reports its backends as unhealthy.',
  '1. The backend pods are Running and Ready in Kubernetes.',
  'Fix the path between the load balancer and the pods, not the pods: check the health check policy path and port, and that the NetworkPolicy admits the proxy-only subnet and the health check ranges.',
  '1. Read the Gateway and HTTPRoute conditions, including their messages. 2. Check the HealthCheckPolicy and the backend health. 3. Check the ingress ranges of the NetworkPolicy. 4. Check the backends again after the change.'
);

INSERT INTO incidents (id, service, started_at, resolved_at, summary, root_cause, runbook_id) VALUES
('INC-1001', 'gemma-serve', '2026-05-06 09:14:00+00', '2026-05-06 10:02:00+00',
 'Model server pod Pending after a node upgrade; chat-api answered 502 until it ran.',
 'No L4 capacity in the only zone the node pool could use at the time.', 'RB-101'),
('INC-1002', 'chat-api', '2026-05-12 15:40:00+00', '2026-05-12 16:25:00+00',
 'OOMKilled restarts on both chat-api pods within minutes of a deploy.',
 'A manifest change lowered the memory limit below what chat-api uses at steady state; the limit was restored.', 'RB-201'),
('INC-1003', 'loadgen', '2026-05-19 08:05:00+00', '2026-05-19 08:31:00+00',
 'Traffic to chat-api and the model server dropped to zero.',
 'The loadgen Deployment was left at zero replicas after a test.', 'RB-302'),
('INC-1004', 'gemma-serve', '2026-05-21 13:22:00+00', '2026-05-21 14:10:00+00',
 'p95 over the SLO and a growing queue right after a model server rollout.',
 'The new image defaulted to a slower attention backend; rolled back to the previous revision.', 'RB-104'),
('INC-1005', 'chat-api', '2026-05-28 10:11:00+00', '2026-05-28 10:19:00+00',
 'chat-api answered 502 for several minutes.',
 'The model server restarted after a rollout and was loading the model; chat-api itself was healthy.', 'RB-202'),
('INC-1006', 'gemma-serve', '2026-06-03 17:45:00+00', '2026-06-03 18:30:00+00',
 'Model server crash loop at startup after a rollout.',
 'The context length was raised and the KV cache no longer fit in GPU memory; rolled back.', 'RB-102'),
('INC-1007', 'chat-api', '2026-06-10 11:02:00+00', '2026-06-10 11:20:00+00',
 'New chat-api pods failed readiness and the rollout stalled; the old pods kept serving.',
 'A typo in the upstream address setting; rolled back.', 'RB-203'),
('INC-1008', 'gemma-serve', '2026-06-17 04:12:00+00', '2026-06-17 04:24:00+00',
 'Model server not ready for twelve minutes after a node replacement.',
 'The weights were downloaded again on the new node because no cache survived the move.', 'RB-103'),
('INC-1009', 'chat-api', '2026-06-24 19:30:00+00', '2026-06-24 20:05:00+00',
 'Burst of client errors concentrated on one tenant.',
 'A tenant client bug sent empty prompts; the tenant fixed the client.', 'RB-301'),
('INC-1010', 'loadgen', '2026-06-30 22:40:00+00', '2026-06-30 23:15:00+00',
 'loadgen pod evicted and traffic stopped.',
 'Debug logging filled the node ephemeral storage; the log level was lowered.', 'RB-302'),
('INC-1011', 'gemma-serve', '2026-07-02 14:00:00+00', '2026-07-02 14:35:00+00',
 'p95 over the SLO and requests waiting during an unannounced load test.',
 'The load generator concurrency was raised for a test; no model server change. Concurrency was restored.', 'RB-106'),
('INC-1012', 'loadgen', '2026-07-02 13:58:00+00', '2026-07-02 14:35:00+00',
 'loadgen concurrency raised for a load test without notice.',
 'Test change left in place; reverted after it caused queueing at the model server.', 'RB-106'),
('INC-1013', 'chat-api', '2026-07-08 16:20:00+00', '2026-07-08 17:45:00+00',
 'OOMKilled restarts during a burst of very large prompts.',
 'Request bodies were buffered in memory without a size cap; a request size limit was added.', 'RB-201'),
('INC-1014', 'gemma-serve', '2026-07-15 09:50:00+00', '2026-07-15 10:40:00+00',
 'p95 over the SLO after a model server rollout; the queue kept growing.',
 'The rollout lowered the GPU memory utilization setting, so the KV cache held fewer sequences and requests queued; rolled back.', 'RB-104'),
('INC-1015', 'chat-api', '2026-07-29 12:15:00+00', '2026-07-29 13:00:00+00',
 'chat-api answered 504 to part of the traffic.',
 'Upstream timeouts while the model server was slow after a rollout; resolved by the model server rollback.', 'RB-202'),
('INC-1016', 'gemma-serve', '2026-08-04 03:00:00+00', '2026-08-04 03:40:00+00',
 'Model server unavailable during GPU driver maintenance.',
 'The only L4 node was drained for a driver update and no other node could run the pod.', 'RB-101'),
('INC-1017', 'chat-api', '2026-08-12 10:30:00+00', '2026-08-12 10:52:00+00',
 'chat-api rollout stalled: the new pods crashed at start.',
 'The rollout set a listen port that the metrics server already used; rolled back.', 'RB-203'),
('INC-1018', 'loadgen', '2026-08-19 15:10:00+00', '2026-08-19 15:35:00+00',
 'loadgen in a crash loop after a deploy.',
 'The prompt set was missing from the new image; rolled back.', 'RB-302'),
('INC-1019', 'gemma-serve', '2026-08-26 18:05:00+00', '2026-08-26 19:00:00+00',
 'Slow chat responses and a growing queue after a model server rollout.',
 'A flag change turned off prefix caching, so shared prompt prefixes were computed again on every request; rolled back.', 'RB-104'),
('INC-1020', 'chat-api', '2026-09-02 07:45:00+00', '2026-09-02 09:30:00+00',
 'chat-api memory grew for hours until the pods were OOMKilled, after a rollout.',
 'A new build leaked goroutines on cancelled streaming requests; rolled back to the previous revision.', 'RB-201'),
('INC-1021', 'gemma-serve', '2026-09-09 11:25:00+00', '2026-09-09 12:05:00+00',
 'Model server crash loop after an image update.',
 'The new image needed more GPU memory at startup than the L4 had left; rolled back.', 'RB-102'),
('INC-1022', 'loadgen', '2026-09-16 06:30:00+00', '2026-09-16 06:41:00+00',
 'Error log burst from loadgen.',
 'Upstream timeouts logged by loadgen while the model server restarted; no action needed.', 'RB-301'),
('INC-1023', 'chat-api', '2026-09-23 14:00:00+00', '2026-09-23 14:50:00+00',
 'Burst of rate limit rejections for one tenant.',
 'That tenant rate limit was set too low in a config change; the limit was restored.', 'RB-301'),
('INC-1024', 'gemma-serve', '2026-09-30 20:10:00+00', '2026-10-01 09:00:00+00',
 'Slow responses for long prompts during a tenant batch run.',
 'Prompts of several thousand tokens made prefill dominate latency; led to a capacity review.', 'RB-105'),
('INC-1025', 'loadgen', '2026-10-07 13:15:00+00', '2026-10-07 14:00:00+00',
 'loadgen request rate dropped by half.',
 'A rollout lowered the CPU limit and throttled the client; the limit was restored.', 'RB-302'),
('INC-1026', 'gemma-serve', '2026-10-14 08:20:00+00', '2026-10-14 08:36:00+00',
 'Model server not ready for sixteen minutes after a rollout.',
 'The weights download from the model hub was slow; no change was needed.', 'RB-103'),
('INC-1027', 'chat-api', '2026-10-21 02:10:00+00', '2026-10-21 02:16:00+00',
 'chat-api answered 502 for six minutes.',
 'Node maintenance restarted the model server; chat-api was healthy.', 'RB-202'),
('INC-1028', 'gemma-serve', '2026-11-04 16:40:00+00', '2026-11-04 17:25:00+00',
 'p95 over the SLO after a model server rollout.',
 'A tokenizer configuration change made prompts longer in tokens; rolled back.', 'RB-104'),
('INC-1029', 'chat-api', '2026-11-06 09:05:00+00', '2026-11-06 09:40:00+00',
 'Burst of tokenizer errors for one tenant.',
 'The tenant sent prompts in an unsupported encoding and fixed its client.', 'RB-301'),
('INC-1030', 'loadgen', '2026-11-09 12:00:00+00', '2026-11-09 12:20:00+00',
 'loadgen could not reach chat-api.',
 'A NetworkPolicy change blocked loadgen; the policy was restored.', 'RB-302');

-- Read access for Toolbox and nothing more. The public schema keeps its
-- default USAGE for everyone; no other role gets anything on these tables.
REVOKE ALL ON runbooks, incidents FROM PUBLIC;
GRANT SELECT ON runbooks, incidents TO :"iam_user";

COMMIT;

SELECT (SELECT count(*) FROM runbooks) AS runbooks, (SELECT count(*) FROM incidents) AS incidents;
