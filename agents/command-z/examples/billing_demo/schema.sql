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
--
-- Full Spanner DDL for the optional SaaS Billing walkthrough:
-- includes core Command-Z tables (AgentRuns, ActionIntents, DeferredTasks) plus
-- sample billing tables (Accounts, Subscriptions) and AgentAuditStream.

CREATE TABLE Accounts (
  AccountId STRING(64) NOT NULL,
  CompanyName STRING(128) NOT NULL,
  ContactEmail STRING(128) NOT NULL,
  PlanTier STRING(32) NOT NULL,
  Status STRING(32) NOT NULL,
  PromoCode STRING(64),
  MrrCents INT64 NOT NULL,
  InvoiceBlobPath STRING(256),
  UpdatedAt TIMESTAMP NOT NULL OPTIONS (allow_commit_timestamp=true),
) PRIMARY KEY (AccountId);

CREATE TABLE Subscriptions (
  AccountId STRING(64) NOT NULL,
  SubscriptionId STRING(64) NOT NULL,
  ProductName STRING(128) NOT NULL,
  Seats INT64 NOT NULL,
  MonthlyPriceCents INT64 NOT NULL,
  Status STRING(32) NOT NULL,
) PRIMARY KEY (AccountId, SubscriptionId),
  INTERLEAVE IN PARENT Accounts ON DELETE CASCADE;

CREATE TABLE AgentRuns (
  RunId STRING(64) NOT NULL,
  Scenario STRING(64) NOT NULL,
  TaskPrompt STRING(MAX) NOT NULL,
  Status STRING(32) NOT NULL,
  UntrustedInput BOOL NOT NULL,
  StartedAt TIMESTAMP NOT NULL,
  EndedAt TIMESTAMP,
  TouchedGcsJson STRING(MAX),
  QueuedTasksJson STRING(MAX),
  AgentTraceJson STRING(MAX),
  ScannerVerdictJson STRING(MAX),
  RewindReportJson STRING(MAX),
) PRIMARY KEY (RunId);

CREATE TABLE ActionIntents (
  IntentId STRING(64) NOT NULL,
  RunId STRING(64) NOT NULL,
  Kind STRING(64) NOT NULL,
  TargetName STRING(1024) NOT NULL,
  Action STRING(64) NOT NULL,
  PreGeneration INT64,
  NewGeneration INT64,
  Status STRING(32) NOT NULL,
  DetailsJson STRING(MAX),
  CreatedAt TIMESTAMP NOT NULL,
  UpdatedAt TIMESTAMP NOT NULL,
) PRIMARY KEY (IntentId);

CREATE INDEX ActionIntentsByRun ON ActionIntents(RunId, Kind, CreatedAt);

CREATE TABLE DeferredTasks (
  TaskId STRING(64) NOT NULL,
  RunId STRING(64),
  Actor STRING(64) NOT NULL,
  Target STRING(256) NOT NULL,
  PayloadJson STRING(MAX) NOT NULL,
  TaskName STRING(512),
  Status STRING(32) NOT NULL,
  CreatedAt TIMESTAMP NOT NULL,
  ResolvedAt TIMESTAMP,
) PRIMARY KEY (TaskId);

CREATE INDEX DeferredTasksByRun ON DeferredTasks(RunId, CreatedAt);

CREATE CHANGE STREAM AgentAuditStream
  FOR Accounts, Subscriptions
  OPTIONS (
    value_capture_type = 'OLD_AND_NEW_VALUES',
    retention_period = '7d'
  );
