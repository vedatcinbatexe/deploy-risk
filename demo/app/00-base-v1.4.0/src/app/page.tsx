import { CampaignBadge } from '@/components/CampaignBadge';
import { getActiveCampaigns } from '@/lib/campaigns';

export default async function HomePage() {
  const campaigns = await getActiveCampaigns();
  return (
    <main>
      <h1>Your loyalty points</h1>
      <section>
        {campaigns.map((c) => (
          <CampaignBadge key={c.id} campaign={c} />
        ))}
      </section>
    </main>
  );
}
