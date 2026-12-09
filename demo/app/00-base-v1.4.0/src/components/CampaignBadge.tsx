import type { Campaign } from '@/lib/campaigns';

export function CampaignBadge({ campaign }: { campaign: Campaign }) {
  return (
    <span className="badge">
      {campaign.name}: ×{campaign.bonusMultiplier} points
    </span>
  );
}
