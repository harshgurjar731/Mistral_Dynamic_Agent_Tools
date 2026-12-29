/** The "+" in the playground's message box: attach files, or choose who the message goes to. */
import { Bot, GitBranch, Loader2, Paperclip, Plus, X, type LucideIcon } from "lucide-react";
import { useRef } from "react";
import { ACCEPT } from "@/components/chat/AttachmentChip";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import type { ChatTarget } from "@/types";

function Item({
  icon: Icon,
  tone,
  title,
  text,
  onSelect,
  hover,
}: {
  icon: LucideIcon;
  tone: string;
  title: string;
  text: string;
  onSelect: () => void;
  hover?: string | undefined;
}) {
  return (
    <DropdownMenuItem
      onSelect={onSelect}
      title={hover}
      className="cursor-pointer items-start gap-3 rounded-lg px-2.5 py-2"
    >
      <span className={cn("grid size-8 shrink-0 place-items-center rounded-lg border", tone)}>
        <Icon className="size-4" />
      </span>
      <span className="min-w-0">
        <span className="block text-sm font-medium text-foreground">{title}</span>
        <span className="mt-0.5 block text-xs leading-snug text-muted-foreground">{text}</span>
      </span>
    </DropdownMenuItem>
  );
}

export function PlusMenu({
  onFiles,
  filesHint,
  filesTitle,
  accept = ACCEPT,
  onPickAgent,
  onPickWorkflow,
  uploading,
  disabled,
}: {
  onFiles: (files: File[]) => void;
  filesHint: string;
  /** How each kind of file reaches the model, on hover. */
  filesTitle?: string;
  accept?: string;
  /** Left out when the role may not do it. */
  onPickAgent?: (() => void) | undefined;
  onPickWorkflow?: (() => void) | undefined;
  uploading: boolean;
  disabled?: boolean;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  return (
    <>
      <input
        ref={fileRef}
        type="file"
        multiple
        accept={accept}
        className="hidden"
        aria-label="Files to attach"
        onChange={(e) => {
          const files = Array.from(e.target.files ?? []);
          if (files.length) onFiles(files);
          e.target.value = "";
        }}
      />
      <DropdownMenu>
        <DropdownMenuTrigger
          disabled={Boolean(disabled) || uploading}
          aria-label="Add files, an agent or a workflow"
          title="Add files, an agent or a workflow"
          className="inline-flex size-8 shrink-0 items-center justify-center rounded-xl border border-border glass text-muted-foreground transition hover:bg-surface-hover hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50 data-[state=open]:border-primary/40 data-[state=open]:bg-primary/10 data-[state=open]:text-primary"
        >
          {uploading ? <Loader2 className="size-3.5 animate-spin" /> : <Plus className="size-4" />}
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" side="top" sideOffset={8} className="w-80 p-1.5">
          <Item
            icon={Paperclip}
            tone="border-blue/25 bg-blue/10 text-blue"
            title="Attach files"
            text={filesHint}
            hover={filesTitle}
            onSelect={() => fileRef.current?.click()}
          />
          {onPickAgent || onPickWorkflow ? <DropdownMenuSeparator /> : null}
          {onPickAgent ? (
            <Item
              icon={Bot}
              tone="border-purple/30 bg-purple/12 text-purple"
              title="Chat with an agent"
              text="Your messages go to the agent you choose."
              onSelect={onPickAgent}
            />
          ) : null}
          {onPickWorkflow ? (
            <Item
              icon={GitBranch}
              tone="border-cyan/30 bg-cyan/12 text-cyan"
              title="Run a workflow"
              text="Give its inputs in chat and follow the run here."
              onSelect={onPickWorkflow}
            />
          ) : null}
        </DropdownMenuContent>
      </DropdownMenu>
    </>
  );
}

/** Who the next message goes to, with a way back to the chat model. */
export function TargetChip({ target, onClear }: { target: ChatTarget; onClear: () => void }) {
  const agent = target.kind === "agent";
  const Icon = agent ? Bot : GitBranch;
  return (
    <span
      className={cn(
        "inline-flex h-8 min-w-0 items-center gap-1.5 rounded-xl border pr-1 pl-2.5 text-xs font-medium",
        agent ? "border-purple/30 bg-purple/12 text-purple" : "border-cyan/30 bg-cyan/12 text-cyan",
      )}
    >
      <Icon className="size-3.5 shrink-0" />
      <span className="max-w-[14rem] truncate" title={target.name}>
        {target.name}
      </span>
      <button
        type="button"
        onClick={onClear}
        aria-label={agent ? `Stop chatting with ${target.name}` : `Leave ${target.name}`}
        title={agent ? "Back to the chat model" : "Leave this workflow without running it"}
        className="grid size-6 place-items-center rounded-lg transition hover:bg-foreground/10"
      >
        <X className="size-3.5" />
      </button>
    </span>
  );
}
