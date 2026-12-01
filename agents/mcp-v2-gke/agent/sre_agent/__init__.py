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

"""An SRE agent on GKE that works through MCP servers in two modes.

direct: the model calls the MCP read tools as function calls.
code:   the model writes one Python program over typed stubs of the same tools;
        the program runs in GKE Agent Sandbox and reaches the tools through a
        bridge in the agent, which makes every MCP call.
"""

__version__ = "0.1.0"
