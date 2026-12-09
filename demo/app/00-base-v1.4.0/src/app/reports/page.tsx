import { getDailyPoints } from '@/lib/reports';

export default async function ReportsPage() {
  const rows = await getDailyPoints();
  return (
    <table>
      <thead>
        <tr><th>Day</th><th>Points</th></tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.day}><td>{r.day}</td><td>{r.points}</td></tr>
        ))}
      </tbody>
    </table>
  );
}
