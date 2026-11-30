/**
 * Frontend Express server with two jobs:
 * 1. Serve static HTML/CSS/JS from public/ to the browser.
 * 2. Proxy /api/proxy/* calls to the private backend. Browser JS has no
 *    GCP credentials and cannot call a private Cloud Run service directly,
 *    so this server-side proxy fetches an OIDC token and calls it instead.
 */
import express, { Request, Response } from 'express';
import http from 'http';
import https from 'https';
import path from 'path';

const app = express();
const PORT = process.env.PORT || 8080;
const BACKEND_URL =
  process.env.BACKEND_URL ||
  'https://vacation-backend-123456789012.us-central1.run.app';

// Serve static assets from public folder
const PUBLIC_DIR = path.join(__dirname, '..', 'public');
app.use(express.static(PUBLIC_DIR));

/**
 * Health check endpoint for Cloud Run.
 */
app.get('/healthz', (_req: Request, res: Response) => {
  res.status(200).json({
    status: 'healthy',
    service: 'vacation-frontend-service',
    timestamp: new Date().toISOString()
  });
});

/**
 * Runtime configuration endpoint for the frontend client.
 */
app.get('/api/config', (_req: Request, res: Response) => {
  res.json({
    backendUrl: '',
    useProxy: true,
    environment: process.env.NODE_ENV || 'development'
  });
});

/**
 * Server-side proxy to backend service.
 */
app.use('/api/proxy', async (req: Request, res: Response) => {
  try {
    const targetUrl = new URL(BACKEND_URL);
    targetUrl.pathname = `/api/v1${req.path}`;
    const queryIndex = req.originalUrl.indexOf('?');
    if (queryIndex !== -1) {
      targetUrl.search = req.originalUrl.slice(queryIndex);
    }

    const client = targetUrl.protocol === 'https:' ? https : http;
    const headers: Record<string, any> = {
      ...req.headers,
      host: targetUrl.host
    };
    const isLocal = targetUrl.hostname === 'localhost';
    if (!isLocal) {
      const metaUrl =
        'http://metadata.google.internal/computeMetadata/v1/instance/' +
        `service-accounts/default/identity?audience=${BACKEND_URL}`;
      const metaRes = await fetch(metaUrl, {
        headers: { 'Metadata-Flavor': 'Google' }
      });
      if (!metaRes.ok) {
        throw new Error(
          `Failed to fetch metadata token: ${metaRes.statusText}`
        );
      }
      headers['authorization'] = `Bearer ${(await metaRes.text()).trim()}`;
    }
    const proxyReq = client.request(
      targetUrl,
      { method: req.method, headers },
      (proxyRes) => {
        res.writeHead(proxyRes.statusCode || 500, proxyRes.headers);
        proxyRes.pipe(res);
      }
    );
    proxyReq.on('error', (err) => {
      console.error('Proxy error:', err);
      if (!res.headersSent) {
        res.status(502).json({ error: 'Bad Gateway' });
      }
    });
    req.pipe(proxyReq);
  } catch (err) {
    console.error('Proxy middleware error:', err);
    if (!res.headersSent) {
      res.status(500).json({ error: 'Internal Server Error' });
    }
  }
});

// Fallback to index.html for SPA routing
app.get('*', (_req: Request, res: Response) => {
  res.sendFile(path.join(PUBLIC_DIR, 'index.html'));
});

if (require.main === module) {
  app.listen(PORT, () => {
    console.log(`Vacation Frontend Service running on port ${PORT}`);
    console.log(`Configured backend target: ${BACKEND_URL}`);
  });
}

export default app;
