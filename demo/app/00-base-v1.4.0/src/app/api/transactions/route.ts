import { NextResponse } from 'next/server';
import { z } from 'zod';
import { query } from '@/lib/db';

const Body = z.object({
  accountId: z.number().int().positive(),
  amount: z.number(),
  category: z.string().min(1),
});

export async function POST(request: Request) {
  const body = Body.parse(await request.json());
  await query('CALL loyalty.post_transaction($1, $2, $3)', [body.accountId, body.amount, body.category]);
  return NextResponse.json({ ok: true }, { status: 201 });
}
