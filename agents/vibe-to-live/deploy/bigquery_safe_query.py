# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Reference pattern: Bounded BigQuery query preventing runaway scan bills (Pillar 3).

Pair LIMIT + partition filters with BigQuery's hard maximum_bytes_billed cap so
an agent or dashboard can never accidentally trigger a terabyte full-table scan.
"""

from __future__ import annotations

# Example using google-cloud-bigquery:
#
#   from google.cloud import bigquery
#
#   def query_attendee_events_bounded(client: bigquery.Client, attendee_id: int) -> list[dict]:
#       job_config = bigquery.QueryJobConfig(
#           # Hard server-side byte cap (100 MB) - BigQuery aborts before billing more!
#           maximum_bytes_billed=100 * 1024 * 1024,
#           query_parameters=[
#               bigquery.ScalarQueryParameter("attendee_id", "INT64", attendee_id),
#           ],
#       )
#       sql = """
#           SELECT event_id, action, created_at
#           FROM `your_project.vibeconf.event_logs`
#           WHERE event_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)
#             AND attendee_id = @attendee_id
#           ORDER BY created_at DESC
#           LIMIT 50
#       """
#       return [dict(row) for row in client.query(sql, job_config=job_config).result()]
