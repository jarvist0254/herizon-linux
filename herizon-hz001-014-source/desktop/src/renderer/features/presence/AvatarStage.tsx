import { useEffect, useId, useRef, useState, type MouseEvent } from "react";
import {
  presenceStateLabel,
  speakingEnvelope,
  type PresenceEmbodiment,
  type PresenceState
} from "./presenceState";

export default function AvatarStage({
  state,
  embodiment,
  audioEnvelope,
  reducedMotion = false,
  compact = false,
  accent = "solo",
  labelName = "Herizon"
}: {
  state: PresenceState;
  embodiment: PresenceEmbodiment;
  audioEnvelope?: number;
  reducedMotion?: boolean;
  compact?: boolean;
  accent?: "solo" | "lead" | "review" | "scout" | "ops" | "finance" | "comms" | "specialist";
  labelName?: string;
}) {
  const uid = useId().replace(/:/g, "");
  const stageRef = useRef<HTMLDivElement>(null);
  const [tick, setTick] = useState(0);
  const [nod, setNod] = useState(false);
  const phase = useRef(Math.random() * Math.PI * 2);
  const blinkRate = useRef(740 + Math.random() * 520);

  useEffect(() => {
    if (reducedMotion) return;
    let raf = 0;
    const loop = (now: number) => {
      setTick(now);
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [reducedMotion]);

  const speak = typeof audioEnvelope === "number"
    ? audioEnvelope
    : state === "speaking" && !reducedMotion
      ? speakingEnvelope(tick)
      : 0;
  const listen = state === "listening" && !reducedMotion ? 0.4 + Math.sin(tick / 160) * 0.18 : 0;
  const label = presenceStateLabel(state);
  const modeClass = embodiment === "luminous-core" ? "avatar-luminous" : "avatar-bust";
  const eyeGlow = 0.55 + listen + speak * 0.4;
  const mouthOpen = speak > 0.04;
  const visorOpen = mouthOpen ? 6 + speak * 14 : 2;
  const blink = !reducedMotion && Math.sin(tick / blinkRate.current + phase.current) > 0.97 ? 0.12 : 1;

  const look = (event: MouseEvent<HTMLDivElement>) => {
    if (compact || reducedMotion || !stageRef.current) return;
    const box = stageRef.current.getBoundingClientRect();
    const nx = ((event.clientX - box.left) / Math.max(1, box.width)) * 2 - 1;
    const ny = ((event.clientY - box.top) / Math.max(1, box.height)) * 2 - 1;
    stageRef.current.style.setProperty("--look-x", nx.toFixed(3));
    stageRef.current.style.setProperty("--look-y", ny.toFixed(3));
  };

  const resetLook = () => {
    if (!stageRef.current) return;
    stageRef.current.style.setProperty("--look-x", "0");
    stageRef.current.style.setProperty("--look-y", "0");
  };

  const greet = () => {
    if (compact || reducedMotion) return;
    setNod(true);
    window.setTimeout(() => setNod(false), 480);
  };

  return (
    <div
      ref={stageRef}
      className={`avatar-stage avatar-accent-${accent} ${modeClass} avatar-state-${state}${compact ? " avatar-compact" : ""}${reducedMotion ? " avatar-reduced" : ""}${nod ? " avatar-nod" : ""}`}
      data-embodiment={embodiment}
      data-presence-state={state}
      data-testid={compact ? "avatar-stage-compact" : "avatar-stage"}
      aria-label={`${labelName} presence, ${label}. Click to greet.`}
      role="img"
      onMouseMove={look}
      onMouseLeave={resetLook}
      onClick={greet}
    >
      <div className="avatar-glow" aria-hidden="true" />
      {!compact && embodiment !== "luminous-core" && (
        <div className="herizon-motes" aria-hidden="true">
          <i /><i /><i /><i /><i /><i />
        </div>
      )}
      {embodiment === "luminous-core" ? (
        <div
          className="luminous-core"
          aria-hidden="true"
          data-testid="luminous-core"
        >
          <span className="core-ring core-ring-outer" />
          <span className="core-ring core-ring-mid" />
          <span className="core-orb" style={{ opacity: 0.72 + speak * 0.28 }} />
        </div>
      ) : (
        <div className="bust-silhouette" aria-hidden="true" data-testid="bust-silhouette">
          <svg viewBox="0 0 260 330" className="bust-svg" role="presentation">
            <defs>
              <linearGradient id={`${uid}-shell`} x1="0%" y1="0%" x2="0%" y2="100%">
                <stop offset="0%" stopColor="#1a4c58" />
                <stop offset="38%" stopColor="#0c1d26" />
                <stop offset="100%" stopColor="#05080c" />
              </linearGradient>
              <linearGradient id={`${uid}-plate`} x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stopColor="#2a6b76" />
                <stop offset="55%" stopColor="#10242c" />
                <stop offset="100%" stopColor="#071016" />
              </linearGradient>
              <linearGradient id={`${uid}-visor`} x1="0%" y1="0%" x2="100%" y2="0%">
                <stop offset="0%" stopColor="#08343c" />
                <stop offset="35%" stopColor="currentColor" />
                <stop offset="50%" stopColor="var(--accent-hot)" />
                <stop offset="65%" stopColor="currentColor" />
                <stop offset="100%" stopColor="#08343c" />
              </linearGradient>
              <radialGradient id={`${uid}-core`} cx="50%" cy="40%" r="50%">
                <stop offset="0%" stopColor="#f8fffd" />
                <stop offset="45%" stopColor="currentColor" />
                <stop offset="100%" stopColor="#12343c" />
              </radialGradient>
              <linearGradient id={`${uid}-fade`} x1="0%" y1="0%" x2="0%" y2="100%">
                <stop offset="0%" stopColor="currentColor" stopOpacity="0.35" />
                <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
              </linearGradient>
              <filter id={`${uid}-glow`} x="-30%" y="-30%" width="160%" height="160%">
                <feGaussianBlur stdDeviation="2.4" result="blur" />
                <feMerge>
                  <feMergeNode in="blur" />
                  <feMergeNode in="SourceGraphic" />
                </feMerge>
              </filter>
              <clipPath id={`${uid}-torso`}>
                <path d="M42 318 C50 214 78 188 130 188 C182 188 210 214 218 318 Z" />
              </clipPath>
            </defs>

            <ellipse className="herizon-halo" cx="130" cy="118" rx="92" ry="92" fill="none" stroke="currentColor" strokeOpacity="0.18" strokeWidth="1.2" strokeDasharray="4 10" />
            <ellipse className="herizon-halo herizon-halo-inner" cx="130" cy="118" rx="74" ry="74" fill="none" stroke="var(--accent-hot)" strokeOpacity="0.16" strokeWidth="0.8" strokeDasharray="2 14" />

            <g className="herizon-torso">
              <path d="M42 318 C50 214 78 188 130 188 C182 188 210 214 218 318 Z" fill={`url(#${uid}-shell)`} />
              <g clipPath={`url(#${uid}-torso)`}>
                <path className="herizon-scanlines" d="M40 210 H220 M40 226 H220 M40 242 H220 M40 258 H220 M40 274 H220 M40 290 H220 M40 306 H220" stroke={`url(#${uid}-fade)`} strokeWidth="1.1" />
              </g>
              <path d="M42 318 C50 214 78 188 130 188 C182 188 210 214 218 318 Z" fill="none" stroke="currentColor" strokeOpacity="0.35" strokeWidth="1.4" />
              <path d="M78 214 C104 204 156 204 182 214" fill="none" stroke="var(--accent-hot)" strokeWidth="2" strokeLinecap="round" opacity="0.85" />
              <path d="M96 236 C114 248 146 248 164 236" fill="none" stroke="currentColor" strokeWidth="1.2" opacity="0.45" />
              <circle cx="130" cy="258" r={10 + speak * 4} fill={`url(#${uid}-core)`} filter={`url(#${uid}-glow)`} data-testid="bust-luminous-hint" />
              <circle cx="130" cy="258" r={18 + speak * 6} fill="none" stroke="currentColor" strokeOpacity={0.25 + speak * 0.4} />
            </g>

            <path d="M54 196 L84 176 L176 176 L206 196 L176 206 L84 206 Z" fill={`url(#${uid}-plate)`} stroke="currentColor" strokeOpacity="0.45" strokeWidth="1.2" />
            <path d="M88 182 H172" stroke="var(--accent-hot)" strokeWidth="1.1" opacity="0.55" />

            <g className="herizon-look">
              <path d="M78 54 C84 22 104 8 130 8 C156 8 176 22 182 54 L192 108 C192 146 166 168 130 168 C94 168 68 146 68 108 Z" fill={`url(#${uid}-shell)`} stroke="currentColor" strokeWidth="1.7" />
              <path d="M92 38 C104 28 156 28 168 38" fill="none" stroke="var(--accent-hot)" strokeWidth="1.2" opacity="0.45" />
              <path d="M70 98 C96 86 164 86 190 98" fill="none" stroke="currentColor" strokeWidth="6" strokeLinecap="round" opacity="0.55" />
              <circle cx="196" cy="86" r="7" fill="currentColor" filter={`url(#${uid}-glow)`} />
              <circle cx="196" cy="86" r="11" fill="none" stroke="var(--accent-hot)" strokeOpacity="0.5" />

              <path d="M86 78 C110 68 150 68 174 78 L178 108 C178 124 158 136 130 136 C102 136 82 124 82 108 Z" fill="#041016" stroke={`url(#${uid}-visor)`} strokeWidth="2.2" />
              <path className="herizon-scan" d="M90 96 H170" stroke="#e8fffb" strokeWidth="1.4" opacity={0.35 + listen * 0.4} />
              <g className="herizon-eyes" style={{ transform: `scaleY(${blink})`, transformOrigin: "130px 102px" }}>
                <ellipse cx={108 + speak} cy="102" rx="9" ry="7" fill="#e8fffb" opacity={eyeGlow} data-testid="herizon-eye-left" filter={`url(#${uid}-glow)`} />
                <ellipse cx={152 - speak} cy="102" rx="9" ry="7" fill="#e8fffb" opacity={eyeGlow} data-testid="herizon-eye-right" filter={`url(#${uid}-glow)`} />
                <circle cx={108 + speak} cy="102" r="2.2" fill="#062028" />
                <circle cx={152 - speak} cy="102" r="2.2" fill="#062028" />
              </g>
              <rect
                className="bust-mouth"
                x={130 - (mouthOpen ? 9 + speak * 5 : 6)}
                y={mouthOpen ? 142 : 148}
                width={mouthOpen ? 18 + speak * 10 : 12}
                height={visorOpen}
                rx={mouthOpen ? 4 : 1}
                fill="currentColor"
                opacity={mouthOpen ? 0.78 + speak * 0.22 : 0.55}
                data-testid="viseme-mouth"
                data-mouth={mouthOpen ? "open" : "closed"}
                filter={`url(#${uid}-glow)`}
              />
            </g>
          </svg>
        </div>
      )}
      {!compact && <p className="avatar-state-label" data-testid="presence-state-label">{label}</p>}
    </div>
  );
}
