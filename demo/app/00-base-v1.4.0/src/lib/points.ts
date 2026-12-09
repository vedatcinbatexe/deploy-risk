import { query } from './db';
import { getTierMultiplier, tierLabel } from './tier';

export interface PointsPreview {
  points: number;
  tier: string;
}

export async function previewPoints(memberId: number, amount: number, category: string): Promise<PointsPreview> {
  const rows = await query<{ points: number }>(
    'SELECT loyalty.calc_points($1, $2, $3) AS points',
    [memberId, amount, category],
  );
  const multiplier = await getTierMultiplier(memberId);
  return { points: rows[0]?.points ?? 0, tier: tierLabel(multiplier) };
}
