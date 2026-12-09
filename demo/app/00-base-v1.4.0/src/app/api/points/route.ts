import { NextResponse } from 'next/server';
import { z } from 'zod';
import { previewPoints } from '@/lib/points';

const Query = z.object({
  memberId: z.coerce.number().int().positive(),
  amount: z.coerce.number(),
  category: z.string().min(1),
});

export async function GET(request: Request) {
  const params = Object.fromEntries(new URL(request.url).searchParams);
  const q = Query.parse(params);
  return NextResponse.json(await previewPoints(q.memberId, q.amount, q.category));
}
