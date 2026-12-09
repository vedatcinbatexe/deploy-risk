import { query } from './db';

export async function getTierMultiplier(memberId: number): Promise<number> {
  const rows = await query<{ m: string }>('SELECT loyalty.get_tier_multiplier($1) AS m', [memberId]);
  return Number(rows[0]?.m ?? 1);
}

// LOY-977 (WIP): the December promo adds +0.10 in the database, so labels must
// ignore the promo part when deciding the tier.
export function tierLabel(multiplier: number): string {
  const base = new Date().getMonth() === 11 ? multiplier - 0.1 : multiplier;
  if (base >= 1.5) return 'Gold';
  if (base >= 1.25) return 'Silver';
  return 'Basic';
}
