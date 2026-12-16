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

WITH thresholds AS (
  SELECT min_conf
  FROM UNNEST([0.55, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95]) AS min_conf
),
simulated AS (
  SELECT
    t.min_conf AS standard_min_confidence,
    r.case_id,
    r.order_total_usd,
    r.route,
    r.router_cost_usd,
    r.total_cost_usd,
    r.baseline_cost_usd,
    CASE
      WHEN r.route IN ('code', 'block')
        THEN FALSE
      WHEN r.category = 'shipping_missing' AND r.order_total_usd >= 500 AND r.prior_missing_claims >= 1
        THEN TRUE
      WHEN r.order_total_usd >= 500 AND r.confidence < GREATEST(t.min_conf, 0.90)
        THEN TRUE
      WHEN r.confidence < t.min_conf OR r.complexity_score >= 1.75
        THEN TRUE
      ELSE FALSE
    END AS sim_human_escalated,
    CASE
      WHEN r.route IN ('code', 'block')
        THEN r.router_cost_usd
      WHEN (r.category = 'shipping_missing' AND r.order_total_usd >= 500 AND r.prior_missing_claims >= 1)
        OR (r.order_total_usd >= 500 AND r.confidence < GREATEST(t.min_conf, 0.90))
        OR r.confidence < t.min_conf
        OR r.complexity_score >= 1.75
        THEN r.router_cost_usd
      ELSE r.total_cost_usd
    END AS sim_cost_usd
  FROM `ai_routing_lab.routing_results` AS r
  CROSS JOIN thresholds AS t
)
SELECT
  standard_min_confidence,
  COUNT(*) AS total_cases,
  ROUND(100.0 * AVG(CAST(sim_human_escalated AS INT64)), 1) AS simulated_human_escalation_pct,
  ROUND(AVG(sim_cost_usd) * 1000, 2) AS simulated_cost_per_1k_usd,
  ROUND(AVG(baseline_cost_usd) * 1000, 2) AS advanced_baseline_per_1k_usd,
  ROUND(
    100.0 * (1.0 - SAFE_DIVIDE(SUM(sim_cost_usd), SUM(baseline_cost_usd))),
    1
  ) AS net_savings_pct
FROM simulated
GROUP BY standard_min_confidence
ORDER BY standard_min_confidence;
