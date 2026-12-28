import { ArrowUp, Square } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";
import { cn } from "@/lib/utils";

export function Composer({
  value,
  onChange,
  onSubmit,
  onStop,
  isProcessing,
  placeholder = "Describe what you want to accomplish…",
  leading,
  above,
  allowEmpty = false,
  autoFocus = false,
  className,
}: {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  onStop?: () => void;
  isProcessing?: boolean;
  placeholder?: string;
  leading?: ReactNode;
  /** Shown above the text box (e.g. the files about to be sent). */
  above?: ReactNode;
  /** Sendable without text (files are attached). */
  allowEmpty?: boolean;
  /** Put the cursor here when it appears (not on touch, where the keyboard would open). */
  autoFocus?: boolean;
  className?: string;
}) {
  const ready = Boolean(value.trim()) || allowEmpty;
  const ref = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
  }, [value]);

  useEffect(() => {
    if (!autoFocus || !window.matchMedia("(pointer: fine)").matches) return;
    // The page starts hidden while it settles in, and a hidden box takes no focus.
    const timer = setTimeout(() => ref.current?.focus({ preventScroll: true }), 80);
    return () => clearTimeout(timer);
  }, [autoFocus]);

  return (
    <div
      className={cn(
        "glass-elevated rounded-2xl p-2.5 transition focus-within:glow-ring",
        className,
      )}
    >
      {above}
      <textarea
        ref={ref}
        rows={1}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            if (!isProcessing && ready) onSubmit();
          }
        }}
        className="custom-scrollbar max-h-[120px] w-full resize-none bg-transparent px-2 py-1.5 text-sm text-foreground placeholder:text-muted-foreground focus:outline-none"
      />
      <div className="mt-1.5 flex items-center gap-2">
        {leading}
        <span className="ml-auto hidden text-[11px] text-muted-foreground sm:block">
          Enter to send · Shift+Enter for newline
        </span>
        {isProcessing && onStop ? (
          <button
            type="button"
            onClick={onStop}
            className="inline-flex size-8 items-center justify-center rounded-xl border border-border glass text-foreground transition hover:bg-surface-hover"
            aria-label="Stop generating"
          >
            <Square className="size-3.5" />
          </button>
        ) : (
          <button
            type="button"
            onClick={onSubmit}
            disabled={isProcessing || !ready}
            aria-label="Send"
            className="inline-flex size-8 items-center justify-center rounded-xl bg-gradient-brand text-primary-foreground transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <ArrowUp className="size-4" />
          </button>
        )}
      </div>
    </div>
  );
}
