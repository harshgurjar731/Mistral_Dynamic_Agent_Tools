/**
 * Running a workflow from the playground chat.
 *
 * Choosing a workflow opens a draft in the session. Each message goes to the
 * chat model, which reads the inputs out of it (POST …/inputs/read); choices,
 * dates and files can also be given with the control under the question. When
 * nothing is missing the values are shown for a last look, and the run starts
 * only from the Run button or a message that asks for it.
 *
 * Everything reads the store at the moment it runs: uploads and model answers
 * arrive in any order.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { errorMessage, QK, workflowsApi } from "@/api";
import {
  emptyDocuments,
  humanise,
  isDocumentValue,
  isEmpty,
  maxFiles,
  maxSizeMb,
  rememberRunInput,
  resolveFields,
  valuesFromPayload,
  type DocumentValue,
  type FieldValue,
  type ResolvedField,
} from "@/components/workflows/runForm/fieldModel";
import { isFailedStatus, buildLiveRun, summariseError } from "@/components/workflows/live/runModel";
import { asText, resolveResult } from "@/components/workflows/result/resultModel";
import { formatDuration } from "@/lib/status";
import { useExecutionWatch } from "@/stores/executionWatch";
import { useSessionStore } from "@/stores/sessions";
import type {
  Attachment,
  ChatSession,
  ExecutionDetail,
  Message,
  WorkflowCard,
  WorkflowDefinition,
} from "@/types";
import {
  captured,
  inputsFor,
  introduction,
  messageText,
  nextField,
  payloadOf,
  plain,
  problemWith,
  question,
  startValues,
  valueLine,
  withExamples,
} from "./workflowChat";

export const newMessageId = () =>
  `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

const HISTORY_TURNS = 8;
const TURN_CHARS = 2_000;
const RESULT_CHARS = 8_000;
const ERROR_CHARS = 4_000;

const store = () => useSessionStore.getState();
const sessionOf = (sid: string): ChatSession | undefined =>
  store().sessions.find((s) => s.id === sid);

/** A file that fits several inputs, waiting for the person to say which. */
export interface FileChoice {
  id: string;
  sid: string;
  file: File;
  options: { name: string; label: string }[];
}

// An upload the page was reloaded during never lands; it must not block the run.
let healed = false;
function dropLostUploads() {
  if (healed) return;
  healed = true;
  for (const s of store().sessions) {
    if (!s.draft) continue;
    store().updateDraft(s.id, (d) => ({
      ...d,
      values: Object.fromEntries(
        Object.entries(d.values).map(([k, v]) => [
          k,
          isDocumentValue(v) && v.pending ? { ...v, pending: 0 } : v,
        ]),
      ),
    }));
  }
}

export function useWorkflowChat({ model }: { model: string }) {
  const qc = useQueryClient();
  const modelRef = useRef(model);
  modelRef.current = model;
  const [choices, setChoices] = useState<FileChoice[]>([]);
  const [starting, setStarting] = useState(false);
  const startingRef = useRef(false);
  useEffect(dropLostUploads, []);

  const actions = useMemo(() => {
    const load = async (name: string, staleTime = 60_000) => {
      const def = await qc.fetchQuery({
        queryKey: QK.workflow(name),
        queryFn: () => workflowsApi.get(name),
        staleTime,
      });
      return { def, fields: resolveFields(def) };
    };

    /** Write an assistant message, into `into` when a reply is already waiting there. */
    const say = (sid: string, content: string, card?: WorkflowCard, into?: string | null) => {
      if (into) store().updateMessage(sid, into, { content, card, streaming: false });
      else store().appendMessage(sid, { id: newMessageId(), role: "assistant", content, card });
    };
    const said = (sid: string, content: string, attachments?: Attachment[]) =>
      store().appendMessage(sid, {
        id: newMessageId(),
        role: "user",
        content,
        timestamp: new Date().toISOString(),
        attachments: attachments?.length ? attachments : undefined,
      });

    /** Ask for the next missing input, or show everything for a last look. */
    const goOn = (
      sid: string,
      def: WorkflowDefinition,
      fields: ResolvedField[],
      lead = "",
      into?: string | null,
    ) => {
      const draft = sessionOf(sid)?.draft;
      if (!draft || draft.workflow !== def.name) return;
      const next = nextField(fields, draft.values);
      store().updateDraft(sid, (d) => ({ ...d, asked: next?.name ?? null }));
      const parts = lead ? [lead] : [];
      if (next) parts.push(question(next));
      else if (fields.length)
        parts.push(
          "I have everything I need. Check the values below, then press **Run workflow** or type “run”.",
        );
      say(
        sid,
        parts.join("\n\n"),
        next
          ? { kind: "ask", workflow: def.name, field: next.name }
          : { kind: "review", workflow: def.name },
        into,
      );
    };

    const start = async (sid: string, name: string) => {
      const label = humanise(name);
      if (!sessionOf(sid)?.messages.length) store().renameSession(sid, `Run ${label}`);
      store().patchSession(sid, {
        target: { kind: "workflow", id: name, name: label },
        draft: null,
      });
      const into = newMessageId();
      store().appendMessage(sid, { id: into, role: "assistant", content: "", streaming: true });
      try {
        const { def, fields } = await load(name, 0);
        if (sessionOf(sid)?.target?.id !== name) {
          say(sid, "Stopped. Nothing was run.", undefined, into);
          return;
        }
        store().patchSession(sid, {
          draft: { workflow: name, values: startValues(fields), asked: null },
        });
        goOn(sid, def, fields, introduction(def, fields), into);
      } catch (e) {
        store().patchSession(sid, { target: null, draft: null });
        store().updateMessage(sid, into, {
          streaming: false,
          error: `${label} could not be opened: ${errorMessage(e)}`,
        });
      }
    };

    const leave = (sid: string) => {
      const had = sessionOf(sid)?.draft;
      store().patchSession(sid, { target: null, draft: null });
      setChoices((c) => c.filter((x) => x.sid !== sid));
      if (had) say(sid, "Stopped. Nothing was run.");
    };

    const run = async (sid: string, into?: string | null) => {
      const draft = sessionOf(sid)?.draft;
      if (!draft || startingRef.current) return;
      const name = draft.workflow;
      startingRef.current = true;
      setStarting(true);
      try {
        const { def, fields } = await load(name);
        if (Object.values(draft.values).some((v) => isDocumentValue(v) && v.pending > 0)) {
          say(
            sid,
            "A file is still uploading. Run it again when the upload has finished.",
            { kind: "review", workflow: name },
            into,
          );
          return;
        }
        if (nextField(fields, draft.values)) {
          goOn(sid, def, fields, "It cannot run yet.", into);
          return;
        }
        const input = payloadOf(fields, draft.values);
        const res = await workflowsApi.execute(name, { input, wait_for_result: false });
        const id = String(res["execution_id"] ?? "");
        if (!id) throw new Error("The run was accepted, but no run id came back.");
        rememberRunInput(name, input, id);
        useExecutionWatch.getState().watch({ execution_id: id, workflow_name: name });
        // What comes next in the chat is about the run, so it goes to the chat model.
        store().patchSession(sid, { target: null, draft: null });
        say(
          sid,
          `Running **${plain(humanise(name))}**. You can follow it here.`,
          { kind: "run", workflow: name, executionId: id, values: draft.values },
          into,
        );
      } catch (e) {
        void qc.invalidateQueries({ queryKey: QK.workflowPrerequisites(name) });
        say(
          sid,
          `**The workflow was not started.** ${plain(errorMessage(e))}\n\nNothing has run. Correct this below, then try again.`,
          { kind: "review", workflow: name },
          into,
        );
      } finally {
        startingRef.current = false;
        setStarting(false);
      }
    };

    /** One chat message while a workflow is being filled in. Returns how to stop waiting for it. */
    const send = (sid: string, text: string, attachments: Attachment[], onSettled: () => void) => {
      const before = sessionOf(sid)?.messages ?? [];
      said(sid, text, attachments);
      const into = newMessageId();
      store().appendMessage(sid, { id: into, role: "assistant", content: "", streaming: true });
      let stopped = false;

      const read = async () => {
        const draft = sessionOf(sid)?.draft;
        if (!draft) return;
        const { def, fields } = await load(draft.workflow);
        const res = await workflowsApi.readInputs(def.name, {
          message: text,
          values: payloadOf(fields, draft.values),
          asked: draft.asked,
          history: before
            .slice(-HISTORY_TURNS)
            .map((m) => ({ role: m.role, content: messageText(m).slice(0, TURN_CHARS) })),
          ...(attachments.length ? { attachments } : {}),
          model: modelRef.current,
        });
        if (stopped || sessionOf(sid)?.draft?.workflow !== def.name) return;

        const names = Object.keys(res.values);
        const changed = names.length > 0 || res.clear.length > 0;
        if (res.intent === "cancel" && !changed) {
          store().patchSession(sid, { target: null, draft: null });
          say(sid, "Stopped. Nothing was run.", undefined, into);
          return;
        }
        if (changed) {
          const given = valuesFromPayload(
            fields.filter((r) => names.includes(r.name)),
            res.values,
          );
          const blank = startValues(fields);
          store().updateDraft(sid, (d) => {
            const values = { ...d.values, ...given };
            for (const n of res.clear) {
              delete values[n];
              if (blank[n] !== undefined) values[n] = blank[n];
            }
            return { ...d, values };
          });
        }
        const values = sessionOf(sid)?.draft?.values ?? {};
        if (res.intent === "run" && !changed && !nextField(fields, values)) {
          await run(sid, into);
          return;
        }

        const label = (n: string) => plain(fields.find((r) => r.name === n)?.label ?? n);
        const refused = Object.entries(res.problems);
        const lead: string[] = [];
        // The model answers before its values are checked: not "got it" for a refused one.
        if (res.reply && (names.length || !refused.length)) lead.push(res.reply);
        if (names.length) lead.push(captured(fields, values, names));
        if (refused.length)
          lead.push(
            refused
              .map(([n, why]) => `I could not use that for **${label(n)}**: ${plain(why)}.`)
              .join("\n\n"),
          );
        if (res.model_error)
          lead.push(
            names.length
              ? "The chat model did not answer, so I took your message as the value."
              : `I could not read that, because the chat model did not answer: ${plain(res.model_error)}\n\nUse the form below, or try again.`,
          );
        goOn(sid, def, fields, lead.join("\n\n"), into);
      };

      read()
        .catch((e: unknown) => {
          if (stopped) return;
          store().updateMessage(sid, into, {
            streaming: false,
            error: `Your message could not be read: ${errorMessage(e)}`,
          });
        })
        .finally(() => {
          if (stopped) return;
          store().updateMessage(sid, into, { streaming: false });
          onSettled();
        });

      return () => {
        stopped = true;
        store().updateMessage(sid, into, { streaming: false, error: "Stopped." });
      };
    };

    /** An answer given with the control under a question. */
    const answer = async (sid: string, r: ResolvedField, value: FieldValue) => {
      const draft = sessionOf(sid)?.draft;
      if (!draft) return;
      store().updateDraft(sid, (d) => ({ ...d, values: { ...d.values, [r.name]: value } }));
      said(sid, plain(valueLine(r, value)));
      const { def, fields } = await load(draft.workflow);
      goOn(sid, def, fields);
    };

    const setValue = (sid: string, name: string, value: FieldValue) =>
      store().updateDraft(sid, (d) => ({ ...d, values: { ...d.values, [name]: value } }));
    const setDocuments = (sid: string, name: string, fn: (v: DocumentValue) => DocumentValue) =>
      store().updateDraft(sid, (d) => {
        const now = d.values[name];
        return {
          ...d,
          values: { ...d.values, [name]: fn(isDocumentValue(now) ? now : emptyDocuments()) },
        };
      });

    /** The document asked for is there: note it in the chat and go on. */
    const documentsGiven = async (sid: string, r: ResolvedField) => {
      const draft = sessionOf(sid)?.draft;
      if (!draft || draft.asked !== r.name || problemWith(r, draft.values)) return;
      store().updateDraft(sid, (d) => ({ ...d, asked: null }));
      said(sid, `Attached for **${plain(r.label)}**: ${plain(valueLine(r, draft.values[r.name]))}`);
      const { def, fields } = await load(draft.workflow);
      goOn(sid, def, fields);
    };

    const upload = async (sid: string, name: string, file: File) => {
      const draft = sessionOf(sid)?.draft;
      if (!draft) return;
      const { def, fields } = await load(draft.workflow);
      const r = fields.find((f) => f.name === name);
      if (!r) return;
      const label = plain(r.label);
      if (file.size > maxSizeMb(r.field) * 1024 * 1024) {
        goOn(
          sid,
          def,
          fields,
          `${plain(file.name)} is larger than the ${maxSizeMb(r.field)} MB that **${label}** takes.`,
        );
        return;
      }
      setDocuments(sid, name, (v) => ({ ...v, mode: "upload", pending: v.pending + 1 }));
      const settle = (fn: (v: DocumentValue) => DocumentValue) =>
        setDocuments(sid, name, (v) => fn({ ...v, pending: Math.max(0, v.pending - 1) }));
      let lead = "";
      try {
        const res = await workflowsApi.uploadInputDocument(def.name, name, file);
        settle((v) => ({
          ...v,
          docs: [
            ...v.docs,
            {
              ref: res.ref,
              name: res.name,
              size: res.size,
              chars: res.chars,
              preview: res.preview,
            },
          ],
        }));
        if (sessionOf(sid)?.draft?.workflow !== def.name) return;
        said(sid, `Attached for **${label}**: ${plain(res.name)}`);
      } catch (e) {
        settle((v) => v);
        lead = `${plain(file.name)} could not be uploaded for **${label}**: ${plain(errorMessage(e))}`;
      }
      const values = sessionOf(sid)?.draft?.values ?? {};
      const busy = Object.values(values).some((v) => isDocumentValue(v) && v.pending > 0);
      // Of several files dropped together, the last one to land moves the chat on.
      if (lead || !busy) goOn(sid, def, fields, lead);
    };

    /**
     * Files picked with "+": each goes to the document input it fits. Returns the
     * ones no input takes; the chat model reads those with the next message.
     */
    const attach = async (sid: string, files: File[]): Promise<File[]> => {
      const draft = sessionOf(sid)?.draft;
      if (!draft) return files;
      const { fields } = await load(draft.workflow);
      const left: File[] = [];
      const taken = new Map<string, number>();
      for (const file of files) {
        const values = sessionOf(sid)?.draft?.values ?? {};
        const fits = inputsFor(file, fields, values).filter((r) => {
          const v = values[r.name];
          const used = isDocumentValue(v) ? v.docs.length + v.pending : 0;
          return used + (taken.get(r.name) ?? 0) < maxFiles(r.field);
        });
        const only = fits.length === 1 ? fits[0] : undefined;
        if (only) {
          taken.set(only.name, (taken.get(only.name) ?? 0) + 1);
          void upload(sid, only.name, file);
        } else if (fits.length)
          setChoices((c) => [
            ...c,
            {
              id: newMessageId(),
              sid,
              file,
              options: fits.map((r) => ({ name: r.name, label: r.label })),
            },
          ]);
        else left.push(file);
      }
      return left;
    };

    const choose = (choice: FileChoice, field: string | null) => {
      setChoices((c) => c.filter((x) => x.id !== choice.id));
      if (field) void upload(choice.sid, field, choice.file);
    };

    const useExamples = async (sid: string) => {
      const draft = sessionOf(sid)?.draft;
      if (!draft) return;
      const { def, fields } = await load(draft.workflow);
      store().updateDraft(sid, (d) => ({ ...d, values: withExamples(fields, d.values) }));
      goOn(
        sid,
        def,
        fields,
        "I filled the empty inputs with the workflow's example values. Replace any that should be real.",
      );
    };

    const showForm = (sid: string) => {
      const draft = sessionOf(sid)?.draft;
      if (!draft) return;
      store().updateDraft(sid, (d) => ({ ...d, asked: null }));
      say(sid, "Here are all the inputs in one form.", {
        kind: "review",
        workflow: draft.workflow,
      });
    };

    /** Fill in the workflow again, starting from what an earlier run was given. */
    const again = async (sid: string, card: Extract<WorkflowCard, { kind: "run" }>) => {
      try {
        const { def, fields } = await load(card.workflow, 0);
        const known = new Set(fields.map((r) => r.name));
        const kept = Object.entries(card.values).filter(([k, v]) => known.has(k) && !isEmpty(v));
        store().patchSession(sid, {
          target: { kind: "workflow", id: def.name, name: humanise(def.name) },
          draft: {
            workflow: def.name,
            asked: null,
            values: { ...startValues(fields), ...Object.fromEntries(kept) },
          },
        });
        goOn(sid, def, fields, "These are the inputs of that run.");
      } catch (e) {
        say(sid, `The workflow could not be opened: ${plain(errorMessage(e))}`);
      }
    };

    /** The card shows another run now: the one it was resumed as, or resumed from. */
    const showRun = (sid: string, message: Message, executionId: string) => {
      if (message.card?.kind !== "run") return;
      store().updateMessage(sid, message.id, {
        content: `Showing run ${executionId.slice(0, 8)} of **${plain(humanise(message.card.workflow))}**.`,
        context: undefined,
        card: { ...message.card, executionId, status: undefined },
      });
      useExecutionWatch
        .getState()
        .watch({ execution_id: executionId, workflow_name: message.card.workflow });
    };

    /** The run ended: say so in the chat, and keep what a follow-up question needs. */
    const finished = (
      sid: string,
      message: Message,
      detail: ExecutionDetail,
      def: WorkflowDefinition | null,
    ) => {
      if (message.card?.kind !== "run") return;
      const status = detail.status.toUpperCase();
      const name = `**${plain(humanise(message.card.workflow))}**`;
      const took = detail.total_duration_ms
        ? ` in ${formatDuration(detail.total_duration_ms)}`
        : "";
      let content = `${name} finished${took}.`;
      let context: string | undefined;
      if (isFailedStatus(status)) {
        const live = buildLiveRun(detail, def);
        const step = live.failedStep;
        const stopped = /CANCEL|TERMINATED/.test(status);
        content = stopped
          ? `${name} was stopped.`
          : `${name} failed${step ? ` at step \`${step.id}\`` : ""}: ${plain(summariseError(live.failure).headline)}`;
        context = [
          `[Workflow run ${detail.execution_id}, status ${status}]`,
          step
            ? `Failed step: ${step.id} (${step.type ?? "unknown type"}). ${step.description ?? ""}`
            : "",
          `Steps finished before it: ${
            live.steps
              .filter((s) => s.state === "done")
              .map((s) => s.id)
              .join(", ") || "none"
          }`,
          `Error: ${(live.failure ?? "none reported").slice(0, ERROR_CHARS)}`,
        ]
          .filter(Boolean)
          .join("\n");
      } else if (detail.result != null) {
        const text = asText(resolveResult(detail.result, def).value).text;
        context = `[Result of the workflow run ${detail.execution_id}]\n${text.slice(0, RESULT_CHARS)}`;
      }
      store().updateMessage(sid, message.id, {
        content,
        context,
        card: { ...message.card, status },
      });
    };

    return {
      start,
      leave,
      send,
      run,
      answer,
      setValue,
      setDocuments,
      documentsGiven,
      attach,
      choose,
      useExamples,
      showForm,
      again,
      showRun,
      finished,
    };
  }, [qc]);

  return { ...actions, choices, starting };
}

export type WorkflowChat = ReturnType<typeof useWorkflowChat>;
