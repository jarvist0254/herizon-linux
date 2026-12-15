import { isValidElement, memo, useState, type ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import type { CatalogEntry, MessageAlternative, MessageRecord } from "../../../shared/contracts";
import "./transcript.css";
import { modelLabel } from "./modelLabel";

export type TranscriptState = "ready" | "loading" | "model-loading" | "error" | "generation-error" | "partial" | "cancelling" | "cancelled" |
  "disconnected" | "connecting" | "waiting" | "reasoning" | "reviewing" | "retrieving" | "generating" | "finalizing";

interface TranscriptProps {
  messages: MessageRecord[];
  state: TranscriptState;
  onEditResend?(message: MessageRecord): void;
  onRegenerate?(message: MessageRecord): void;
  onReconnect?(): void;
  renderKeys?: Record<number, string>;
  catalog?: CatalogEntry[];
}

function textContent(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) return textContent(node.props.children);
  return "";
}

function CopyButton({ text, ariaLabel = "Copy", label = "Copy", className = "" }: {
  text: string;
  ariaLabel?: string;
  label?: string;
  className?: string;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    void window.localIntelligence.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => {
      setCopied(false);
    }, 2000);
  };

  return (
    <button
      type="button"
      className={`${className}${copied ? " copied" : ""}`.trim()}
      aria-label={copied ? `${ariaLabel} (copied)` : ariaLabel}
      onClick={handleCopy}
    >
      {copied ? "Copied!" : label}
    </button>
  );
}

function CodeBlock({ children }: { children?: ReactNode }) {
  const source = textContent(children).replace(/\n$/, "");
  return (
    <div className="code-frame">
      <div className="code-toolbar"><span>Code</span>
        <CopyButton text={source} ariaLabel="Copy code" />
      </div>
      <pre>{children}</pre>
    </div>
  );
}

function speakerClass(label: string): "lead" | "review" | "scout" | "ops" | "finance" | "comms" | "specialist" | null {
  if (/review/i.test(label)) return "review";
  if (/alpha|research|scout/i.test(label)) return "scout";
  if (/beta|\bops\b/i.test(label)) return "ops";
  if (/finance/i.test(label)) return "finance";
  if (/gamma|comms/i.test(label)) return "comms";
  if (/specialist/i.test(label)) return "specialist";
  if (/manager|lead/i.test(label)) return "lead";
  return null;
}

function withSpeakerLabels(children: ReactNode): ReactNode {
  const list = Array.isArray(children) ? children : [children];
  const first = list[0];
  if (typeof first !== "string") return children;
  const match = first.match(/^(Herizon (?:Manager|Lead|Alpha Review|Beta Review|Gamma Review|Alpha|Beta|Gamma|Reviewer|Scout|Research|Ops|Finance|Comms|Specialist):)(\s*)([\s\S]*)/i);
  if (!match?.[1]) return children;
  const role = speakerClass(match[1]);
  if (!role) return children;
  return [
    <span key="speaker" className={`speaker-label speaker-${role}`} data-testid={`speaker-${role}`}>{match[1]}</span>,
    `${match[2] ?? ""}${match[3] ?? ""}`,
    ...list.slice(1)
  ];
}

const markdownComponents: Components = {
  p: ({ children }) => <p>{withSpeakerLabels(children)}</p>,
  li: ({ children }) => <li>{withSpeakerLabels(children)}</li>,
  pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
  a: ({ href, children }) => {
    if (!href || !/^https:\/\//i.test(href)) {
      return <code className="inert-link" title="Local or relative reference">{children}</code>;
    }
    const label = textContent(children) || "external source";
    return <button type="button" className="safe-link" aria-label={`Open ${label}`}
      onClick={() => void window.localIntelligence.openExternal(href)}>{children}</button>;
  }
};

const MarkdownMessage = memo(function MarkdownMessage({ content }: { content: string }) {
  return <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={markdownComponents}>{content}</ReactMarkdown>;
});

function selectedMessage(message: MessageRecord, selection: string | undefined): MessageRecord {
  if (!selection || selection === "original") return message;
  const alternative = message.alternatives?.find((item) => item.id === selection);
  return alternative ? { ...message, content: alternative.content, model: alternative.model } : message;
}

const STATE_LABELS: Record<TranscriptState, string> = {
  ready: "", loading: "Loading conversation", "model-loading": "Loading model", error: "Conversation unavailable", "generation-error": "Generation failed",
  partial: "Partial response", disconnected: "Response disconnected", cancelling: "Stopping", cancelled: "Generation cancelled", connecting: "Connecting",
  waiting: "Waiting for model", reasoning: "Reasoning before answer", reviewing: "Reviewing draft", retrieving: "Retrieving local context",
  generating: "Generating", finalizing: "Finalizing"
};

export default function Transcript({ messages, state, onEditResend, onRegenerate, onReconnect, renderKeys = {}, catalog = [] }: TranscriptProps) {
  const [alternatives, setAlternatives] = useState<Record<number, string>>({});

  if (state !== "ready" && messages.length === 0) {
    return <div className={`transcript-state state-${state}`} role={state === "error" ? "alert" : "status"}>{STATE_LABELS[state]}</div>;
  }
  if (messages.length === 0) return <div className="transcript-state">No messages yet.</div>;

  return (
    <section className="transcript" aria-label="Conversation transcript">
      {messages.map((original) => {
        const message = selectedMessage(original, alternatives[original.id]);
        const messageState = message.role === "assistant" ?
          (original.status ?? (original === messages.at(-1) ? state : "complete")) : "complete";
        return (
          <article className={`message message-${message.role}`} key={renderKeys[message.id] ?? message.id} aria-label={message.role === "user" ? "Your message" : "Assistant response"}>
            {message.role === "assistant" && <header className="message-header">
              <strong>{modelLabel(message.model, catalog)}</strong>
              {original.alternatives && original.alternatives.length > 0 && (
                <label className="alternative-picker"><span className="sr-only">Answer alternative</span>
                  <select aria-label="Answer alternative" value={alternatives[original.id] ?? "original"}
                    onChange={(event) => setAlternatives((current) => ({ ...current, [original.id]: event.target.value }))}>
                    <option value="original">Original answer</option>
                    {original.alternatives.map((alternative: MessageAlternative) => <option key={alternative.id} value={alternative.id}>{alternative.model ?? "Alternative"}</option>)}
                  </select>
                </label>
              )}
            </header>}
            <div className="message-body">
              {message.role === "assistant" ? (
                <MarkdownMessage content={message.content} />
              ) : <p>{message.content}</p>}
            </div>
            {original.sources && original.sources.length > 0 && (
              <div className="source-strip" aria-label="Sources">
                {original.sources.map((source, index) => source.url ? (
                  <button type="button" key={`${source.label}-${index}`} onClick={() => void window.localIntelligence.openExternal(source.url!)}>{source.label}</button>
                ) : <span key={`${source.label}-${index}`} title="Local source; path is not opened automatically">{source.label}</span>)}
              </div>
            )}
            {messageState !== "complete" && messageState !== "ready" && <div className={`message-state message-state-${messageState}`}>{STATE_LABELS[messageState as TranscriptState] || "Response error"}
              {["partial", "disconnected"].includes(messageState) && onReconnect && <button type="button" onClick={onReconnect}>Reconnect response</button>}
            </div>}
            <footer className="message-actions">
              <CopyButton text={message.content} ariaLabel="Copy message" />
              {message.role === "user" && onEditResend && <button type="button" onClick={() => onEditResend(original)}>Edit and resend</button>}
              {message.role === "assistant" && onRegenerate && <button type="button" onClick={() => onRegenerate(original)}>Regenerate</button>}
            </footer>
          </article>
        );
      })}
      {state !== "ready" && messages.at(-1)?.role !== "assistant" && <div className={`transcript-tail state-${state}`} role="status">{STATE_LABELS[state]}
        {["partial", "disconnected"].includes(state) && onReconnect && <button type="button" onClick={onReconnect}>Reconnect response</button>}
      </div>}
    </section>
  );
}
