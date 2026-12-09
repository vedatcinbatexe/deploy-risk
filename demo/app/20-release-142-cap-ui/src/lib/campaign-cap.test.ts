import { afterEach, describe, expect, it, vi } from 'vitest';

async function load(enabled: string) {
  vi.resetModules();
  vi.stubEnv('CAMPAIGN_CAP_ENABLED', enabled);
  return import('./campaign-cap');
}

afterEach(() => vi.unstubAllEnvs());

describe('capLabel', () => {
  it('describes the cap when the feature is on', async () => {
    const { capLabel } = await load('true');
    expect(capLabel(500)).toBe('up to 500 bonus points');
    expect(capLabel(null)).toBeNull();
  });

  it('hides the cap when the feature is off', async () => {
    const { capLabel } = await load('false');
    expect(capLabel(500)).toBeNull();
  });
});
