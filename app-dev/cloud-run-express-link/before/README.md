# Corporate Vacation & Public Holiday Tracking App

An enterprise-grade public holiday and vacation planning application designed
for multi-region corporations, deployed as two Google Cloud Run services.

---

## Architecture

```text
Browser (no GCP creds)
  │  GET /api/proxy/* (same origin)
  ▼
Frontend server.ts (public Cloud Run, runs as vacation-frontend-sa)
  │  Fetches OIDC token from metadata server -> Authorization: Bearer
  ▼
Backend (private Cloud Run, --no-allow-unauthenticated)
```

1. **Frontend Service (`/frontend`)**:
   - Public Cloud Run service (`--allow-unauthenticated`).
   - Lightweight Express static server serving HTML5, CSS3, and JavaScript.
   - Built-in secure proxy (`/api/proxy/*`) fetching Google Cloud metadata
     tokens (`roles/run.invoker`) to call the private backend in production.
   - Bypasses metadata token retrieval in local development.

2. **Backend Service (`/backend`)**:
   - Private Cloud Run REST API (`--no-allow-unauthenticated`).
   - Ingress restricted to authenticated service callers.
   - Delivers public holiday datasets across regions (US, UK, CA, DE),
     upcoming holidays, countdowns, and PTO bridge-day calculations.

---

## Local Development Setup

### 1. Install Dependencies
```bash
npm run install:all
```

### 2. Run Both Services (Recommended)
```bash
npm run dev
```
This runs the backend on port 8081 and the frontend on port 8080.
Open `http://localhost:8080` in your web browser.

### 3. Run Services Individually
```bash
# Terminal 1 (Backend - Port 8081)
npm run dev:backend

# Terminal 2 (Frontend - Port 8080)
npm run dev:frontend
```

---

## Running Unit Tests

```bash
npm run test
```

---

## Deployment to Google Cloud Run

The deployment script sets up:
1. `vacation-backend`: Private service (`--no-allow-unauthenticated`).
2. `vacation-frontend-sa`: Dedicated frontend identity service account.
3. IAM policy binding: Grants `roles/run.invoker` to the frontend identity.
4. `vacation-frontend`: Public service (`--allow-unauthenticated`) running as
   `vacation-frontend-sa`.

Ensure you have authenticated with the Google Cloud CLI (`gcloud auth login`):

```bash
chmod +x deploy.sh
./deploy.sh
```
