import { query } from './db';

export interface DailyPoints {
  day: string;
  points: number;
  txnCount: number;
}

export async function getDailyPoints(): Promise<DailyPoints[]> {
  return query<DailyPoints>(
    'SELECT day, points, txn_count AS "txnCount" FROM reporting.v_daily_points ORDER BY day DESC LIMIT 30',
  );
}
