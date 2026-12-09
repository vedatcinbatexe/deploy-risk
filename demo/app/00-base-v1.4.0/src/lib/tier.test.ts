import { describe, expect, it, vi } from 'vitest';

vi.mock('./db', () => ({ query: vi.fn(async () => [{ m: '1.5' }]) }));

import { getTierMultiplier, tierLabel } from './tier';

describe('tierLabel', () => {
  it('maps multipliers to tiers', () => {
    expect(tierLabel(1.5)).toBe('Gold');
    expect(tierLabel(1.25)).toBe('Silver');
    expect(tierLabel(1)).toBe('Basic');
  });
});

describe('getTierMultiplier', () => {
  it('reads the multiplier from the database', async () => {
    expect(await getTierMultiplier(7)).toBe(1.5);
  });
});
