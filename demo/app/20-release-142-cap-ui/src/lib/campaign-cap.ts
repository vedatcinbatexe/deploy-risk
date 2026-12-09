const enabled = process.env.CAMPAIGN_CAP_ENABLED === 'true';

export function capLabel(maxBonusPoints: number | null): string | null {
  if (!enabled || maxBonusPoints === null) return null;
  return `up to ${maxBonusPoints} bonus points`;
}
