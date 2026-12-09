import { describe, expect, it, vi } from 'vitest';

vi.mock('./db', () => ({ query: vi.fn(async () => [{ points: 120, max_bonus_points: 500 }]) }));
vi.mock('./tier', () => ({ getTierMultiplier: vi.fn(async () => 1.25), tierLabel: () => 'Silver' }));
vi.mock('./campaign-cap', () => ({ capLabel: (n: number | null) => (n === null ? null : `up to ${n}`) }));

import { previewPoints } from './points';

describe('previewPoints', () => {
  it('combines points, tier and the campaign cap', async () => {
    expect(await previewPoints(1, 100, 'grocery')).toEqual({ points: 120, tier: 'Silver', cap: 'up to 500' });
  });
});
