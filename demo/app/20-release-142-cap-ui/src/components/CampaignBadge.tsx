import { capLabel } from '@/lib/campaign-cap';
import type { Campaign } from '@/lib/campaigns';

export function CampaignBadge({ campaign }: { campaign: Campaign }) {
  const cap = capLabel(campaign.maxBonusPoints);
  return (
    <span className="badge">
      {campaign.name}: ×{campaign.bonusMultiplier} points
      {cap && <small> ({cap})</small>}
    </span>
  );
}
