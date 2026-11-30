/**
 * Corporate Vacation App API Client
 */

class ApiClient {
  constructor() {
    this.baseUrl = '';
    this.useProxy = false;
  }

  /**
   * Initializes client by reading runtime config from server.
   */
  async init() {
    try {
      const res = await fetch('/api/config');
      if (res.ok) {
        const config = await res.json();
        this.useProxy = config.useProxy ?? true;
        this.baseUrl = this.useProxy ? '' : (config.backendUrl || '');
      }
    } catch (e) {
      console.warn('Could not fetch runtime config, defaulting to proxy', e);
      this.useProxy = true;
    }
  }

  /**
   * Resolves endpoint URL. In Cloud Run, calls route to /api/proxy on
   * the same origin because the private backend requires IAM auth that
   * browser JS cannot provide directly.
   */
  getEndpointUrl(path, queryParams = {}) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(queryParams)) {
      if (value !== undefined && value !== null && value !== '') {
        params.append(key, String(value));
      }
    }

    const queryString = params.toString() ? `?${params.toString()}` : '';

    // If direct backend URL is available and not in pure proxy mode
    if (this.baseUrl && !this.useProxy) {
      return `${this.baseUrl}${path}${queryString}`;
    }

    // Otherwise use frontend proxy route
    const proxyPath = path.replace(/^\/api\/v1/, '/api/proxy');
    return `${proxyPath}${queryString}`;
  }

  /**
   * Fetches supported countries.
   */
  async getCountries() {
    const url = this.getEndpointUrl('/api/v1/countries');
    const res = await fetch(url);
    if (!res.ok) {
      throw new Error(`Failed to fetch countries: ${res.statusText}`);
    }
    const json = await res.json();
    return json.data;
  }

  /**
   * Fetches holidays list.
   */
  async getHolidays(country = 'US', year = 2026) {
    const url = this.getEndpointUrl('/api/v1/holidays', { country, year });
    const res = await fetch(url);
    if (!res.ok) {
      throw new Error(`Failed to fetch holidays: ${res.statusText}`);
    }
    const json = await res.json();
    return json.data;
  }

  /**
   * Fetches holiday summary.
   */
  async getSummary(country = 'US', year = 2026) {
    const url = this.getEndpointUrl('/api/v1/holidays/summary', {
      country,
      year
    });
    const res = await fetch(url);
    if (!res.ok) {
      throw new Error(`Failed to fetch summary: ${res.statusText}`);
    }
    const json = await res.json();
    return json.data;
  }

  /**
   * Fetches bridge day opportunities.
   */
  async getBridgeDays(country = 'US', year = 2026) {
    const url = this.getEndpointUrl('/api/v1/pto/bridge-days', {
      country,
      year
    });
    const res = await fetch(url);
    if (!res.ok) {
      throw new Error(`Failed to fetch bridge days: ${res.statusText}`);
    }
    const json = await res.json();
    return json.data;
  }

  /**
   * Gets direct download URL for iCal export.
   */
  getIcalDownloadUrl(country = 'US', year = 2026) {
    return this.getEndpointUrl('/api/v1/holidays/ical', { country, year });
  }
}

// Global API instance
window.apiClient = new ApiClient();
