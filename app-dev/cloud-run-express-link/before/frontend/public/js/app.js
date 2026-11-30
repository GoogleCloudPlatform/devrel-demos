/**
 * Corporate Vacation App Application Controller
 */

// Demo Employee Profiles
const EMPLOYEE_PROFILES = {
  alex: {
    name: 'Alex Morgan',
    role: 'Engineering Lead',
    avatar: 'AM',
    country: 'US',
    email: 'alex.morgan@company.internal'
  },
  sarah: {
    name: 'Sarah Jenkins',
    role: 'Staff Product Manager',
    avatar: 'SJ',
    country: 'GB',
    email: 'sarah.jenkins@company.internal'
  },
  liam: {
    name: 'Liam O’Connor',
    role: 'Marketing Director',
    avatar: 'LO',
    country: 'CA',
    email: 'liam.oconnor@company.internal'
  },
  hannah: {
    name: 'Hannah Weber',
    role: 'Head of Operations',
    avatar: 'HW',
    country: 'DE',
    email: 'hannah.weber@company.internal'
  }
};

class VacationApp {
  constructor() {
    this.currentUser = null;
    this.holidays = [];
    this.summary = null;
    this.bridgeDays = [];
    this.currentCountry = 'US';
    this.currentYear = 2026;
    this.currentFilter = 'all'; // 'all', 'upcoming', 'past'
    this.searchQuery = '';

    this.bindDomElements();
    this.attachEventListeners();
  }

  bindDomElements() {
    // Auth & Navigation
    this.authScreen = document.getElementById('authScreen');
    this.mainDashboard = document.getElementById('mainDashboard');
    this.loginForm = document.getElementById('loginForm');
    this.employeeSelect = document.getElementById('employeeSelect');
    this.workEmail = document.getElementById('workEmail');
    this.userProfileSection = document.getElementById('userProfileSection');
    this.userAvatar = document.getElementById('userAvatar');
    this.userName = document.getElementById('userName');
    this.userRole = document.getElementById('userRole');
    this.logoutBtn = document.getElementById('logoutBtn');
    this.backendStatusLabel = document.getElementById('backendStatusLabel');

    // Controls
    this.countrySelect = document.getElementById('countrySelect');
    this.yearSelect = document.getElementById('yearSelect');
    this.searchHolidays = document.getElementById('searchHolidays');
    this.exportIcalBtn = document.getElementById('exportIcalBtn');

    // KPIs
    this.nextHolidayName = document.getElementById('nextHolidayName');
    this.nextHolidayDate = document.getElementById('nextHolidayDate');
    this.totalHolidaysCount = document.getElementById('totalHolidaysCount');
    this.remainingHolidaysCount = document.getElementById(
      'remainingHolidaysCount'
    );
    this.bridgeDaysCount = document.getElementById('bridgeDaysCount');

    // Tables & Tabs
    this.tableTitle = document.getElementById('tableTitle');
    this.holidaysTableBody = document.getElementById('holidaysTableBody');
    this.noResultsState = document.getElementById('noResultsState');
    this.bridgeCardsContainer = document.getElementById('bridgeCardsContainer');
    this.quarterContainer = document.getElementById('quarterContainer');
    this.tabButtons = document.querySelectorAll('.tab-btn');
    this.filterChips = document.querySelectorAll('.filter-chip');
  }

  attachEventListeners() {
    // Dynamic email update on profile selection
    this.employeeSelect?.addEventListener('change', (e) => {
      const target = e.target;
      const profile = EMPLOYEE_PROFILES[target.value];
      if (profile && this.workEmail) {
        this.workEmail.value = profile.email;
      }
    });

    // Login submit
    this.loginForm?.addEventListener('submit', (e) => {
      e.preventDefault();
      const profileKey = this.employeeSelect.value;
      const profile = EMPLOYEE_PROFILES[profileKey];
      this.login(profile);
    });

    // Logout
    this.logoutBtn?.addEventListener('click', () => {
      this.logout();
    });

    // Controls
    this.countrySelect?.addEventListener('change', (e) => {
      this.currentCountry = e.target.value;
      this.fetchDashboardData();
    });

    this.yearSelect?.addEventListener('change', (e) => {
      this.currentYear = parseInt(e.target.value, 10);
      this.fetchDashboardData();
    });

    this.searchHolidays?.addEventListener('input', (e) => {
      this.searchQuery = e.target.value.toLowerCase().trim();
      this.renderHolidaysTable();
    });

    this.exportIcalBtn?.addEventListener('click', () => {
      this.handleIcalExport();
    });

    // Tab buttons
    this.tabButtons.forEach((btn) => {
      btn.addEventListener('click', () => {
        const targetTab = btn.getAttribute('data-tab');
        this.switchTab(targetTab);
      });
    });

    // Filter chips
    this.filterChips.forEach((chip) => {
      chip.addEventListener('click', () => {
        this.filterChips.forEach((c) => c.classList.remove('active'));
        chip.classList.add('active');
        this.currentFilter = chip.getAttribute('data-filter') || 'all';
        this.renderHolidaysTable();
      });
    });
  }

  async init() {
    await window.apiClient.init();
    // Check saved session
    const savedUser = localStorage.getItem('vacation_app_user');
    if (savedUser) {
      try {
        const user = JSON.parse(savedUser);
        this.login(user);
      } catch (e) {
        console.error('Failed to parse saved user', e);
      }
    }
  }

  login(user) {
    this.currentUser = user;
    localStorage.setItem('vacation_app_user', JSON.stringify(user));

    if (this.userName) this.userName.textContent = user.name;
    if (this.userRole) this.userRole.textContent = user.role;
    if (this.userAvatar) this.userAvatar.textContent = user.avatar;

    this.currentCountry = user.country || 'US';
    if (this.countrySelect) {
      this.countrySelect.value = this.currentCountry;
    }

    this.authScreen?.classList.add('hidden');
    this.userProfileSection?.classList.remove('hidden');
    this.mainDashboard?.classList.remove('hidden');

    this.fetchDashboardData();
  }

  logout() {
    this.currentUser = null;
    localStorage.removeItem('vacation_app_user');

    this.authScreen?.classList.remove('hidden');
    this.userProfileSection?.classList.add('hidden');
    this.mainDashboard?.classList.add('hidden');
  }

  async fetchDashboardData() {
    try {
      if (this.backendStatusLabel) {
        this.backendStatusLabel.textContent = 'Fetching Data...';
      }

      const [summary, holidays, bridgeDays] = await Promise.all([
        window.apiClient.getSummary(this.currentCountry, this.currentYear),
        window.apiClient.getHolidays(this.currentCountry, this.currentYear),
        window.apiClient.getBridgeDays(this.currentCountry, this.currentYear)
      ]);

      this.summary = summary;
      this.holidays = holidays;
      this.bridgeDays = bridgeDays;

      if (this.backendStatusLabel) {
        this.backendStatusLabel.textContent = 'Backend Connected';
      }

      this.renderKpis();
      this.renderHolidaysTable();
      this.renderBridgeDays();
      this.renderQuarterDistribution();
    } catch (err) {
      console.error('Error fetching dashboard data:', err);
      if (this.backendStatusLabel) {
        this.backendStatusLabel.textContent = 'Connection Issue';
      }
    }
  }

  renderKpis() {
    if (!this.summary) return;

    if (this.nextHolidayName && this.nextHolidayDate) {
      if (this.summary.nextHoliday) {
        const h = this.summary.nextHoliday;
        this.nextHolidayName.textContent = h.name;
        const daysText =
          h.daysRemaining === 0
            ? 'Today'
            : h.daysRemaining === 1
            ? 'Tomorrow'
            : `In ${h.daysRemaining} days`;
        this.nextHolidayDate.textContent = `${this.formatDisplayDate(
          h.date
        )} (${daysText})`;
      } else {
        this.nextHolidayName.textContent = 'No more this year';
        this.nextHolidayDate.textContent = 'All holidays passed';
      }
    }

    if (this.totalHolidaysCount) {
      const count = this.summary.totalPublicHolidays;
      this.totalHolidaysCount.textContent = `${count} Days`;
    }

    if (this.remainingHolidaysCount) {
      const count = this.summary.upcomingHolidaysCount;
      this.remainingHolidaysCount.textContent = `${count} Days`;
    }

    if (this.bridgeDaysCount) {
      const count = this.bridgeDays.length;
      this.bridgeDaysCount.textContent = `${count} Opportunities`;
    }
  }

  renderHolidaysTable() {
    if (!this.holidaysTableBody) return;

    const filtered = this.holidays.filter((h) => {
      // Status filter
      if (this.currentFilter === 'upcoming' && (h.daysRemaining ?? 0) < 0) {
        return false;
      }
      if (this.currentFilter === 'past' && (h.daysRemaining ?? 0) >= 0) {
        return false;
      }

      // Text search
      if (this.searchQuery) {
        const nameMatch = h.name.toLowerCase().includes(this.searchQuery);
        const descMatch = h.description
          .toLowerCase()
          .includes(this.searchQuery);
        const dateMatch = h.date.includes(this.searchQuery);
        return nameMatch || descMatch || dateMatch;
      }

      return true;
    });

    this.holidaysTableBody.innerHTML = '';

    if (filtered.length === 0) {
      this.noResultsState?.classList.remove('hidden');
      return;
    }

    this.noResultsState?.classList.add('hidden');

    for (const h of filtered) {
      const tr = document.createElement('tr');

      const isUpcoming = (h.daysRemaining ?? 0) >= 0;
      let statusBadge = '';
      if (h.daysRemaining === 0) {
        statusBadge = '<span class="badge badge-upcoming">Today</span>';
      } else if (isUpcoming) {
        statusBadge =
          `<span class="badge badge-upcoming">In ${h.daysRemaining}d</span>`;
      } else {
        statusBadge = '<span class="badge badge-past">Passed</span>';
      }

      const formattedDate = this.formatDisplayDate(h.date);

      tr.innerHTML = `
        <td><strong>${formattedDate}</strong></td>
        <td>${h.dayOfWeek}</td>
        <td class="holiday-name-cell">
          <div>${h.name}</div>
          <div class="holiday-desc-subtext">${h.description}</div>
        </td>
        <td>
          <span class="badge">${h.type.toUpperCase()}</span>
        </td>
        <td>${statusBadge}</td>
      `;

      this.holidaysTableBody.appendChild(tr);
    }
  }

  renderBridgeDays() {
    if (!this.bridgeCardsContainer) return;
    this.bridgeCardsContainer.innerHTML = '';

    if (this.bridgeDays.length === 0) {
      this.bridgeCardsContainer.innerHTML = `
        <div class="empty-state">
          <p>No bridge day opportunities found for this year.</p>
        </div>
      `;
      return;
    }

    for (const opp of this.bridgeDays) {
      const card = document.createElement('div');
      card.className = 'bridge-card';

      const ptoDatesFormatted = opp.recommendedPtoDates
        .map((d) => this.formatDisplayDate(d))
        .join(', ');

      card.innerHTML = `
        <div class="bridge-header">
          <div>
            <div class="bridge-title">${opp.holidayName}</div>
            <div class="bridge-meta">${this.formatDisplayDate(
              opp.holidayDate
            )} (${opp.holidayDayOfWeek})</div>
          </div>
          <span class="badge badge-upcoming">
            +${opp.totalDaysOff - opp.ptoDaysRequired} Extra Days
          </span>
        </div>

        <div class="bridge-stats">
          <div class="bridge-stat-item">
            <div class="bridge-stat-label">PTO Needed</div>
            <div class="bridge-stat-value">${opp.ptoDaysRequired} Day</div>
          </div>
          <div class="bridge-stat-item">
            <div class="bridge-stat-label">Total Time Off</div>
            <div class="bridge-stat-value">${opp.totalDaysOff} Days</div>
          </div>
        </div>

        <div class="bridge-reason">
          <strong>Recommended Action:</strong> Request PTO on
          <em>${ptoDatesFormatted}</em>. ${opp.reason}
        </div>
      `;

      this.bridgeCardsContainer.appendChild(card);
    }
  }

  renderQuarterDistribution() {
    if (!this.quarterContainer) return;
    this.quarterContainer.innerHTML = '';

    const quarters = {
      Q1: { name: 'Q1 (Jan - Mar)', list: [] },
      Q2: { name: 'Q2 (Apr - Jun)', list: [] },
      Q3: { name: 'Q3 (Jul - Sep)', list: [] },
      Q4: { name: 'Q4 (Oct - Dec)', list: [] }
    };

    for (const h of this.holidays) {
      const month = parseInt(h.date.split('-')[1], 10);
      if (month >= 1 && month <= 3) quarters.Q1.list.push(h);
      else if (month >= 4 && month <= 6) quarters.Q2.list.push(h);
      else if (month >= 7 && month <= 9) quarters.Q3.list.push(h);
      else if (month >= 10 && month <= 12) quarters.Q4.list.push(h);
    }

    for (const [, qData] of Object.entries(quarters)) {
      const card = document.createElement('div');
      card.className = 'quarter-card';

      let itemsHtml = '';
      if (qData.list.length === 0) {
        itemsHtml = '<p class="holiday-desc-subtext">No public holidays</p>';
      } else {
        itemsHtml = qData.list
          .map(
            (item) => `
          <div class="quarter-holiday-item">
            <span>${item.name}</span>
            <span>${this.formatShortDate(item.date)}</span>
          </div>
        `
          )
          .join('');
      }

      card.innerHTML = `
        <div class="quarter-title">
          <span>${qData.name}</span>
          <span class="badge" style="float: right;">${qData.list.length}</span>
        </div>
        <div>${itemsHtml}</div>
      `;

      this.quarterContainer.appendChild(card);
    }
  }

  switchTab(targetTabId) {
    this.tabButtons.forEach((btn) => {
      btn.classList.toggle(
        'active',
        btn.getAttribute('data-tab') === targetTabId
      );
    });

    const panes = ['holidaysTable', 'bridgeOptimizer', 'quarterSummary'];
    panes.forEach((paneId) => {
      const pane = document.getElementById(`tab-${paneId}`);
      if (pane) {
        pane.classList.toggle('hidden', paneId !== targetTabId);
      }
    });
  }

  handleIcalExport() {
    const url = window.apiClient.getIcalDownloadUrl(
      this.currentCountry,
      this.currentYear
    );
    window.open(url, '_blank');
  }

  formatDisplayDate(dateStr) {
    const [y, m, d] = dateStr.split('-').map(Number);
    const date = new Date(y, m - 1, d);
    return date.toLocaleDateString('en-US', {
      month: 'short',
      day: 'numeric',
      year: 'numeric'
    });
  }

  formatShortDate(dateStr) {
    const [y, m, d] = dateStr.split('-').map(Number);
    const date = new Date(y, m - 1, d);
    return date.toLocaleDateString('en-US', {
      month: 'short',
      day: 'numeric'
    });
  }
}

// Initialize Application when DOM is ready
document.addEventListener('DOMContentLoaded', () => {
  const app = new VacationApp();
  app.init();
});
