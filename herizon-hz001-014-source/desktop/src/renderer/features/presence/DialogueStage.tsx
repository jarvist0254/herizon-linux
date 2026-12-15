import type { ReactNode } from "react";

export type DialogueTurn = {
  id: string;
  role: "user" | "assistant";
  text: string;
  live?: boolean;
};

export default function DialogueStage({
  turns,
  children,
  split = false,
  liveCaption
}: {
  turns: DialogueTurn[];
  children: ReactNode;
  split?: boolean;
  liveCaption?: ReactNode;
}) {
  const you = turns.filter((turn) => turn.role === "user").slice(-4);
  const herizon = turns.filter((turn) => turn.role === "assistant").slice(-4);

  const herizonList = (
    <ol className="dialogue-col dialogue-herizon" aria-label="Herizon replies" data-testid="dialogue-herizon">
      {herizon.length === 0 ? (
        <li className="dialogue-empty">Herizon answers here.</li>
      ) : herizon.map((turn) => (
        <li key={turn.id} className={`dialogue-bubble dialogue-assistant${turn.live ? " dialogue-live" : ""}`}>
          <span className="dialogue-who">Herizon</span>
          <p>{turn.text}</p>
        </li>
      ))}
    </ol>
  );

  const youList = (
    <ol className="dialogue-col dialogue-you" aria-label="Your messages" data-testid="dialogue-you">
      {you.length === 0 ? (
        <li className="dialogue-empty">Your words land here.</li>
      ) : you.map((turn) => (
        <li key={turn.id} className={`dialogue-bubble dialogue-user${turn.live ? " dialogue-live" : ""}`}>
          <span className="dialogue-who">You</span>
          <p>{turn.text}</p>
        </li>
      ))}
    </ol>
  );

  return (
    <div className={`presence-stage${split ? " presence-stage-split" : ""}`} data-testid="presence-stage">
      <div className="dialogue-avatar">{children}</div>
      <div className="dialogue-rail">
        {herizonList}
        {liveCaption}
        {youList}
      </div>
    </div>
  );
}
