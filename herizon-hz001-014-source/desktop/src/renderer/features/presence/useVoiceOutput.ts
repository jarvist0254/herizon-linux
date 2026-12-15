import { useCallback, useEffect, useState } from "react";
import type { SpeakRole } from "../../../shared/teamSpeech";

export function useVoiceOutput(): {
  voiceOn: boolean;
  speaking: boolean;
  speakRole: SpeakRole;
  setVoiceOn(enabled: boolean): void;
  stopTalking(): void;
} {
  const [voiceOn, setVoiceOnState] = useState(true);
  const [speaking, setSpeaking] = useState(false);
  const [speakRole, setSpeakRole] = useState<SpeakRole>("solo");

  useEffect(() => {
    let active = true;
    void window.localIntelligence?.voice?.output?.().then((result) => {
      if (active && typeof result?.enabled === "boolean") {
        setVoiceOnState((prev) => (prev !== result.enabled ? result.enabled : prev));
      }
    }).catch(() => undefined);
    const offOutput = window.localIntelligence?.voice?.onOutput?.((payload) => {
      if (active && typeof payload?.enabled === "boolean") {
        setVoiceOnState((prev) => (prev !== payload.enabled ? payload.enabled : prev));
      }
    });
    const offSpeaking = window.localIntelligence?.voice?.onSpeaking?.((payload) => {
      if (active) setSpeaking(Boolean(payload?.active));
    });
    const offUtterance = window.localIntelligence?.voice?.onUtterance?.((payload) => {
      if (!active) return;
      const role = payload?.role;
      if (role === "lead" || role === "review" || role === "scout" || role === "ops" || role === "finance" || role === "comms" || role === "specialist" || role === "solo") setSpeakRole(role);
    });
    return () => {
      active = false;
      offOutput?.();
      offSpeaking?.();
      offUtterance?.();
    };
  }, []);

  const setVoiceOn = useCallback((enabled: boolean) => {
    setVoiceOnState(enabled);
    if (window.localIntelligence?.voice?.setOutput) {
      void window.localIntelligence.voice.setOutput(enabled);
      if (!enabled) void window.localIntelligence.voice.stop?.();
      return;
    }
  }, []);

  const stopTalking = useCallback(() => {
    setSpeaking(false);
    void window.localIntelligence?.voice?.stop?.();
  }, []);

  return { voiceOn, speaking, speakRole, setVoiceOn, stopTalking };
}
