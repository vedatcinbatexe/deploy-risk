import { subDays } from 'date-fns';
import { NextResponse } from 'next/server';
import { query } from '@/lib/db';

const EXPIRY_DAYS = Number(process.env.POINTS_EXPIRY_DAYS ?? '365');

export async function GET() {
  const before = subDays(new Date(), EXPIRY_DAYS);
  const rows = await query<{ points: string }>('SELECT loyalty.points_expiring($1) AS points', [before]);
  return NextResponse.json({ before: before.toISOString(), points: Number(rows[0]?.points ?? 0) });
}
