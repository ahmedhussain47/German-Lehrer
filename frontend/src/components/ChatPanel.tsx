import { motion } from "motion/react";
import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { ChatMessage } from "../types";

interface ChatPanelProps {
  messages: ChatMessage[];
  busy: boolean;
  onSend: (message: string) => Promise<void>;
}

export function ChatPanel({ messages, busy, onSend }: ChatPanelProps) {
  const [draft, setDraft] = useState("");
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, busy]);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const message = draft.trim();
    if (!message || busy) return;
    setDraft("");
    await onSend(message);
  };

  return (
    <section className="chat-shell">
      <div className="chat-intro">
        <motion.div
          className="tutor-avatar"
          animate={{ rotate: [0, -4, 4, 0] }}
          transition={{ duration: 5, repeat: Infinity, ease: "easeInOut" }}
          aria-hidden="true"
        >
          <span>Ü</span>
        </motion.div>
        <div>
          <span className="eyebrow">YOUR PERSONAL TUTOR</span>
          <h2>Frag einfach.</h2>
          <p>Grammar, nuance, exam prep—or just keep the conversation going.</p>
        </div>
      </div>
      <div className="chat-messages" aria-live="polite">
        {messages.length === 0 && (
          <div className="chat-empty">
            <span aria-hidden="true">✳</span>
            <p>Your conversation history will appear here.</p>
          </div>
        )}
        {messages.map((message, index) => (
          <motion.div
            className={`chat-bubble ${message.role === "user" ? "chat-user" : "chat-assistant"}`}
            key={`${message.role}-${index}`}
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
          >
            {message.content}
          </motion.div>
        ))}
        {busy && (
          <div className="chat-typing" role="status">
            <span />
            <span />
            <span />
            <small>Tutor is thinking</small>
          </div>
        )}
        <div ref={endRef} />
      </div>
      <form className="chat-composer" onSubmit={submit}>
        <textarea
          aria-label="Message your tutor"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="Ask your tutor anything…"
          rows={1}
          disabled={busy}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }
          }}
        />
        <button className="send-button" type="submit" disabled={!draft.trim() || busy}>
          <span className="sr-only">Send message</span>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 12 20 4l-5 16-3-7-8-1Z" />
            <path d="m12 13 8-9" />
          </svg>
        </button>
      </form>
      <p className="privacy-note">Your tutor conversation is saved to your private learning memory.</p>
    </section>
  );
}
