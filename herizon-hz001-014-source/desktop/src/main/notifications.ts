export interface CompletionNotificationContext {
  enabled: boolean;
  supported: boolean;
  focused: boolean;
  elapsedMs: number;
  thresholdMs: number;
}

export function shouldNotifyCompletion(context: CompletionNotificationContext): boolean {
  return context.enabled && context.supported && !context.focused &&
    context.elapsedMs >= context.thresholdMs;
}
