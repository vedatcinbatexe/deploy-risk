import { capLabel } from './campaign-cap';
import { query } from './db';
import { getTierMultiplier, tierLabel } from './tier';

export interface PointsPreview {
  points: number;
  tier: string;
  cap: string | null;
}

export async function previewPoints(memberId: number, amount: number, category: string): Promise<PointsPreview> {
  const rows = await query<{ points: number; max_bonus_points: number | null }>(
    `SELECT loyalty.calc_points($1, $2, $3) AS points,
            (SELECT max(max_bonus_points) FROM loyalty.v_active_campaigns) AS max_bonus_points`,
    [memberId, amount, category],
  );
  const multiplier = await getTierMultiplier(memberId);
  return {
    points: rows[0]?.points ?? 0,
    tier: tierLabel(multiplier),
    cap: capLabel(rows[0]?.max_bonus_points ?? null),
  };
}
