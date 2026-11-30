import assert from 'node:assert';
import { HolidayService } from '../src/holidayService';

async function runTests() {
  const service = new HolidayService();
  console.log('Running HolidayService unit tests...');

  // Test 1: Supported countries
  const countries = service.getSupportedCountries();
  assert.ok(countries.length >= 4, 'Should support at least 4 countries');
  const us = countries.find((c) => c.code === 'US');
  assert.ok(us, 'Should support US');
  console.log('✔ Test 1 passed: Supported countries');

  // Test 2: US 2026 Holidays
  const holidays = service.getHolidays('US', 2026);
  assert.strictEqual(holidays.length, 11, 'US 2026 should have 11 holidays');
  const newYear = holidays.find((h) => h.name === "New Year's Day");
  assert.ok(newYear, 'Should contain New Year');
  assert.strictEqual(newYear?.date, '2026-01-01');
  console.log('✔ Test 2 passed: US 2026 holidays count & dates');

  // Test 3: Upcoming holidays calculation
  const fixedRefDate = new Date('2026-06-01T00:00:00Z');
  const upcoming = service.getUpcomingHolidays('US', 2026, 3, fixedRefDate);
  assert.ok(upcoming.length > 0, 'Should have upcoming holidays after June 1');
  assert.strictEqual(upcoming[0].name, 'Juneteenth National Independence Day');
  console.log('✔ Test 3 passed: Upcoming holidays calculation');

  // Test 4: Bridge days calculation
  const bridgeDays = service.findBridgeDays('US', 2026);
  assert.ok(bridgeDays.length > 0, 'Should find bridge day opportunities');
  const thanksgiving = bridgeDays.find(
    (b) => b.holidayName === 'Thanksgiving Day'
  );
  assert.ok(thanksgiving, 'Thanksgiving (Thu) should produce a bridge day');
  assert.strictEqual(thanksgiving?.totalDaysOff, 4);
  assert.strictEqual(thanksgiving?.ptoDaysRequired, 1);
  console.log('✔ Test 4 passed: Bridge days optimization');

  // Test 5: Summary endpoint data structure
  const summary = service.getSummary('GB', 2026, fixedRefDate);
  assert.strictEqual(summary.countryCode, 'GB');
  assert.strictEqual(summary.totalPublicHolidays, 8);
  console.log('✔ Test 5 passed: Holiday summary structure');

  console.log('\nAll HolidayService tests passed successfully!');
}

runTests().catch((err) => {
  console.error('Test suite failed:', err);
  process.exit(1);
});
