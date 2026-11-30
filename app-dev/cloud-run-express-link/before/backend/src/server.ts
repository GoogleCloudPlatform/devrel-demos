import cors from 'cors';
import express, { Request, Response } from 'express';
import { HolidayService } from './holidayService';
import { CountryCode } from './types';

const app = express();
const holidayService = new HolidayService();
const PORT = process.env.PORT || 8080;

app.use(cors());
app.use(express.json());

// Request logging for production visibility
app.use((req, _res, next) => {
  const start = Date.now();
  next();
  const duration = Date.now() - start;
  console.log(`[API] ${req.method} ${req.path} - ${duration}ms`);
});

/**
 * Health check endpoint for Cloud Run and load balancers.
 */
app.get('/healthz', (_req: Request, res: Response) => {
  res.status(200).json({
    status: 'healthy',
    service: 'vacation-backend-service',
    timestamp: new Date().toISOString()
  });
});

/**
 * List supported corporate countries.
 */
app.get('/api/v1/countries', (_req: Request, res: Response) => {
  const countries = holidayService.getSupportedCountries();
  res.json({ data: countries });
});

/**
 * List all public holidays for a given country and year.
 */
app.get('/api/v1/holidays', (req: Request, res: Response) => {
  const country = (req.query.country as CountryCode) || 'US';
  const year = parseInt(req.query.year as string, 10) || 2027;
  const refDateStr = req.query.refDate as string;
  let refDate = new Date();
  if (refDateStr) {
    const parsedDate = new Date(refDateStr);
    if (isNaN(parsedDate.getTime())) {
      res.status(400).json({ error: 'Invalid refDate parameter' });
      return;
    }
    refDate = parsedDate;
  }

  const holidays = holidayService.getHolidays(country, year, refDate);
  res.json({
    data: holidays,
    meta: {
      count: holidays.length,
      country,
      year
    }
  });
});

/**
 * Get upcoming public holidays.
 */
app.get('/api/v1/holidays/upcoming', (req: Request, res: Response) => {
  const country = (req.query.country as CountryCode) || 'US';
  const year = parseInt(req.query.year as string, 10) || 2027;
  const limit = parseInt(req.query.limit as string, 10) || 5;

  const holidays = holidayService.getUpcomingHolidays(
    country,
    year,
    limit,
    new Date()
  );
  res.json({ data: holidays });
});

/**
 * Get holiday summary including next holiday and PTO opportunities.
 */
app.get('/api/v1/holidays/summary', (req: Request, res: Response) => {
  const country = (req.query.country as CountryCode) || 'US';
  const year = parseInt(req.query.year as string, 10) || 2027;

  const summary = holidayService.getSummary(country, year, new Date());
  res.json({ data: summary });
});

/**
 * Get bridge day vacation opportunities.
 */
app.get('/api/v1/pto/bridge-days', (req: Request, res: Response) => {
  const country = (req.query.country as CountryCode) || 'US';
  const year = parseInt(req.query.year as string, 10) || 2027;

  const opportunities = holidayService.findBridgeDays(country, year);
  res.json({ data: opportunities });
});

/**
 * Generate iCal format for corporate calendar integration.
 */
app.get('/api/v1/holidays/ical', (req: Request, res: Response) => {
  const country = (req.query.country as CountryCode) || 'US';
  const year = parseInt(req.query.year as string, 10) || 2027;
  const holidays = holidayService.getHolidays(country, year);

  const lines = [
    'BEGIN:VCALENDAR',
    'VERSION:2.0',
    'PRODID:-//Enterprise Vacation App//Public Holidays//EN',
    'CALSCALE:GREGORIAN',
    'METHOD:PUBLISH',
    `X-WR-CALNAME:Company Holidays (${country} ${year})`
  ];

  for (const h of holidays) {
    const cleanDate = h.date.replace(/-/g, '');
    lines.push(
      'BEGIN:VEVENT',
      `UID:${h.id}@enterprise-vacation-app`,
      `DTSTAMP:${new Date().toISOString().replace(/[-:]/g, '').slice(0, 15)}Z`,
      `DTSTART;VALUE=DATE:${cleanDate}`,
      `SUMMARY:${h.name}`,
      `DESCRIPTION:${h.description}`,
      'STATUS:CONFIRMED',
      'TRANSP:TRANSPARENT',
      'END:VEVENT'
    );
  }

  lines.push('END:VCALENDAR');

  res.setHeader('Content-Type', 'text/calendar; charset=utf-8');
  res.setHeader(
    'Content-Disposition',
    `attachment; filename="holidays-${country}-${year}.ics"`
  );
  res.send(lines.join('\r\n'));
});

// Start server if executed directly
if (require.main === module) {
  app.listen(PORT, () => {
    console.log(`Vacation Backend REST API running on port ${PORT}`);
  });
}

export default app;
