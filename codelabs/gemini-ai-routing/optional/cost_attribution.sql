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

SELECT
  route,
  department,
  channel,
  COUNT(*) AS requests,
  ROUND(SUM(router_cost_usd), 6) AS router_cost_usd,
  ROUND(SUM(total_cost_usd), 5) AS routed_cost_usd,
  ROUND(SUM(baseline_cost_usd), 5) AS baseline_cost_usd,
  ROUND(SUM(savings_usd), 5) AS net_savings_usd,
  ROUND(AVG(total_latency_ms), 0) AS avg_latency_ms
FROM `ai_routing_lab.routing_results`
GROUP BY route, department, channel
ORDER BY baseline_cost_usd DESC;
