export type CountryCode = 'US' | 'GB' | 'CA' | 'DE';

export type HolidayType = 'public' | 'bank' | 'company' | 'observance';

export interface PublicHoliday {
  id: string;
  name: string;
  date: string; // ISO format: YYYY-MM-DD
  dayOfWeek: string;
  countryCode: CountryCode;
  isObserved: boolean;
  type: HolidayType;
  description: string;
  daysRemaining?: number;
}

export interface CountryInfo {
  code: CountryCode;
  name: string;
  flag: string;
  defaultTimezone: string;
  totalHolidaysInYear: number;
}

export interface BridgeDayOpportunity {
  holidayId: string;
  holidayName: string;
  holidayDate: string;
  holidayDayOfWeek: string;
  recommendedPtoDates: string[];
  totalDaysOff: number;
  ptoDaysRequired: number;
  reason: string;
}

export interface HolidaySummary {
  year: number;
  countryCode: CountryCode;
  totalPublicHolidays: number;
  upcomingHolidaysCount: number;
  nextHoliday: PublicHoliday | null;
  holidays: PublicHoliday[];
  bridgeDayOpportunities: BridgeDayOpportunity[];
}
