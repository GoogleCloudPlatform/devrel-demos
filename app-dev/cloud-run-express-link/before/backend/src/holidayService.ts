import { HOLIDAY_DATABASE, SUPPORTED_COUNTRIES } from './holidaysData';
import {
  BridgeDayOpportunity,
  CountryCode,
  CountryInfo,
  HolidaySummary,
  PublicHoliday
} from './types';

const MILLISECONDS_PER_DAY = 1000 * 60 * 60 * 24;

export class HolidayService {
  /**
   * Retrieves list of supported corporate countries.
   */
  public getSupportedCountries(): CountryInfo[] {
    return SUPPORTED_COUNTRIES;
  }

  /**
   * Retrieves holidays for a specified country and year.
   */
  public getHolidays(
    countryCode: CountryCode = 'US',
    year: number = 2027,
    referenceDate: Date = new Date()
  ): PublicHoliday[] {
    const key = `${countryCode}-${year}`;
    const list = HOLIDAY_DATABASE[key] || [];

    const refMidnight = new Date(
      referenceDate.getFullYear(),
      referenceDate.getMonth(),
      referenceDate.getDate()
    );

    return list.map((holiday) => {
      const [y, m, d] = holiday.date.split('-').map(Number);
      const holDate = new Date(y, m - 1, d);
      const diffMs = holDate.getTime() - refMidnight.getTime();
      const daysRemaining = Math.round(diffMs / MILLISECONDS_PER_DAY);

      return {
        ...holiday,
        daysRemaining
      };
    });
  }

  /**
   * Retrieves upcoming holidays relative to reference date.
   */
  public getUpcomingHolidays(
    countryCode: CountryCode = 'US',
    year: number = 2027,
    limit: number = 5,
    referenceDate: Date = new Date()
  ): PublicHoliday[] {
    const all = this.getHolidays(countryCode, year, referenceDate);
    return all
      .filter((h) => {
        return h.daysRemaining !== undefined ? h.daysRemaining >= 0 : true;
      })
      .slice(0, limit);
  }

  /**
   * Formats a local Date as YYYY-MM-DD without UTC timezone shifts.
   */
  private formatLocalDate(date: Date): string {
    const y = date.getFullYear();
    const m = String(date.getMonth() + 1).padStart(2, '0');
    const d = String(date.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
  }

  /**
   * Identifies PTO bridge day opportunities to maximize time off.
   */
  public findBridgeDays(
    countryCode: CountryCode = 'US',
    year: number = 2027
  ): BridgeDayOpportunity[] {
    const holidays = this.getHolidays(countryCode, year);
    const opportunities: BridgeDayOpportunity[] = [];

    for (const holiday of holidays) {
      const [y, m, d] = holiday.date.split('-').map(Number);
      const holDate = new Date(y, m - 1, d);
      const dayOfWeekNum = holDate.getDay(); // 0: Sun, 1: Mon, ... 5: Fri

      if (dayOfWeekNum === 4) {
        // Thursday holiday -> Bridge Friday for 4-day weekend (1 PTO day)
        const friday = new Date(holDate);
        friday.setDate(holDate.getDate() + 1);
        const fridayStr = this.formatLocalDate(friday);

        opportunities.push({
          holidayId: holiday.id,
          holidayName: holiday.name,
          holidayDate: holiday.date,
          holidayDayOfWeek: holiday.dayOfWeek,
          recommendedPtoDates: [fridayStr],
          totalDaysOff: 4,
          ptoDaysRequired: 1,
          reason: 'Take Friday off to get a 4-day weekend (Thu-Sun).'
        });
      } else if (dayOfWeekNum === 2) {
        // Tuesday holiday -> Bridge Monday for 4-day weekend (1 PTO day)
        const monday = new Date(holDate);
        monday.setDate(holDate.getDate() - 1);
        const mondayStr = this.formatLocalDate(monday);

        opportunities.push({
          holidayId: holiday.id,
          holidayName: holiday.name,
          holidayDate: holiday.date,
          holidayDayOfWeek: holiday.dayOfWeek,
          recommendedPtoDates: [mondayStr],
          totalDaysOff: 4,
          ptoDaysRequired: 1,
          reason: 'Take Monday off to get a 4-day weekend (Sat-Tue).'
        });
      } else if (dayOfWeekNum === 3) {
        // Wednesday holiday -> Take Thu & Fri or Mon & Tue for 5-day break
        const thursday = new Date(holDate);
        thursday.setDate(holDate.getDate() + 1);
        const friday = new Date(holDate);
        friday.setDate(holDate.getDate() + 2);

        opportunities.push({
          holidayId: holiday.id,
          holidayName: holiday.name,
          holidayDate: holiday.date,
          holidayDayOfWeek: holiday.dayOfWeek,
          recommendedPtoDates: [
            this.formatLocalDate(thursday),
            this.formatLocalDate(friday)
          ],
          totalDaysOff: 5,
          ptoDaysRequired: 2,
          reason: 'Take Thu & Fri off for a 5-day vacation (Wed-Sun).'
        });
      }
    }

    return opportunities;
  }

  /**
   * Generates holiday summary including upcoming holidays & PTO opportunities.
   */
  public getSummary(
    countryCode: CountryCode = 'US',
    year: number = 2027,
    referenceDate: Date = new Date()
  ): HolidaySummary {
    const holidays = this.getHolidays(countryCode, year, referenceDate);
    const upcoming = this.getUpcomingHolidays(
      countryCode,
      year,
      1,
      referenceDate
    );
    const bridgeDays = this.findBridgeDays(countryCode, year);

    const upcomingCount = holidays.filter(
      (h) => h.daysRemaining !== undefined && h.daysRemaining >= 0
    ).length;

    return {
      year,
      countryCode,
      totalPublicHolidays: holidays.length,
      upcomingHolidaysCount: upcomingCount,
      nextHoliday: upcoming.length > 0 ? upcoming[0] : null,
      holidays,
      bridgeDayOpportunities: bridgeDays
    };
  }
}
