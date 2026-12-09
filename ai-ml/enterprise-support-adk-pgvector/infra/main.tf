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

terraform {
  required_version = ">= 1.5.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
  }
}

variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "us-central1"
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# Cloud SQL PostgreSQL Instance with pgvector, google_ml_integration, and PSC
resource "google_sql_database_instance" "knowledge_store" {
  name             = "kb-lowlatency-store"
  database_version = "POSTGRES_18"
  region           = var.region

  # TODO(production): Set deletion_protection = true in production
  deletion_protection = false

  settings {
    # db-custom-* tiers need Enterprise edition. PostgreSQL 16 and later
    # otherwise default to Enterprise Plus, which rejects them.
    edition                      = "ENTERPRISE"
    tier                         = "db-custom-4-16384"
    enable_google_ml_integration = true

    database_flags {
      name  = "cloudsql.enable_google_ml_integration"
      value = "on"
    }

    database_flags {
      name  = "google_ml_integration.enable_model_support"
      value = "on"
    }

    ip_configuration {
      ipv4_enabled = false

      psc_config {
        psc_enabled               = true
        allowed_consumer_projects = [var.project_id]
      }
    }
  }
}

# Reserve an internal IP on the default subnet and point a PSC endpoint at Cloud SQL
resource "google_compute_address" "cloudsql_psc_ip" {
  name         = "kb-sql-psc-ip"
  region       = var.region
  address_type = "INTERNAL"
  subnetwork   = "projects/${var.project_id}/regions/${var.region}/subnetworks/default"
}

resource "google_compute_forwarding_rule" "cloudsql_psc_endpoint" {
  name                  = "kb-sql-psc-endpoint"
  region                = var.region
  network               = "projects/${var.project_id}/global/networks/default"
  ip_address            = google_compute_address.cloudsql_psc_ip.self_link
  load_balancing_scheme = ""
  target                = google_sql_database_instance.knowledge_store.psc_service_attachment_link
}

# Grant Cloud SQL's service account Vertex AI access for in-database google_ml.embedding()
resource "google_project_iam_member" "cloudsql_vertexai" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_sql_database_instance.knowledge_store.service_account_email_address}"
}

# Pub/Sub Topic for Subtask 5 Asynchronous Telemetry
resource "google_pubsub_topic" "agent_telemetry" {
  name = "agent-session-telemetry"
}

output "cloudsql_psc_ip" {
  description = "Private Service Connect endpoint IP for Cloud SQL"
  value       = google_compute_address.cloudsql_psc_ip.address
}
