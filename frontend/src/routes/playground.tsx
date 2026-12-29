import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import { Bot, MessageSquare, Plus, Settings2, Sparkles, X } from "lucide-react";
import { z } from "zod";
import { toast } from "@/lib/notify";
import { createSSEStream, parseEventData } from "@/api/sse";
import { Composer } from "@/components/chat/Composer";
import { MessageList, scrollToMessage } from "@/components/chat/MessageList";
import { PlaygroundHome } from "@/components/chat/PlaygroundHome";
import {
  explain,
  PendingAttachments,
  useAttachmentUpload,
  useInputSupport,
} from "@/components/chat/AttachmentChip";
import { ChatSessionSidebar } from "@/components/chat/ChatSessionSidebar";
import { AskCard, FileChoices, ReviewCard } from "@/components/playground/InputCards";
import { PlusMenu, TargetChip } from "@/components/playground/PlusMenu";
import { RunCard } from "@/components/playground/RunCard";
import { TargetPicker } from "@/components/playground/TargetPicker";
import { newMessageId, useWorkflowChat } from "@/components/playground/useWorkflowChat";
import { messageText } from "@/components/playground/workflowChat";
import { Switch } from "@/components/ui/switch";
import { useModelConfig } from "@/lib/models";
import { useAllowed } from "@/lib/policy";
import { cn } from "@/lib/utils";
import { useSessionStore } from "@/stores/sessions";
import type { ChatMessagePayload } from "@/api";
import type { Attachment, ChatTarget, Message, RuleOutcome } from "@/types";
import { ModelPicker } from "@/components/shared/ModelPicker";
import { ResizeHandle, useResizablePanel } from "@/components/shared/ResizeHandle";
import { usePageCrumbs } from "@/components/layout/pageCrumbs";

const SETTINGS_WIDTH = 288;

const searchSchema = z.object({
  session: z.string().optional(),
});

export const Route = createFileRoute("/playground")({
  validateSearch: searchSchema,
  head: () => ({
    meta: [
      { title: "Playground — Agentic AI Design Patterns" },
      {
        name: "description",
        content: "Chat with any model, or start building an agent or a workflow.",
      },
      { property: "og:title", content: "Playground — Agentic AI Design Patterns" },
      {
        property: "og:description",
        content: "Chat with any model, or start building an agent or a workflow.",
      },
    ],
  }),
  component: PlaygroundPage,
});

function PlaygroundPage() {
  const { session: sessionId } = Route.useSearch();
  const navigate = useNavigate({ from: Route.fullPath });

  const sessions = useSessionStore((s) => s.sessions);
  const createSession = useSessionStore((s) => s.createSession);
  const removeSession = useSessionStore((s) => s.removeSession);
  const appendMessage = useSessionStore((s) => s.appendMessage);
  const updateMessage = useSessionStore((s) => s.updateMessage);
  const patchSession = useSessionStore((s) => s.patchSession);

  const generalSessions = useMemo(
    () => sessions.filter((s) => s.type === "general").sort((a, b) => b.updatedAt - a.updatedAt),
    [sessions],
  );

  const activeSession = useMemo(
    () => generalSessions.find((s) => s.id === sessionId) ?? null,
    [generalSessions, sessionId],
  );
  usePageCrumbs([activeSession?.title]);

  const [input, setInput] = useState("");
  const {
    choices: modelChoices,
    allModels,
    chatDefaultModel,
    isLoaded: modelsLoaded,
  } = useModelConfig();
  const [model, setModel] = useState(chatDefaultModel);
  // Adopt the configured default once it arrives, unless the user already picked.
  const modelTouched = useRef(false);
  useEffect(() => {
    if (modelsLoaded && !modelTouched.current) setModel(chatDefaultModel);
  }, [modelsLoaded, chatDefaultModel]);
  const pickModel = (m: string) => {
    modelTouched.current = true;
    setModel(m);
  };
  const [temperature, setTemperature] = useState(0.7);
  const [topP, setTopP] = useState(1.0);
  const [safePrompt, setSafePrompt] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const settingsPanel = useResizablePanel({
    storageKey: "playground-settings",
    defaultWidth: SETTINGS_WIDTH,
    min: 260,
    max: 560,
    edge: "left",
  });
  const settingsWidth = settingsPanel.width ?? SETTINGS_WIDTH;
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const [isProcessing, setIsProcessing] = useState(false);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const uploadFiles = useAttachmentUpload({
    attachments,
    onAdd: (a) => setAttachments((list) => [...list, a]),
    setUploading,
  });

  /* ── Who the next message goes to ───────────────────────────────────── */
  const allowed = useAllowed();
  const [picking, setPicking] = useState<ChatTarget["kind"] | null>(null);
  // Chosen before the first message; it moves to the session with it.
  const [looseTarget, setLooseTarget] = useState<ChatTarget | null>(null);
  const target = activeSession ? (activeSession.target ?? null) : looseTarget;
  const agentTarget = target?.kind === "agent" ? target : null;
  const workflowChat = useWorkflowChat({ model });
  // What the model that answers takes, per kind of file.
  const support = useInputSupport(agentTarget ? { agentId: agentTarget.id } : { model }).data;

  const stopRef = useRef<(() => void) | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLDivElement>(null);

  // New text and controls stay in view at the bottom. A run is taller than the
  // window, so it is shown from its top: when it starts, and when it ends.
  const last = activeSession?.messages.at(-1);
  const lastRun = last?.card?.kind === "run" ? last.id : null;
  const scrollKey = [
    activeSession?.id,
    activeSession?.messages.length,
    last?.streaming,
    last?.card?.kind,
    last?.card?.kind === "run" ? [last.card.executionId, last.card.status].join() : "",
  ].join("|");
  useEffect(() => {
    // After the card has been drawn.
    const timer = setTimeout(() => {
      if (lastRun) scrollToMessage(lastRun);
      else bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
    }, 60);
    return () => clearTimeout(timer);
  }, [scrollKey, lastRun]);

  useEffect(() => () => stopRef.current?.(), []);

  const handleCreate = () => {
    const id = createSession("general");
    void navigate({ search: { session: id } });
  };

  const handleSelect = (id: string) => {
    void navigate({ search: { session: id } });
    setSessionsOpen(false);
  };

  const handleDelete = (id: string) => {
    removeSession(id);
    if (id === sessionId) {
      const next = generalSessions.find((s) => s.id !== id);
      void navigate({ search: { session: next?.id } });
    }
  };

  /** The session messages go into: the open one, or a new one. */
  const ensureSession = (): string => {
    if (sessionId && activeSession) return sessionId;
    const id = createSession("general");
    if (looseTarget) patchSession(id, { target: looseTarget });
    setLooseTarget(null);
    void navigate({ search: { session: id } });
    return id;
  };

  /** One message to the chat model, or to an agent. */
  const chat = (sid: string, text: string, files: Attachment[], agent: ChatTarget | null) => {
    // Read at the moment of sending: a workflow run may just have added its result.
    const session = useSessionStore.getState().sessions.find((s) => s.id === sid);
    const userMessage: Message = {
      id: newMessageId(),
      role: "user",
      content: text,
      timestamp: new Date().toISOString(),
      attachments: files.length ? files : undefined,
    };
    appendMessage(sid, userMessage);

    const assistantId = newMessageId();
    appendMessage(sid, {
      id: assistantId,
      role: "assistant",
      content: "",
      streaming: true,
      agentName: agent?.name,
    });
    setIsProcessing(true);

    let url = "/api/orchestrate/stream";
    let body: Record<string, unknown>;
    if (agent) {
      // An agent keeps its own conversation; it is not sent the rest of this chat.
      const conversationId = session?.agentConversations?.[agent.id];
      body = {
        query: text,
        agent_id: agent.id,
        ...(conversationId ? { conversation_id: conversationId } : {}),
        ...(files.length ? { attachments: files } : {}),
      };
    } else {
      // A reply that failed or was stopped before its first word has no text;
      // Mistral refuses an empty assistant message in the history, so it is
      // left out (sessions saved before this check included).
      const history = [...(session?.messages ?? []), userMessage].filter(
        (m) => m.role !== "assistant" || (messageText(m).trim() && !m.error),
      );
      // Attachments travel as references; the backend turns each into what the
      // model takes (image, audio, document — or its text when it cannot).
      const messages: ChatMessagePayload[] = history.map((m) => {
        const content = messageText(m);
        const parts: unknown[] = [];
        if (m.imageBase64 && m.imageMime) {
          // Sessions saved before attachments (an inline image).
          parts.push({
            type: "image_url",
            image_url: { url: `data:${m.imageMime};base64,${m.imageBase64}` },
          });
        }
        for (const a of m.attachments ?? []) parts.push({ type: "attachment", ...a });
        return {
          role: m.role,
          content: parts.length
            ? [...(content ? [{ type: "text", text: content }] : []), ...parts]
            : content,
        };
      });
      url = "/api/chat/stream";
      body = { model, messages, stream: true, safe_prompt: safePrompt, temperature, top_p: topP };
    }

    let accumulated = "";
    let thinking = "";
    const fail = (message: string) => {
      toast.error(message);
      updateMessage(sid, assistantId, { error: message, streaming: false });
      setIsProcessing(false);
    };
    stopRef.current = createSSEStream(url, {
      method: "POST",
      body,
      onEvent: (event) => {
        switch (event.type) {
          case "text_chunk":
            accumulated += String(parseEventData<string>(event));
            updateMessage(sid, assistantId, { content: accumulated });
            break;
          case "thinking_chunk":
            thinking += String(parseEventData<string>(event));
            updateMessage(sid, assistantId, { thinking });
            break;
          case "conversation_id":
            if (agent) {
              const held = useSessionStore.getState().sessions.find((s) => s.id === sid);
              patchSession(sid, {
                agentConversations: {
                  ...held?.agentConversations,
                  [agent.id]: String(parseEventData<string>(event)),
                },
              });
            }
            break;
          case "rule_outcomes": {
            const outcomes = parseEventData<RuleOutcome[]>(event);
            if (Array.isArray(outcomes))
              updateMessage(sid, assistantId, { ruleOutcomes: outcomes });
            break;
          }
          case "done":
            setIsProcessing(false);
            break;
          case "error":
            fail(String(parseEventData<string>(event)));
            break;
          default:
            break;
        }
      },
      onDone: () => {
        updateMessage(sid, assistantId, { streaming: false });
        setIsProcessing(false);
      },
      onError: (err) => fail(err instanceof Error ? err.message : "Stream failed"),
    });
  };

  const submit = () => {
    const text = input.trim();
    if ((!text && !attachments.length) || isProcessing) return;
    const sid = ensureSession();
    const files = attachments;
    setInput("");
    setAttachments([]);
    if (target?.kind === "workflow") {
      setIsProcessing(true);
      stopRef.current = workflowChat.send(sid, text, files, () => setIsProcessing(false));
    } else chat(sid, text, files, target);
  };

  const pickTarget = (next: ChatTarget) => {
    if (next.kind === "workflow") {
      const sid = ensureSession();
      setLooseTarget(null);
      void workflowChat.start(sid, next.id);
    } else if (activeSession) patchSession(activeSession.id, { target: next, draft: null });
    else setLooseTarget(next);
  };

  const clearTarget = () => {
    if (activeSession && target?.kind === "workflow") workflowChat.leave(activeSession.id);
    else if (activeSession) patchSession(activeSession.id, { target: null });
    setLooseTarget(null);
  };

  const pickFiles = async (files: File[]) => {
    // A workflow's document inputs take the files they fit; the rest go with the message.
    const rest =
      activeSession?.draft && target?.kind === "workflow"
        ? await workflowChat.attach(activeSession.id, files)
        : files;
    if (rest.length) await uploadFiles(rest);
  };

  // The controls of a workflow being filled in belong to its latest question only.
  const draft = activeSession?.draft ?? null;
  const openCardId = draft
    ? activeSession?.messages
        .filter((m) => m.card?.kind === "ask" || m.card?.kind === "review")
        .at(-1)?.id
    : undefined;
  const renderCard = (m: Message) => {
    if (!m.card || !activeSession) return null;
    if (m.card.kind === "run")
      return (
        <RunCard
          key={m.card.executionId}
          sid={activeSession.id}
          message={m}
          card={m.card}
          chat={workflowChat}
          onAskModel={
            isProcessing || draft ? undefined : (text) => chat(activeSession.id, text, [], null)
          }
        />
      );
    if (m.id !== openCardId || !draft || draft.workflow !== m.card.workflow || isProcessing)
      return null;
    return m.card.kind === "ask" ? (
      <AskCard sid={activeSession.id} draft={draft} field={m.card.field} chat={workflowChat} />
    ) : (
      <ReviewCard sid={activeSession.id} draft={draft} chat={workflowChat} />
    );
  };

  const hasMessages = activeSession && activeSession.messages.length > 0;
  const activeModel = modelChoices.find((m) => m.value === model);

  // In the middle of the landing view until the first message, then docked.
  const composer = (
    <div ref={composerRef}>
      <Composer
        autoFocus
        value={input}
        onChange={setInput}
        onSubmit={submit}
        onStop={() => {
          stopRef.current?.();
          setIsProcessing(false);
        }}
        isProcessing={isProcessing}
        placeholder={
          target?.kind === "workflow"
            ? "Answer in your own words…"
            : agentTarget
              ? `Message ${agentTarget.name}…`
              : "Send a message…"
        }
        allowEmpty={attachments.length > 0}
        above={
          <>
            <FileChoices
              choices={workflowChat.choices.filter((c) => c.sid === activeSession?.id)}
              onChoose={workflowChat.choose}
            />
            <PendingAttachments
              attachments={attachments}
              support={support}
              onRemove={(id) => setAttachments((a) => a.filter((x) => x.upload_id !== id))}
            />
          </>
        }
        leading={
          <>
            <PlusMenu
              onFiles={(files) => void pickFiles(files)}
              filesHint={
                target?.kind === "workflow"
                  ? "Each goes to the workflow input it fits."
                  : "Images, audio, PDF, Office and text files."
              }
              filesTitle={explain(support)}
              onPickAgent={
                allowed("GET", "/api/agents") && allowed("POST", "/api/orchestrate/stream")
                  ? () => setPicking("agent")
                  : undefined
              }
              onPickWorkflow={
                allowed("POST", "/api/workflows/x/execute")
                  ? () => setPicking("workflow")
                  : undefined
              }
              uploading={uploading}
              disabled={isProcessing}
            />
            {target ? <TargetChip target={target} onClear={clearTarget} /> : null}
          </>
        }
      />
    </div>
  );

  return (
    <div className="flex h-[calc(100dvh-3.5rem)] min-h-0 flex-col">
      {/* ── Top Bar ── */}
      <header className="relative z-30 flex items-center gap-3 border-b border-border px-5 py-3">
        {/* Left: Sessions dropdown trigger */}
        <div className="relative">
          <button
            type="button"
            onClick={() => setSessionsOpen((o) => !o)}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition",
              sessionsOpen
                ? "border-primary/30 bg-primary/10 text-primary"
                : "border-border/60 text-muted-foreground hover:border-border hover:bg-surface-hover hover:text-foreground",
            )}
          >
            <MessageSquare className="size-3.5" />
            Sessions
            {generalSessions.length > 0 && (
              <span className="rounded bg-surface-elevated px-1 py-0.5 text-[10px] tabular-nums leading-none">
                {generalSessions.length}
              </span>
            )}
          </button>

          {/* Sessions dropdown */}
          <ChatSessionSidebar
            sessions={generalSessions}
            activeId={sessionId ?? null}
            onSelect={handleSelect}
            onCreate={handleCreate}
            onDelete={handleDelete}
            open={sessionsOpen}
            onClose={() => setSessionsOpen(false)}
          />
        </div>

        {hasMessages ? <div className="h-5 w-px bg-border/60" /> : null}

        {/* Title: the landing view has its own heading */}
        <div className="flex min-w-0 flex-1 items-center gap-2">
          {hasMessages ? (
            <>
              <h1 className="truncate text-sm font-semibold tracking-tight text-foreground">
                {activeSession.title}
              </h1>
              <button
                type="button"
                onClick={() => void navigate({ search: {} })}
                className="inline-flex shrink-0 items-center gap-1 rounded-lg px-2 py-1.5 text-xs font-medium text-muted-foreground transition hover:bg-surface-hover hover:text-foreground"
              >
                <Plus className="size-3.5" /> New chat
              </button>
            </>
          ) : null}
        </div>

        {/* Right: Model badge + Settings */}
        <div className="flex items-center gap-2">
          <span
            title={
              agentTarget
                ? "The agent that answers, with its own model."
                : "The model that answers. Change it in Settings."
            }
            className="hidden items-center gap-1.5 rounded-lg border border-blue/20 bg-blue/8 px-2.5 py-1.5 text-xs font-medium text-blue sm:inline-flex"
          >
            {agentTarget ? <Bot className="size-3" /> : <Sparkles className="size-3" />}
            {agentTarget?.name ?? activeModel?.label ?? model}
          </span>
          <button
            type="button"
            onClick={() => setSettingsOpen((o) => !o)}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition",
              settingsOpen
                ? "border-primary/30 bg-primary/10 text-primary"
                : "border-border/60 text-muted-foreground hover:border-border hover:bg-surface-hover hover:text-foreground",
            )}
          >
            <Settings2 className="size-3.5" />
            <span className="hidden sm:inline">Settings</span>
          </button>
        </div>
      </header>

      {/* ── Content Row ── */}
      <div className="flex min-h-0 flex-1">
        {/* ── Chat Area ── */}
        <div className="flex min-w-0 flex-1 flex-col">
          {/* Messages */}
          <div className="custom-scrollbar flex-1 overflow-y-auto">
            {!hasMessages ? (
              <PlaygroundHome
                composer={composer}
                sessions={generalSessions}
                onPrompt={(text) => {
                  setInput(text);
                  composerRef.current?.querySelector("textarea")?.focus();
                }}
                onOpenSession={handleSelect}
              />
            ) : (
              <div className="mx-auto w-full max-w-4xl px-4 py-6 sm:px-6">
                <MessageList messages={activeSession!.messages} renderCard={renderCard} />
                <div ref={bottomRef} />
              </div>
            )}
          </div>

          {/* Composer, docked under the conversation */}
          {hasMessages ? (
            <div className="border-t border-border bg-background/80 px-4 py-3 backdrop-blur-md sm:px-6">
              <div className="mx-auto max-w-4xl">{composer}</div>
            </div>
          ) : null}
        </div>

        {/* ── Settings Panel ── */}
        <aside
          className={cn(
            "relative hidden shrink-0 border-l border-border lg:block",
            !settingsPanel.dragging && "transition-all duration-300 ease-out",
            settingsOpen ? "opacity-100" : "overflow-hidden opacity-0",
          )}
          style={{ width: settingsOpen ? settingsWidth : 0 }}
        >
          {settingsOpen ? <ResizeHandle panel={settingsPanel} label="Resize settings" /> : null}
          <div className="flex h-full flex-col p-4" style={{ width: settingsWidth }}>
            <div className="glass-elevated flex-1 rounded-2xl p-4">
              {/* Header */}
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <div className="grid size-6 place-items-center rounded-md bg-primary/10 text-primary">
                    <Settings2 className="size-3" />
                  </div>
                  <h2 className="text-sm font-semibold text-foreground">Settings</h2>
                </div>
                <button
                  type="button"
                  onClick={() => setSettingsOpen(false)}
                  aria-label="Close settings"
                  className="rounded-md p-1 text-muted-foreground transition hover:bg-surface-hover hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              </div>

              <div className="mt-5 space-y-5">
                {/* Model */}
                <div>
                  <label className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                    Model
                  </label>
                  <ModelPicker
                    value={model}
                    onChange={pickModel}
                    models={allModels}
                    pinned={modelChoices}
                    capability="chat"
                    className="mt-1.5 bg-background-elevated"
                  />
                </div>

                <div className="h-px bg-border/60" />

                {/* Temperature */}
                <div>
                  <div className="flex items-center justify-between">
                    <label className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                      Temperature
                    </label>
                    <span className="rounded-md bg-surface-elevated px-1.5 py-0.5 font-mono text-[10px] text-foreground">
                      {temperature}
                    </span>
                  </div>
                  <input
                    type="range"
                    min="0"
                    max="1"
                    step="0.05"
                    value={temperature}
                    onChange={(e) => setTemperature(parseFloat(e.target.value))}
                    className="mt-2 w-full accent-primary"
                  />
                  <div className="mt-1 flex justify-between text-[9px] text-muted-foreground/50">
                    <span>Precise</span>
                    <span>Creative</span>
                  </div>
                </div>

                {/* Top P */}
                <div>
                  <div className="flex items-center justify-between">
                    <label className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                      Top P
                    </label>
                    <span className="rounded-md bg-surface-elevated px-1.5 py-0.5 font-mono text-[10px] text-foreground">
                      {topP}
                    </span>
                  </div>
                  <input
                    type="range"
                    min="0"
                    max="1"
                    step="0.05"
                    value={topP}
                    onChange={(e) => setTopP(parseFloat(e.target.value))}
                    className="mt-2 w-full accent-primary"
                  />
                  <div className="mt-1 flex justify-between text-[9px] text-muted-foreground/50">
                    <span>Focused</span>
                    <span>Diverse</span>
                  </div>
                </div>

                <div className="h-px bg-border/60" />

                {/* Safe Prompt */}
                <div className="flex items-center justify-between rounded-xl border border-border bg-background-elevated px-3 py-2.5">
                  <div>
                    <p className="text-xs font-medium text-foreground">Safe Prompt</p>
                    <p className="mt-0.5 text-[10px] text-muted-foreground/60">
                      Prepend safety instructions
                    </p>
                  </div>
                  <Switch checked={safePrompt} onCheckedChange={setSafePrompt} />
                </div>
              </div>
            </div>
          </div>
        </aside>
      </div>
      <TargetPicker kind={picking} onClose={() => setPicking(null)} onPick={pickTarget} />
    </div>
  );
}
