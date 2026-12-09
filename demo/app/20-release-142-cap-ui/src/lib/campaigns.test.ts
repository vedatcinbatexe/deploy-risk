import { describe, expect, it, vi } from 'vitest';

const query = vi.hoisted(() => vi.fn(async () => [{ id: 1, name: 'Spring', maxBonusPoints: 500 }]));
vi.mock('./db', () => ({ query }));

import { getActiveCampaigns } from './campaigns';

describe('getActiveCampaigns', () => {
  it('reads the cap from v_active_campaigns', async () => {
    const campaigns = await getActiveCampaigns();
    expect(campaigns[0]?.maxBonusPoints).toBe(500);
    expect(String(query.mock.calls[0]?.[0])).toContain('max_bonus_points');
  });
});
