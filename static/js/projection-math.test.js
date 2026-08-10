import { describe, expect, it } from 'vitest';
import ProjectionMath from './projection-math.js';

const {
  annualToMonthlyPct,
  monthlyToAnnualPct,
  bandMonthlyRates,
  computeHistoricalRate,
  computeProjection,
  findGoalCrossing,
  formatDuration,
} = ProjectionMath;

describe('annualToMonthlyPct / monthlyToAnnualPct', () => {
  it('round-trips through both conversions', () => {
    for (const annual of [0, 3, 7, 12.68, 25]) {
      const monthly = annualToMonthlyPct(annual);
      expect(monthlyToAnnualPct(monthly)).toBeCloseTo(annual, 6);
    }
  });

  it('maps 0% annual to 0% monthly', () => {
    expect(annualToMonthlyPct(0)).toBeCloseTo(0, 10);
  });
});

describe('bandMonthlyRates', () => {
  it('widens the band by the variance in both directions', () => {
    const { optimisticMonthly, pessimisticMonthly } = bandMonthlyRates(7, 2);
    expect(optimisticMonthly).toBeCloseTo(annualToMonthlyPct(9), 10);
    expect(pessimisticMonthly).toBeCloseTo(annualToMonthlyPct(5), 10);
  });

  it('treats a negative variance as zero', () => {
    const { optimisticMonthly, pessimisticMonthly } = bandMonthlyRates(7, -5);
    expect(optimisticMonthly).toBeCloseTo(annualToMonthlyPct(7), 10);
    expect(pessimisticMonthly).toBeCloseTo(annualToMonthlyPct(7), 10);
  });

  it('floors the pessimistic annual rate at -99.9% to avoid a fractional power of <= -100%', () => {
    const { pessimisticMonthly } = bandMonthlyRates(-50, 100); // would otherwise be -150%
    expect(pessimisticMonthly).toBeCloseTo(annualToMonthlyPct(-99.9), 10);
  });
});

describe('computeProjection', () => {
  it('stays flat when rate and contribution are both zero', () => {
    const { labels, values } = computeProjection(0, 0, 2, 1000, '2024-01');
    expect(labels).toHaveLength(25); // 2 years * 12 months + the starting point
    expect(values.every((v) => v === 1000)).toBe(true);
  });

  it('compounds monthly and adds the contribution each month', () => {
    const { values } = computeProjection(1, 100, 1, 1000, '2024-01');
    // Month 1: 1000 * 1.01 + 100 = 1110
    expect(values[1]).toBeCloseTo(1110, 6);
    // Month 2: 1110 * 1.01 + 100 = 1221.1
    expect(values[2]).toBeCloseTo(1221.1, 6);
  });

  it('rolls month labels over into the next year', () => {
    const { labels } = computeProjection(0, 0, 1, 1000, '2024-12');
    expect(labels[0]).toBe('2024-12');
    expect(labels[1]).toBe('2025-01');
  });
});

describe('findGoalCrossing', () => {
  it('returns months: 0 immediately if the goal is already met', () => {
    const result = findGoalCrossing(1, 0, 1000, '2024-01', 500);
    expect(result).toEqual({ months: 0, label: '2024-01' });
  });

  it('finds the month a reachable goal is crossed', () => {
    // Matches the computeProjection case above: 1000 * 1.01 + 100 = 1110 after one month.
    const result = findGoalCrossing(1, 100, 1000, '2024-01', 1110);
    expect(result.months).toBe(1);
    expect(result.label).toBe('2024-02');
  });

  it('returns null for an unreachable goal (no growth, no contribution)', () => {
    const result = findGoalCrossing(0, 0, 1000, '2024-01', 5000);
    expect(result).toBeNull();
  });
});

describe('formatDuration', () => {
  it('formats zero months', () => {
    expect(formatDuration(0)).toBe('0 mo');
  });

  it('formats whole years', () => {
    expect(formatDuration(12)).toBe('1 yr');
  });

  it('formats years and months together', () => {
    expect(formatDuration(14)).toBe('1 yr 2 mo');
  });
});

describe('computeHistoricalRate', () => {
  it('returns null with fewer than two data points', () => {
    expect(computeHistoricalRate(['2024-01'], [1000])).toBeNull();
  });

  it('returns null when the start or end value is non-positive', () => {
    expect(computeHistoricalRate(['2024-01', '2024-02'], [0, 1000])).toBeNull();
    expect(computeHistoricalRate(['2024-01', '2024-02'], [1000, -5])).toBeNull();
  });

  it('computes a monthly CAGR consistent with computeProjection at 0 contribution', () => {
    const { monthlyPct, months } = computeHistoricalRate(['2024-01', '2025-01'], [1000, 1100]);
    expect(months).toBe(12);
    const { values } = computeProjection(monthlyPct, 0, 1, 1000, '2024-01');
    expect(values[values.length - 1]).toBeCloseTo(1100, 6);
  });
});
