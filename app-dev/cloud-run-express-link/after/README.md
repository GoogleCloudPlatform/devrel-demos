# Corporate Vacation App (After: Express Link)

An enterprise public holiday and vacation planning application deployed as
two Google Cloud Run services connected via **Ambient Networking** and an
**Express Link**.

---

## Architecture

```text
Browser (no GCP creds)
  │  GET /api/proxy/* (same origin)
  ▼
Frontend server.ts (public Cloud Run, runs as vacation-frontend-sa)
  │  Plain HTTP to http://vacation-app-backend (Express Link adds IAM)
  ▼
Backend (private Cloud Run, --no-allow-unauthenticated)
```

1. **Frontend Service (`/frontend`)**:
   - Public Cloud Run service (`--allow-unauthenticated`) with
     **Ambient Networking** enabled (`--ambient-scope=global`).
   - Express static server serving HTML5, CSS3, and JavaScript.
   - Reverse proxy (`/api/proxy/*`) that calls
     `http://vacation-app-backend` over plain HTTP—no metadata server or
     manual OIDC token code required.

2. **Backend Service (`/backend`)**:
   - Private Cloud Run REST API (`--no-allow-unauthenticated`).
   - Invoked securely via the `vacation-link` Express Link, which injects
     the `vacation-frontend-sa` OIDC identity token automatically.

---

## Local Development Setup

### 1. Install Dependencies
```bash
npm install && npm run install:all
```

### 2. Run Both Services (Recommended)
```bash
npm run dev
```
This runs the backend on port 8081 and the frontend on port 8080.
Open `http://localhost:8080` in your web browser.

### 3. Run Unit & Integration Tests
```bash
npm run test
```

---

## Deployment to Google Cloud Run

Ensure you have authenticated and selected a GCP project:

```bash
gcloud auth login
gcloud config set project <YOUR_PROJECT_ID>
```

### Full Deployment (Fresh Project)
```bash
./deploy.sh
```

### Individual Scripts
- `./setup-traffic-director.sh` — Enables `trafficdirector.googleapis.com`
  and grants `roles/trafficdirector.client` to `vacation-frontend-sa`.
- `./deploy-express-link.sh` — Creates the global Express Link mapping
  `vacation-app-backend` to `vacation-backend`.
- `./deploy-frontend.sh` — Deploys `vacation-frontend` with global
  ambient networking enabled.
