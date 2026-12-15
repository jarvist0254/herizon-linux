import { BUSINESS_ROSTER, type CrewAssignment } from "./teamMembers";

export default function CrewBoard({
  board = [],
  compact = false
}: {
  board?: CrewAssignment[];
  compact?: boolean;
}) {
  const rows = BUSINESS_ROSTER.map((member) => {
    const hit = board.find((row) => row.role === member.id || row.role.replace(/_/g, " ") === member.name.toLowerCase());
    return {
      id: member.id,
      name: member.name,
      task: hit?.task && hit.task !== "idle" ? hit.task : "idle",
      status: hit?.status ?? "idle"
    };
  });
  return (
    <ul className={`crew-board${compact ? " crew-board-compact" : ""}`} data-testid="crew-board">
      {rows.map((row) => (
        <li key={row.id} data-crew-role={row.id} data-crew-status={row.status}>
          <strong>{row.name}</strong>
          <span>{row.status === "idle" ? "Idle" : row.task}</span>
        </li>
      ))}
    </ul>
  );
}
