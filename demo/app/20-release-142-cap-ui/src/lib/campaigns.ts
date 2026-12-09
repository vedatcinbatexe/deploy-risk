import { query } from './db';

export interface Campaign {
  id: number;
  name: string;
  merchantCategory: string | null;
  bonusMultiplier: number;
  endsAt: string;
  maxBonusPoints: number | null;
}

export async function getActiveCampaigns(): Promise<Campaign[]> {
  return query<Campaign>(
    `SELECT id,
            name,
            merchant_category AS "merchantCategory",
            bonus_multiplier  AS "bonusMultiplier",
            ends_at           AS "endsAt",
            max_bonus_points  AS "maxBonusPoints"
       FROM loyalty.v_active_campaigns
      ORDER BY ends_at`,
  );
}
