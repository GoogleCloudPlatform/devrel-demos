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

from decimal import Decimal


def calculate_sla_exposure(minutes_elapsed: int, burn_per_minute: str = "11875.00") -> dict[str, str]:
    rate = Decimal(burn_per_minute)
    accrued = rate * Decimal(minutes_elapsed)
    thirty_min_saved = rate * Decimal(30)
    return {
        "burn_per_minute_usd": f"{rate:,.2f}",
        "minutes_elapsed": str(minutes_elapsed),
        "accrued_exposure_usd": f"{accrued:,.2f}",
        "thirty_min_rollback_savings_usd": f"{thirty_min_saved:,.2f}",
    }


if __name__ == "__main__":
    print(calculate_sla_exposure(38))
