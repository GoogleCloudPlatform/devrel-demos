import { CountryCode, CountryInfo, PublicHoliday } from './types';

export const SUPPORTED_COUNTRIES: CountryInfo[] = [
  {
    code: 'US',
    name: 'United States',
    flag: '🇺🇸',
    defaultTimezone: 'America/New_York',
    totalHolidaysInYear: 11
  },
  {
    code: 'GB',
    name: 'United Kingdom',
    flag: '🇬🇧',
    defaultTimezone: 'Europe/London',
    totalHolidaysInYear: 8
  },
  {
    code: 'CA',
    name: 'Canada',
    flag: '🇨🇦',
    defaultTimezone: 'America/Toronto',
    totalHolidaysInYear: 10
  },
  {
    code: 'DE',
    name: 'Germany',
    flag: '🇩🇪',
    defaultTimezone: 'Europe/Berlin',
    totalHolidaysInYear: 9
  }
];

export const HOLIDAY_DATABASE: Record<string, PublicHoliday[]> = {
  // 2026 US Public & Federal Holidays
  'US-2026': [
    {
      id: 'us-2026-new-years-day',
      name: "New Year's Day",
      date: '2026-01-01',
      dayOfWeek: 'Thursday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'First day of the year according to the Gregorian calendar.'
    },
    {
      id: 'us-2026-mlk-day',
      name: 'Martin Luther King Jr. Day',
      date: '2026-01-19',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Honoring civil rights activist Martin Luther King Jr.'
    },
    {
      id: 'us-2026-presidents-day',
      name: "Presidents' Day",
      date: '2026-02-16',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Federal holiday celebrating US presidents.'
    },
    {
      id: 'us-2026-memorial-day',
      name: 'Memorial Day',
      date: '2026-05-25',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Honoring military personnel who died in the line of duty.'
    },
    {
      id: 'us-2026-juneteenth',
      name: 'Juneteenth National Independence Day',
      date: '2026-06-19',
      dayOfWeek: 'Friday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description:
        'Commemorating emancipation of enslaved African Americans.'
    },
    {
      id: 'us-2026-independence-day',
      name: 'Independence Day',
      date: '2026-07-03',
      dayOfWeek: 'Friday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Declaration of Independence (Observed Friday for July 4).'
    },
    {
      id: 'us-2026-labor-day',
      name: 'Labor Day',
      date: '2026-09-07',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Honoring the American labor movement and workers.'
    },
    {
      id: 'us-2026-columbus-day',
      name: 'Columbus Day / Indigenous Peoples Day',
      date: '2026-10-12',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Federal holiday in October.'
    },
    {
      id: 'us-2026-veterans-day',
      name: 'Veterans Day',
      date: '2026-11-11',
      dayOfWeek: 'Wednesday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description:
        'Honoring military veterans of the United States Armed Forces.'
    },
    {
      id: 'us-2026-thanksgiving',
      name: 'Thanksgiving Day',
      date: '2026-11-26',
      dayOfWeek: 'Thursday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Annual national holiday celebrating blessings of the year.'
    },
    {
      id: 'us-2026-christmas-day',
      name: 'Christmas Day',
      date: '2026-12-25',
      dayOfWeek: 'Friday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Celebration of Christmas.'
    }
  ],

  // 2026 GB Bank & Public Holidays
  'GB-2026': [
    {
      id: 'gb-2026-new-years-day',
      name: "New Year's Day",
      date: '2026-01-01',
      dayOfWeek: 'Thursday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'New Year celebration.'
    },
    {
      id: 'gb-2026-good-friday',
      name: 'Good Friday',
      date: '2026-04-03',
      dayOfWeek: 'Friday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Christian holiday commemorating the crucifixion of Jesus.'
    },
    {
      id: 'gb-2026-easter-monday',
      name: 'Easter Monday',
      date: '2026-04-06',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Day after Easter Sunday.'
    },
    {
      id: 'gb-2026-early-may',
      name: 'Early May Bank Holiday',
      date: '2026-05-04',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'First Monday in May bank holiday.'
    },
    {
      id: 'gb-2026-spring-bank',
      name: 'Spring Bank Holiday',
      date: '2026-05-25',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Last Monday in May bank holiday.'
    },
    {
      id: 'gb-2026-summer-bank',
      name: 'Summer Bank Holiday',
      date: '2026-08-31',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Late summer bank holiday in England and Wales.'
    },
    {
      id: 'gb-2026-christmas-day',
      name: 'Christmas Day',
      date: '2026-12-25',
      dayOfWeek: 'Friday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Christmas celebration.'
    },
    {
      id: 'gb-2026-boxing-day',
      name: 'Boxing Day',
      date: '2026-12-28',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Boxing Day observed on Monday (since Dec 26 is Saturday).'
    }
  ],

  // 2026 CA Public & Statutory Holidays
  'CA-2026': [
    {
      id: 'ca-2026-new-years-day',
      name: "New Year's Day",
      date: '2026-01-01',
      dayOfWeek: 'Thursday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: "First day of the year."
    },
    {
      id: 'ca-2026-good-friday',
      name: 'Good Friday',
      date: '2026-04-03',
      dayOfWeek: 'Friday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Good Friday statutory holiday.'
    },
    {
      id: 'ca-2026-victoria-day',
      name: 'Victoria Day',
      date: '2026-05-18',
      dayOfWeek: 'Monday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Celebration of the sovereign birthday.'
    },
    {
      id: 'ca-2026-canada-day',
      name: 'Canada Day',
      date: '2026-07-01',
      dayOfWeek: 'Wednesday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'National day of Canada.'
    },
    {
      id: 'ca-2026-civic-holiday',
      name: 'Civic Holiday',
      date: '2026-08-03',
      dayOfWeek: 'Monday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'First Monday in August.'
    },
    {
      id: 'ca-2026-labour-day',
      name: 'Labour Day',
      date: '2026-09-07',
      dayOfWeek: 'Monday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Celebration of workers.'
    },
    {
      id: 'ca-2026-truth-reconciliation',
      name: 'National Day for Truth and Reconciliation',
      date: '2026-09-30',
      dayOfWeek: 'Wednesday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description:
        'Honoring survivors and lost children of residential schools.'
    },
    {
      id: 'ca-2026-thanksgiving',
      name: 'Thanksgiving',
      date: '2026-10-12',
      dayOfWeek: 'Monday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Canadian Thanksgiving holiday.'
    },
    {
      id: 'ca-2026-remembrance-day',
      name: 'Remembrance Day',
      date: '2026-11-11',
      dayOfWeek: 'Wednesday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Honoring fallen armed forces members.'
    },
    {
      id: 'ca-2026-christmas-day',
      name: 'Christmas Day',
      date: '2026-12-25',
      dayOfWeek: 'Friday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Christmas Day statutory holiday.'
    }
  ],

  // 2026 DE Public Holidays
  'DE-2026': [
    {
      id: 'de-2026-neujahr',
      name: 'Neujahrstag (New Year)',
      date: '2026-01-01',
      dayOfWeek: 'Thursday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'New Year public holiday in Germany.'
    },
    {
      id: 'de-2026-karfreitag',
      name: 'Karfreitag (Good Friday)',
      date: '2026-04-03',
      dayOfWeek: 'Friday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Good Friday national holiday.'
    },
    {
      id: 'de-2026-ostermontag',
      name: 'Ostermontag (Easter Monday)',
      date: '2026-04-06',
      dayOfWeek: 'Monday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Easter Monday national holiday.'
    },
    {
      id: 'de-2026-tag-der-arbeit',
      name: 'Tag der Arbeit (Labor Day)',
      date: '2026-05-01',
      dayOfWeek: 'Friday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'International Workers Day.'
    },
    {
      id: 'de-2026-christi-himmelfahrt',
      name: 'Christi Himmelfahrt (Ascension Day)',
      date: '2026-05-14',
      dayOfWeek: 'Thursday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Ascension Day public holiday.'
    },
    {
      id: 'de-2026-pfingstmontag',
      name: 'Pfingstmontag (Whit Monday)',
      date: '2026-05-25',
      dayOfWeek: 'Monday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Whit Monday public holiday.'
    },
    {
      id: 'de-2026-deutsche-einheit',
      name: 'Tag der Deutschen Einheit',
      date: '2026-10-03',
      dayOfWeek: 'Saturday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Day of German Unity.'
    },
    {
      id: 'de-2026-weihnachten-1',
      name: '1. Weihnachtstag (Christmas)',
      date: '2026-12-25',
      dayOfWeek: 'Friday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'First Day of Christmas.'
    },
    {
      id: 'de-2026-weihnachten-2',
      name: '2. Weihnachtstag (Boxing Day)',
      date: '2026-12-26',
      dayOfWeek: 'Saturday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Second Day of Christmas.'
    }
  ],

  // 2027 US Public & Federal Holidays
  'US-2027': [
    {
      id: 'us-2027-new-years-day',
      name: "New Year's Day",
      date: '2027-01-01',
      dayOfWeek: 'Friday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'First day of the year according to the Gregorian calendar.'
    },
    {
      id: 'us-2027-mlk-day',
      name: 'Martin Luther King Jr. Day',
      date: '2027-01-18',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Honoring civil rights activist Martin Luther King Jr.'
    },
    {
      id: 'us-2027-presidents-day',
      name: "Presidents' Day",
      date: '2027-02-15',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Federal holiday celebrating US presidents.'
    },
    {
      id: 'us-2027-memorial-day',
      name: 'Memorial Day',
      date: '2027-05-31',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Honoring military personnel who died in the line of duty.'
    },
    {
      id: 'us-2027-juneteenth',
      name: 'Juneteenth National Independence Day',
      date: '2027-06-18',
      dayOfWeek: 'Friday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description:
        'Commemorating emancipation (Observed Friday for June 19).'
    },
    {
      id: 'us-2027-independence-day',
      name: 'Independence Day',
      date: '2027-07-05',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Declaration of Independence (Observed Monday for July 4).'
    },
    {
      id: 'us-2027-labor-day',
      name: 'Labor Day',
      date: '2027-09-06',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Honoring the American labor movement and workers.'
    },
    {
      id: 'us-2027-columbus-day',
      name: 'Columbus Day / Indigenous Peoples Day',
      date: '2027-10-11',
      dayOfWeek: 'Monday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Federal holiday in October.'
    },
    {
      id: 'us-2027-veterans-day',
      name: 'Veterans Day',
      date: '2027-11-11',
      dayOfWeek: 'Thursday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description:
        'Honoring military veterans of the United States Armed Forces.'
    },
    {
      id: 'us-2027-thanksgiving',
      name: 'Thanksgiving Day',
      date: '2027-11-25',
      dayOfWeek: 'Thursday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Annual national holiday celebrating blessings of the year.'
    },
    {
      id: 'us-2027-christmas-day',
      name: 'Christmas Day',
      date: '2027-12-24',
      dayOfWeek: 'Friday',
      countryCode: 'US',
      isObserved: true,
      type: 'public',
      description: 'Celebration of Christmas (Observed Friday for Dec 25).'
    }
  ],

  // 2027 GB Bank & Public Holidays
  'GB-2027': [
    {
      id: 'gb-2027-new-years-day',
      name: "New Year's Day",
      date: '2027-01-01',
      dayOfWeek: 'Friday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'New Year celebration.'
    },
    {
      id: 'gb-2027-good-friday',
      name: 'Good Friday',
      date: '2027-03-26',
      dayOfWeek: 'Friday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Christian holiday commemorating the crucifixion of Jesus.'
    },
    {
      id: 'gb-2027-easter-monday',
      name: 'Easter Monday',
      date: '2027-03-29',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Day after Easter Sunday.'
    },
    {
      id: 'gb-2027-early-may',
      name: 'Early May Bank Holiday',
      date: '2027-05-03',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'First Monday in May bank holiday.'
    },
    {
      id: 'gb-2027-spring-bank',
      name: 'Spring Bank Holiday',
      date: '2027-05-31',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Last Monday in May bank holiday.'
    },
    {
      id: 'gb-2027-summer-bank',
      name: 'Summer Bank Holiday',
      date: '2027-08-30',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Late summer bank holiday in England and Wales.'
    },
    {
      id: 'gb-2027-christmas-day',
      name: 'Christmas Day',
      date: '2027-12-27',
      dayOfWeek: 'Monday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Christmas observed on Monday (since Dec 25 is Saturday).'
    },
    {
      id: 'gb-2027-boxing-day',
      name: 'Boxing Day',
      date: '2027-12-28',
      dayOfWeek: 'Tuesday',
      countryCode: 'GB',
      isObserved: true,
      type: 'bank',
      description: 'Boxing Day observed on Tuesday (since Dec 26 is Sunday).'
    }
  ],

  // 2027 CA Public & Statutory Holidays
  'CA-2027': [
    {
      id: 'ca-2027-new-years-day',
      name: "New Year's Day",
      date: '2027-01-01',
      dayOfWeek: 'Friday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'First day of the year.'
    },
    {
      id: 'ca-2027-good-friday',
      name: 'Good Friday',
      date: '2027-03-26',
      dayOfWeek: 'Friday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Good Friday statutory holiday.'
    },
    {
      id: 'ca-2027-victoria-day',
      name: 'Victoria Day',
      date: '2027-05-24',
      dayOfWeek: 'Monday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Celebration of the sovereign birthday.'
    },
    {
      id: 'ca-2027-canada-day',
      name: 'Canada Day',
      date: '2027-07-01',
      dayOfWeek: 'Thursday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'National day of Canada.'
    },
    {
      id: 'ca-2027-civic-holiday',
      name: 'Civic Holiday',
      date: '2027-08-02',
      dayOfWeek: 'Monday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'First Monday in August.'
    },
    {
      id: 'ca-2027-labour-day',
      name: 'Labour Day',
      date: '2027-09-06',
      dayOfWeek: 'Monday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Celebration of workers.'
    },
    {
      id: 'ca-2027-truth-reconciliation',
      name: 'National Day for Truth and Reconciliation',
      date: '2027-09-30',
      dayOfWeek: 'Thursday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description:
        'Honoring survivors and lost children of residential schools.'
    },
    {
      id: 'ca-2027-thanksgiving',
      name: 'Thanksgiving',
      date: '2027-10-11',
      dayOfWeek: 'Monday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Canadian Thanksgiving holiday.'
    },
    {
      id: 'ca-2027-remembrance-day',
      name: 'Remembrance Day',
      date: '2027-11-11',
      dayOfWeek: 'Thursday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Honoring fallen armed forces members.'
    },
    {
      id: 'ca-2027-christmas-day',
      name: 'Christmas Day',
      date: '2027-12-25',
      dayOfWeek: 'Saturday',
      countryCode: 'CA',
      isObserved: true,
      type: 'public',
      description: 'Christmas Day statutory holiday.'
    }
  ],

  // 2027 DE Public Holidays
  'DE-2027': [
    {
      id: 'de-2027-neujahr',
      name: 'Neujahrstag (New Year)',
      date: '2027-01-01',
      dayOfWeek: 'Friday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'New Year public holiday in Germany.'
    },
    {
      id: 'de-2027-karfreitag',
      name: 'Karfreitag (Good Friday)',
      date: '2027-03-26',
      dayOfWeek: 'Friday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Good Friday national holiday.'
    },
    {
      id: 'de-2027-ostermontag',
      name: 'Ostermontag (Easter Monday)',
      date: '2027-03-29',
      dayOfWeek: 'Monday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Easter Monday national holiday.'
    },
    {
      id: 'de-2027-tag-der-arbeit',
      name: 'Tag der Arbeit (Labor Day)',
      date: '2027-05-01',
      dayOfWeek: 'Saturday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'International Workers Day.'
    },
    {
      id: 'de-2027-christi-himmelfahrt',
      name: 'Christi Himmelfahrt (Ascension Day)',
      date: '2027-05-06',
      dayOfWeek: 'Thursday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Ascension Day public holiday.'
    },
    {
      id: 'de-2027-pfingstmontag',
      name: 'Pfingstmontag (Whit Monday)',
      date: '2027-05-17',
      dayOfWeek: 'Monday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Whit Monday public holiday.'
    },
    {
      id: 'de-2027-deutsche-einheit',
      name: 'Tag der Deutschen Einheit',
      date: '2027-10-03',
      dayOfWeek: 'Sunday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Day of German Unity.'
    },
    {
      id: 'de-2027-weihnachten-1',
      name: '1. Weihnachtstag (Christmas)',
      date: '2027-12-25',
      dayOfWeek: 'Saturday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'First Day of Christmas.'
    },
    {
      id: 'de-2027-weihnachten-2',
      name: '2. Weihnachtstag (Boxing Day)',
      date: '2027-12-26',
      dayOfWeek: 'Sunday',
      countryCode: 'DE',
      isObserved: true,
      type: 'public',
      description: 'Second Day of Christmas.'
    }
  ]
};
