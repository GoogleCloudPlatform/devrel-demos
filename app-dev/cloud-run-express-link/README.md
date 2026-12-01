# Corporate Vacation & Public Holiday Tracking App

This repository demonstrates how **Cloud Run Ambient Networking** and
**Express Links** simplify authenticated service-to-service calls.

## Repository Structure

- `before/` — Traditional Cloud Run setup where the frontend calls the
  private backend's full `*.run.app` URL and manually fetches OIDC
  identity tokens from the GCE metadata server.
- `after/` — Simplified setup using **Ambient Networking** and an
  **Express Link**, where the frontend calls
  `http://vacation-app-backend` over plain HTTP and the managed sidecar
  handles routing and IAM authentication automatically.

See each directory's `README.md` for local development and deployment
instructions.

## Why the Frontend Has a Server (`server.ts`)

Browser JavaScript has no GCP credentials and cannot call a private
(`--no-allow-unauthenticated`) Cloud Run service directly:

```text
Browser (no GCP creds)
  │  GET /api/proxy/* (same origin)
  ▼
Frontend server.ts (public Cloud Run, runs as vacation-frontend-sa)
  │  Authenticated request (before: OIDC token | after: Express Link)
  ▼
Backend (private Cloud Run, --no-allow-unauthenticated)
```
