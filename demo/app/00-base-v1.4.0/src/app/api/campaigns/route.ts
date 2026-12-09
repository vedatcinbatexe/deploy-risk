import { NextResponse } from 'next/server';
import { getActiveCampaigns } from '@/lib/campaigns';

export async function GET() {
  return NextResponse.json(await getActiveCampaigns());
}
