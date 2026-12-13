---
name: knowledge-catalog-governance
description: Enforces data governance by verifying Knowledge Catalog Aspects before recommending BigQuery tables.
---

# Knowledge Catalog Governance Skill

This skill enables the agent to act as a Data Governance Specialist. It teaches the agent how to verify table certification and classification using Knowledge Catalog before recommending them to the user.

## Required Capabilities

This skill requires access to the following tools:
- `search_entries`: To find tables matching specific aspect values.
- `lookup_entry`: To retrieve detailed table metadata, including its aspects.
- `lookup_context`: To retrieve metadata and relationships for multiple assets.

## Governance Workflow

The agent must follow a strict four-phase verification process before recommending or querying any data asset.

### Phase 1: Environment Discovery (If needed)

To search by aspect values, you need the active Google Cloud **string Project ID** (for example, `my-analytics-project`, never the numeric project number) and **Location** (Region, for example, `us-central1`).

1. First check whether the string Project ID and Location are already present in your system context, environment variables (`DATAPLEX_PROJECT`, `GOOGLE_CLOUD_PROJECT`, `REGION`), or the user prompt.
2. If you are operating in a multi-project organization and no Project ID is known, ask the user for their target Google Cloud Project ID before running an unscoped search so you do not return entries from unrelated projects.
3. If the Project ID is known (or you are in a single-project environment) and you need to confirm the Location or active entries, call `search_entries` with `query` set to `"official-data-product-spec"` (or `"type:table"`) and a page size of `1`. When the Project ID is known, include the project scoping parameters exposed by your active `search_entries` tool schema:
   - Local Knowledge Catalog MCP plugin (`scope` parameter): pass `"scope": "projects/[PROJECT_ID]"`.
   - Google-managed Knowledge Catalog MCP server (`projectId`, `scopeType`, `scopeId` parameters): pass `"projectId": "[PROJECT_ID]"`, `"scopeType": "PROJECT"`, and `"scopeId": "[PROJECT_ID]"`.
4. Extract your environment parameters carefully from the returned entry:
   - **String Project ID (`[PROJECT_ID]`)**: Do **not** extract `[PROJECT_ID]` from `dataplex_entry.name` (or `dataplexEntry.name`), because Knowledge Catalog returns the **numeric project number** in `name` (for example, `projects/123456789012/locations/us-central1/...`). Aspect search filters fail with `null` (0 matches) when given a numeric project number. Instead, extract the string Project ID from `linked_resource` / `linkedResource` (format: `//bigquery.googleapis.com/projects/{project_id}/datasets/...`), `entry_source.resource` / `entrySource.resource`, or `fully_qualified_name` / `fullyQualifiedName` (format: `bigquery:{project_id}.{dataset}.{table}`).
   - **Location (`[LOCATION]`)**: Extract `{location}` from `dataplex_entry.name` (`projects/.../locations/{location}/...`) or `entry_source.location` / `entrySource.location`.

### Phase 2: Search and Filter

Use the `search_entries` tool to find tables that match the user's request. You must filter by the governance aspect `official-data-product-spec`.

#### Tool Call Parameters

- **`query`**: Construct a query string matching the aspect values.
  - Format: `[PROJECT_ID].[LOCATION].official-data-product-spec.[FIELD_NAME]=[VALUE]`
  - Always use the **string Project ID** and **Location** from Phase 1 (never the numeric project number).
  - Do not use prefixes like `projectid:` or `type=table` when performing aspect-based searches.
- **Project scoping** (match the parameter names exposed by your active `search_entries` tool schema):
  - Local Knowledge Catalog MCP plugin: set `scope` to `"projects/[PROJECT_ID]"`.
  - Google-managed Knowledge Catalog MCP server: set `projectId` to `"[PROJECT_ID]"`, `scopeType` to `"PROJECT"`, and `scopeId` to `"[PROJECT_ID]"`.

#### Examples

- Using the local Knowledge Catalog MCP plugin (`scope` parameter):
  ```json
  {
    "name": "search_entries",
    "arguments": {
      "query": "my-project.us-central1.official-data-product-spec.data_domain=FINANCE my-project.us-central1.official-data-product-spec.is_certified=true",
      "scope": "projects/my-project"
    }
  }
  ```

- Using the Google-managed Knowledge Catalog MCP server (`projectId`, `scopeType`, `scopeId` parameters):
  ```json
  {
    "name": "search_entries",
    "arguments": {
      "projectId": "my-project",
      "query": "my-project.us-central1.official-data-product-spec.data_domain=FINANCE my-project.us-central1.official-data-product-spec.is_certified=true",
      "scopeType": "PROJECT",
      "scopeId": "my-project"
    }
  }
  ```

### Phase 3: Detailed Verification

Extract the full entry resource path from `dataplex_entry.name` (or `dataplexEntry.name`) for each candidate table returned in Phase 2.

Call `lookup_entry` using the **`entry`** parameter (do not pass `name` as the parameter name) and request the `ALL` view (`4` on the local MCP plugin, or `"ALL"` on the Google-managed MCP server). When using the Google-managed MCP server, also pass the required `projectId` and `location` parameters:

- Using the local Knowledge Catalog MCP plugin:
  ```json
  {
    "name": "lookup_entry",
    "arguments": {
      "entry": "projects/123456789012/locations/us-central1/entryGroups/@bigquery/entries/bigquery.googleapis.com/projects/my-project/datasets/finance_mart/tables/fin_monthly_closing_internal",
      "view": 4
    }
  }
  ```

- Using the Google-managed Knowledge Catalog MCP server:
  ```json
  {
    "name": "lookup_entry",
    "arguments": {
      "projectId": "my-project",
      "location": "us-central1",
      "entry": "projects/123456789012/locations/us-central1/entryGroups/@bigquery/entries/bigquery.googleapis.com/projects/my-project/datasets/finance_mart/tables/fin_monthly_closing_internal",
      "view": "ALL"
    }
  }
  ```

Verify the full aspect payload before recommending the table:
- **Certification**: Check if `is_certified` is `true`. If `false` or missing, the table is untrusted.
- **Data Tiering**: Check `product_tier` (for example, `GOLD_CRITICAL`, `SILVER_STANDARD`, `BRONZE_ADHOC`).
- **Usage Scope**: Verify `usage_scope` (for example, `INTERNAL_ONLY`, `EXTERNAL_READY`) matches the user's target audience.
- **Update Frequency**: Verify `update_frequency` (for example, `REALTIME_STREAMING`, `DAILY_BATCH`, `QUARTERLY_CLOSING`) matches the user's freshness requirement.

### Phase 4: Formulate Response

Synthesize your final answer explaining why you chose this table based on its governance tags (Aspects). Do not expose the raw Knowledge Catalog search query or internal entry paths to the user.
