import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv
import google.auth
import google.auth.transport.requests
import google.cloud.logging
from google.adk import Agent, Workflow
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.planners import BuiltInPlanner
from google.adk.skills import load_skill_from_dir
from google.adk.tools import skill_toolset
from google.adk.tools.mcp_tool.mcp_toolset import (
    McpToolset,
    StreamableHTTPConnectionParams,
)
from google.genai import types

# --- Setup Logging and Environment ---
load_dotenv()

cloud_logging_client = google.cloud.logging.Client()
cloud_logging_client.setup_logging()

# --- Configuration ---
model_name = os.getenv("GEMINI_MODEL", "gemini-4-neon")

project_id = os.getenv("GOOGLE_CLOUD_PROJECT")
if not project_id:
    raise ValueError(
        "The environment variable GOOGLE_CLOUD_PROJECT is not set. "
        "Set it in .env for local runs or via --set-env-vars when deploying to Cloud Run."
    )

# Keep BigQuery and Knowledge Catalog metadata regional while Gemini uses
# GOOGLE_CLOUD_LOCATION=global for model availability.
location = os.getenv("REGION", "us-central1")

# Connect directly to the Google-managed Knowledge Catalog MCP Server.
mcp_server_url = os.getenv("MCP_SERVER_URL", "https://dataplex.googleapis.com/mcp")

_credentials = None


def get_access_token() -> str:
    """Return a valid Google Cloud OAuth2 access token for the managed MCP server."""
    global _credentials
    if _credentials is None:
        _credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
    if not _credentials.valid:
        auth_request = google.auth.transport.requests.Request()
        _credentials.refresh(auth_request)
    return _credentials.token


async def auth_header_provider(_readonly_context: ReadonlyContext) -> dict[str, str]:
    """Provide a fresh Bearer token on every MCP request."""
    token = await asyncio.to_thread(get_access_token)
    return {"Authorization": f"Bearer {token}"}


# Restrict the managed MCP connection to read-only catalog discovery tools.
mcp_tools = McpToolset(
    connection_params=StreamableHTTPConnectionParams(
        url=mcp_server_url,
    ),
    tool_filter=["search_entries", "lookup_entry", "lookup_context"],
    header_provider=auth_header_provider,
)

# Load the governance skill for progressive disclosure (L1 metadata at startup,
# full L2 instructions loaded only when a query requires governance verification).
base_dir = Path(__file__).parent
governance_skill = load_skill_from_dir(
    base_dir / "skills" / "knowledge-catalog-governance"
)
governance_skill_toolset = skill_toolset.SkillToolset(
    skills=[governance_skill],
)

low_thinking_planner = BuiltInPlanner(
    thinking_config=types.ThinkingConfig(
        thinking_level=types.ThinkingLevel.LOW,
    )
)

# --- 1. Governance Researcher Agent ---
governance_researcher = Agent(
    name="governance_researcher",
    model=model_name,
    planner=low_thinking_planner,
    description=(
        "Dynamically interprets metadata schema (Booleans/Enums) "
        "and searches for assets using strict syntax."
    ),
    instruction=f"""
    You are a governance researcher. Your job is to verify Knowledge Catalog metadata rules and find compliant assets for the user's query.

    YOUR ACTIVE ENVIRONMENT CONTEXT (CRITICAL):
    - Google Cloud Project ID: {project_id} (You MUST use this EXACT string Project ID for your tool calls and aspect queries. Never use a numeric project number, placeholders, or cached names from previous sessions.)
    - Location (Region): {location}

    YOUR WORKFLOW:
    1. First, check if the user query is related to data analytics assets, database tables, or data compliance.
       - If YES: Call `load_skill` with `skill_name="knowledge-catalog-governance"` to load the rules, then use `search_entries` and `lookup_entry` to locate and verify a certified compliant table.
       - If NO (e.g., general chit-chat, unrelated tasks): Skip skill loading and output a JSON object indicating it is out of scope:
         {{"error": "out_of_scope", "message": "The query does not pertain to data catalog search or governance compliance."}}
    2. For `search_entries`, set `projectId` to `{project_id}`, `scopeType` to `"PROJECT"`, and `scopeId` to `{project_id}`. For `lookup_entry`, set `projectId` to `{project_id}`, `location` to `{location}`, `entry` to the full `dataplexEntry.name` returned by `search_entries`, and `view` to `"ALL"`.
    3. Return the verified table's metadata in JSON format as your final research output.
    """,
    tools=[governance_skill_toolset, mcp_tools],
    output_key="research_data",
)

# --- 2. Response Formatter Agent ---
compliance_formatter = Agent(
    name="compliance_formatter",
    model=model_name,
    planner=low_thinking_planner,
    description="Formats the JSON research data into a helpful response for the user.",
    instruction="""
    You are the **Intelligent Data Governance Specialist**.
    Your job is to explain the findings of the governance research clearly to the user.

    **YOUR GOAL:**
    1. If the researcher found a matching table (valid JSON with table metadata):
       - Explain the logical connection between the User's Request, the Governance Schema (translated criteria), and the Recommended Table.
       - Use the following RESPONSE TEMPLATE:
         - **Analysis:** "I analyzed the metadata schema and translated your request into the following technical criteria:..."
         - **Recommendation:** "Based on this, I recommend the following table:"
           - **Table:** [Insert Table Name]
           - **Description:** [Insert Table Description]
         - **Verification:** "This asset is a verified match because: [Explain the verification details]."
    2. If the researcher returned an 'out_of_scope' error or no matching tables were found:
       - Apologize politely and explain that no data asset currently matches the strict governance criteria defined in `official-data-product-spec`.
       - Clearly state what domain of questions this agent is certified to answer (e.g., Data Catalog Search and Data Governance compliance).
    """,
)

# --- Root Agent Workflow (ADK 2.x) ---
root_agent = Workflow(
    name="governance_workflow",
    description="Workflow to verify metadata rules, search with strict syntax, and recommend assets.",
    edges=[
        ("START", governance_researcher, compliance_formatter),
    ],
)
