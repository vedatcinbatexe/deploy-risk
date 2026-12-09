import { query } from './db';

export async function getTierMultiplier(memberId: number): Promise<number> {
  const rows = await query<{ m: string }>('SELECT loyalty.get_tier_multiplier($1) AS m', [memberId]);
  return Number(rows[0]?.m ?? 1);
}

export function tierLabel(multiplier: number): string {
  if (multiplier >= 1.5) return 'Gold';
  if (multiplier >= 1.25) return 'Silver';
  return 'Basic';
}
