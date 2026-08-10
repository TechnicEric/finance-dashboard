/**
 * Pure net-worth projection math, extracted out of templates/projected.html so it can be
 * unit tested (see projection-math.test.js) independently of the DOM/Plotly/localStorage
 * glue that still lives inline in that template.
 *
 * Loaded as a plain classic <script> (no bundler/build step in this repo - see CLAUDE.md),
 * so this file uses no import/export syntax; it just assigns `window.ProjectionMath` at the
 * bottom. The same assignment also runs under Node (via `module.exports`) so the test suite
 * can import it directly.
 */

// Annual ⟷ monthly rate conversion (true compounding, not nominal/12).
function annualToMonthlyPct(a) {
  return (Math.pow(1 + (a || 0) / 100, 1 / 12) - 1) * 100;
}

function monthlyToAnnualPct(m) {
  return (Math.pow(1 + (m || 0) / 100, 12) - 1) * 100;
}

// Optimistic/pessimistic monthly rates, ± some annual percentage points.
function bandMonthlyRates(annualRatePct, varianceRatePts) {
  const v = Math.max(varianceRatePts || 0, 0);
  const optimisticAnnual = annualRatePct + v;
  const pessimisticAnnual = Math.max(annualRatePct - v, -99.9); // avoid fractional power of <= -100%
  return {
    optimisticMonthly: annualToMonthlyPct(optimisticAnnual),
    pessimisticMonthly: annualToMonthlyPct(pessimisticAnnual),
  };
}

// The user's own historical CAGR, from their net-worth history, if there's enough of it.
function computeHistoricalRate(dates, netWorths) {
  if (!netWorths || netWorths.length < 2) return null;
  const startVal = netWorths[0];
  const endVal = netWorths[netWorths.length - 1];
  if (startVal <= 0 || endVal <= 0) return null;
  const [y0, m0] = dates[0].split('-').map(Number);
  const [y1, m1] = dates[dates.length - 1].split('-').map(Number);
  const months = (y1 - y0) * 12 + (m1 - m0);
  if (months <= 0) return null;
  const monthlyPct = (Math.pow(endVal / startVal, 1 / months) - 1) * 100;
  return { monthlyPct, months };
}

// Compound projection (month-by-month, iterative).
function computeProjection(monthlyRatePct, monthlyContribution, years, startVal, startDate) {
  const monthlyRate = (monthlyRatePct || 0) / 100;
  let value = startVal;
  let [y, m] = startDate.split('-').map(Number);
  const labels = [startDate];
  const values = [value];
  for (let i = 0; i < years * 12; i++) {
    value = value * (1 + monthlyRate) + (monthlyContribution || 0);
    m += 1;
    if (m > 12) {
      m = 1;
      y += 1;
    }
    labels.push(`${y}-${String(m).padStart(2, '0')}`);
    values.push(value);
  }
  return { labels, values };
}

// Goal net worth: find when the projection crosses a target value.
const GOAL_SEARCH_CAP_MONTHS = 1200; // 100 years — beyond this we call it unreachable

function findGoalCrossing(monthlyRatePct, monthlyContribution, startVal, startDate, goal) {
  if (startVal >= goal) return { months: 0, label: startDate };
  const monthlyRate = (monthlyRatePct || 0) / 100;
  let value = startVal;
  let [y, m] = startDate.split('-').map(Number);
  for (let i = 1; i <= GOAL_SEARCH_CAP_MONTHS; i++) {
    value = value * (1 + monthlyRate) + (monthlyContribution || 0);
    m += 1;
    if (m > 12) {
      m = 1;
      y += 1;
    }
    if (value >= goal) return { months: i, label: `${y}-${String(m).padStart(2, '0')}` };
  }
  return null;
}

function formatDuration(months) {
  const y = Math.floor(months / 12);
  const m = months % 12;
  if (y === 0) return `${m} mo`;
  if (m === 0) return `${y} yr`;
  return `${y} yr ${m} mo`;
}

const ProjectionMath = {
  annualToMonthlyPct,
  monthlyToAnnualPct,
  bandMonthlyRates,
  computeHistoricalRate,
  computeProjection,
  findGoalCrossing,
  formatDuration,
  GOAL_SEARCH_CAP_MONTHS,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = ProjectionMath;
}
if (typeof window !== 'undefined') {
  window.ProjectionMath = ProjectionMath;
}
