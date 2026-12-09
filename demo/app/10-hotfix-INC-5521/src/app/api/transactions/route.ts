import { NextResponse } from 'next/server';
import { z } from 'zod';
import { query } from '@/lib/db';

const Body = z.object({
  accountId: z.number().int().positive(),
  // INC-5521: negative amounts created negative points
  amount: z.number().positive(),
  category: z.string().min(1),
});

export async function POST(request: Request) {
  const parsed = Body.safeParse(await request.json());
  if (!parsed.success) {
    return NextResponse.json({ error: parsed.error.flatten() }, { status: 400 });
  }
  const body = parsed.data;
  await query('CALL loyalty.post_transaction($1, $2, $3)', [body.accountId, body.amount, body.category]);
  return NextResponse.json({ ok: true }, { status: 201 });
}
