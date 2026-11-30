import assert from 'node:assert';
import { EventEmitter } from 'events';
import backendApp from '../src/server';

interface MockResponse {
  statusCode: number;
  headers: Record<string, string>;
  body: string;
}

function handleMockRequest(
  method: string,
  rawUrl: string
): Promise<MockResponse> {
  return new Promise((resolve) => {
    const parsedUrl = new URL(`http://localhost${rawUrl}`);
    const queryObj: Record<string, string> = {};
    parsedUrl.searchParams.forEach((val, key) => {
      queryObj[key] = val;
    });

    const req = new EventEmitter() as any;
    req.method = method;
    req.url = rawUrl;
    req.originalUrl = rawUrl;
    req.headers = {};
    req.query = queryObj;
    req.pipe = () => {};

    const res = new EventEmitter() as any;
    let body = '';
    const headers: Record<string, string> = {};
    res.statusCode = 200;

    res.setHeader = (key: string, val: string) => {
      headers[key.toLowerCase()] = val;
    };
    res.getHeader = (key: string) => headers[key.toLowerCase()];
    res.status = (code: number) => {
      res.statusCode = code;
      return res;
    };
    res.json = (data: any) => {
      body = JSON.stringify(data);
      resolve({ statusCode: res.statusCode, headers, body });
      return res;
    };
    res.send = (data: string) => {
      body = data;
      resolve({ statusCode: res.statusCode, headers, body });
      return res;
    };

    backendApp(req, res);
  });
}

async function runIntegrationTests() {
  console.log('Running In-Memory API integration tests...');

  // 1. Health check
  const health = await handleMockRequest('GET', '/healthz');
  assert.strictEqual(health.statusCode, 200);
  const healthData = JSON.parse(health.body);
  assert.strictEqual(healthData.status, 'healthy');
  console.log('✔ Health endpoint verified');

  // 2. Countries list
  const countries = await handleMockRequest('GET', '/api/v1/countries');
  assert.strictEqual(countries.statusCode, 200);
  const countriesData = JSON.parse(countries.body);
  assert.ok(countriesData.data.length >= 4);
  console.log('✔ Countries endpoint verified');

  // 3. Holidays query
  const holidays = await handleMockRequest(
    'GET',
    '/api/v1/holidays?country=US&year=2026'
  );
  assert.strictEqual(holidays.statusCode, 200);
  const holidaysData = JSON.parse(holidays.body);
  assert.strictEqual(holidaysData.data.length, 11);
  console.log('✔ Holidays query verified');

  // 4. Summary endpoint
  const summary = await handleMockRequest(
    'GET',
    '/api/v1/holidays/summary?country=GB&year=2026'
  );
  assert.strictEqual(summary.statusCode, 200);
  const summaryData = JSON.parse(summary.body);
  assert.strictEqual(summaryData.data.totalPublicHolidays, 8);
  console.log('✔ Holiday summary verified');

  // 5. Bridge days endpoint
  const bridge = await handleMockRequest(
    'GET',
    '/api/v1/pto/bridge-days?country=CA&year=2026'
  );
  assert.strictEqual(bridge.statusCode, 200);
  const bridgeData = JSON.parse(bridge.body);
  assert.ok(Array.isArray(bridgeData.data));
  console.log('✔ Bridge days optimization verified');

  console.log('\nAll integration tests passed successfully!');
}

runIntegrationTests().catch((err) => {
  console.error('Integration test failed:', err);
  process.exit(1);
});
