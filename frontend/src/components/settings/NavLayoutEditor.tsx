/**
 * Editor for UI_NAV_LAYOUT, the app's navigation menu: add, rename, reorder
 * and delete sections, put any page in any section, choose which pages are
 * shown, and rename each feature — its sidebar label, page title, page
 * description and browser tab name.
 *
 * A page moves by its grip, by the arrows (past the edge of a section it goes
 * to the next one), by its "Move to" menu, or by a section's "Add page" menu.
 * Every page is always in exactly one section, so none can be lost.
 *
 * Used by Admin console → Navigation menu and by the Settings page; both keep
 * the edits as a draft until saved.
 */
import { useEffect, useMemo, useRef, useState, type DragEvent, type ReactNode } from "react";
import {
  ArrowDown,
  ArrowUp,
  Eye,
  EyeOff,
  FolderInput,
  GripVertical,
  Lock,
  PencilLine,
  Plus,
  RotateCcw,
  Trash2,
} from "lucide-react";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import {
  LOCKED_NAV,
  arrangeNav,
  navLabel,
  parseNavLayout,
  sectionLabel,
  serializeNavLayout,
  type NavMenuSection,
  type NavRow,
  type TextField,
} from "@/components/layout/nav-items";
import { cn } from "@/lib/utils";

const iconButton =
  "rounded p-1 text-muted-foreground transition hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-30";
const textButton =
  "rounded-md px-2 py-1 text-[11px] text-muted-foreground transition hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-40";

/** Where a dragged page would land: before the page at `index` of the section. */
type DropSpot = { section: string; index: number };

const newSectionId = () => `s-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;

/** The menu with page `to` taken out and put at `index` of section `target`. */
function withPageAt(
  menu: NavMenuSection[],
  to: string,
  target: string,
  index: number,
): NavMenuSection[] {
  const from = menu.find((s) => s.rows.some((r) => r.item.to === to));
  const row = from?.rows.find((r) => r.item.to === to);
  if (!from || !row) return menu;
  // Taking it out of the same section shifts everything after it up by one.
  const at = from.id === target && from.rows.indexOf(row) < index ? index - 1 : index;
  return menu.map((s) => {
    const rows = s.rows.filter((r) => r !== row);
    if (s.id === target) rows.splice(at, 0, row);
    return { ...s, rows };
  });
}

export function NavLayoutEditor({
  value,
  onChange,
  disabled = false,
}: {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  const menu = useMemo(() => arrangeNav(parseNavLayout(value)), [value]);
  const [dragged, setDragged] = useState<string | null>(null);
  const [spot, setSpot] = useState<DropSpot | null>(null);
  /** The page whose texts are open. */
  const [editing, setEditing] = useState<string | null>(null);
  /** The section asking where its pages go before it is deleted. */
  const [deleting, setDeleting] = useState<string | null>(null);
  /** The section just added: its name is selected, ready to type over. */
  const [added, setAdded] = useState<string | null>(null);

  const commit = (next: NavMenuSection[]) => onChange(serializeNavLayout(next));
  const rows = menu.flatMap((s) => s.rows);

  const movePage = (to: string, section: string, index: number) =>
    commit(withPageAt(menu, to, section, index));

  const patchRow = (to: string, patch: (row: NavRow) => Partial<NavRow>) =>
    commit(
      menu.map((s) => ({
        ...s,
        rows: s.rows.map((r) => (r.item.to === to ? { ...r, ...patch(r) } : r)),
      })),
    );
  const patchAllRows = (patch: Partial<NavRow>) =>
    commit(menu.map((s) => ({ ...s, rows: s.rows.map((r) => ({ ...r, ...patch })) })));

  /** One step up or down; at the edge of its section a page crosses into the next. */
  const stepPage = (sectionIndex: number, index: number, by: -1 | 1) => {
    const section = menu[sectionIndex]!;
    const to = section.rows[index]!.item.to;
    const next = index + by;
    if (next >= 0 && next < section.rows.length) {
      return movePage(to, section.id, by > 0 ? next + 1 : next);
    }
    const neighbour = menu[sectionIndex + by];
    if (neighbour) movePage(to, neighbour.id, by > 0 ? 0 : neighbour.rows.length);
  };

  const addSection = () => {
    const id = newSectionId();
    setAdded(id);
    commit([...menu, { id, label: "New section", rows: [] }]);
  };
  const renameSection = (id: string, label: string) =>
    commit(menu.map((s) => (s.id === id ? { ...s, label } : s)));
  const moveSection = (from: number, to: number) => {
    const next = menu.slice();
    const [section] = next.splice(from, 1);
    next.splice(to, 0, section!);
    commit(next);
  };
  const deleteSection = (id: string, moveTo?: string) => {
    const orphans = menu.find((s) => s.id === id)?.rows ?? [];
    setDeleting(null);
    commit(
      menu
        .filter((s) => s.id !== id)
        .map((s) => (s.id === moveTo ? { ...s, rows: [...s.rows, ...orphans] } : s)),
    );
  };

  const endDrag = () => {
    setDragged(null);
    setSpot(null);
  };
  const hover = (e: DragEvent, section: string, index: number) => {
    if (dragged === null) return;
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = "move";
    if (spot?.section !== section || spot.index !== index) setSpot({ section, index });
  };

  const shown = rows.filter((r) => !r.hidden).length;
  const renamed = rows.filter((r) => Object.keys(r.text).length).length;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
        <span>
          <span className="font-medium text-foreground">{menu.length}</span> section
          {menu.length === 1 ? "" : "s"} ·{" "}
          <span className="font-medium text-foreground">{shown}</span> of {rows.length} pages shown
          {renamed ? (
            <>
              {" "}
              · <span className="font-medium text-foreground">{renamed}</span> renamed
            </>
          ) : null}
        </span>
        <div className="flex flex-wrap items-center gap-1">
          <button
            type="button"
            disabled={disabled || !value}
            onClick={() => onChange("")}
            title="Back to the built-in sections, pages and names"
            className={textButton}
          >
            Restore built-in menu
          </button>
          <button
            type="button"
            disabled={disabled || !renamed}
            onClick={() => patchAllRows({ text: {} })}
            className={textButton}
          >
            Restore page names
          </button>
          <button
            type="button"
            disabled={disabled || shown === rows.length}
            onClick={() => patchAllRows({ hidden: false })}
            className={textButton}
          >
            Show all pages
          </button>
        </div>
      </div>

      {menu.map((section, sectionIndex) => {
        const name = sectionLabel(section);
        const others = menu.filter((s) => s.id !== section.id);
        const isTarget = spot?.section === section.id;
        return (
          <section
            key={section.id}
            aria-label={`Section ${name}`}
            // Over the heading, the gaps or an empty section: the end of the list.
            onDragOver={(e) => hover(e, section.id, section.rows.length)}
            onDragLeave={(e) => {
              if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setSpot(null);
            }}
            onDrop={(e) => {
              if (dragged === null) return;
              e.preventDefault();
              if (spot) movePage(dragged, spot.section, spot.index);
              endDrag();
            }}
            className={cn(
              "overflow-hidden rounded-xl border bg-background/40 transition-colors",
              isTarget ? "border-primary/50" : "border-border/60",
            )}
          >
            <div className="flex flex-wrap items-center gap-2 border-b border-border/50 bg-background/60 px-2.5 py-2">
              <SectionName
                section={section}
                disabled={disabled}
                selectOnMount={added === section.id}
                onChange={(label) => renameSection(section.id, label)}
              />
              <span className="mr-auto shrink-0 text-[10px] text-muted-foreground">
                {section.rows.length} page{section.rows.length === 1 ? "" : "s"}
              </span>
              <AddPageMenu
                sections={others}
                into={name}
                disabled={disabled}
                onAdd={(to) => movePage(to, section.id, section.rows.length)}
              />
              <div className="flex shrink-0 items-center gap-0.5">
                <button
                  type="button"
                  disabled={disabled || sectionIndex === 0}
                  onClick={() => moveSection(sectionIndex, sectionIndex - 1)}
                  aria-label={`Move section ${name} up`}
                  title="Move section up"
                  className={iconButton}
                >
                  <ArrowUp className="size-3.5" />
                </button>
                <button
                  type="button"
                  disabled={disabled || sectionIndex === menu.length - 1}
                  onClick={() => moveSection(sectionIndex, sectionIndex + 1)}
                  aria-label={`Move section ${name} down`}
                  title="Move section down"
                  className={iconButton}
                >
                  <ArrowDown className="size-3.5" />
                </button>
                <button
                  type="button"
                  disabled={disabled || menu.length === 1}
                  onClick={() =>
                    section.rows.length
                      ? setDeleting(deleting === section.id ? null : section.id)
                      : deleteSection(section.id)
                  }
                  aria-label={`Delete section ${name}`}
                  title={menu.length === 1 ? "The menu needs one section" : "Delete section"}
                  className={cn(iconButton, "hover:text-red")}
                >
                  <Trash2 className="size-3.5" />
                </button>
              </div>
            </div>

            {deleting === section.id && others.length ? (
              <DeleteSection
                name={name}
                pages={section.rows.length}
                others={others}
                onCancel={() => setDeleting(null)}
                onDelete={(moveTo) => deleteSection(section.id, moveTo)}
              />
            ) : null}

            {section.rows.length === 0 ? (
              <p className="px-4 py-4 text-center text-[11px] text-muted-foreground">
                Drag a page here or use “Add page”. An empty section is not shown in the menu.
              </p>
            ) : (
              <ol className="divide-y divide-border/50">
                {section.rows.map((row, index) => {
                  const to = row.item.to;
                  const last = index === section.rows.length - 1;
                  return (
                    <PageRow
                      key={to}
                      row={row}
                      disabled={disabled}
                      open={editing === to}
                      dragged={dragged === to}
                      dropLine={
                        !isTarget || dragged === null
                          ? null
                          : spot.index === index
                            ? "before"
                            : last && spot.index > index
                              ? "after"
                              : null
                      }
                      moveTargets={others}
                      canMoveUp={index > 0 || sectionIndex > 0}
                      canMoveDown={!last || sectionIndex < menu.length - 1}
                      onStep={(by) => stepPage(sectionIndex, index, by)}
                      onMoveTo={(id) =>
                        movePage(to, id, menu.find((s) => s.id === id)?.rows.length ?? 0)
                      }
                      onToggleOpen={() => setEditing(editing === to ? null : to)}
                      onHidden={(hidden) => patchRow(to, () => ({ hidden }))}
                      onText={(field, text) =>
                        patchRow(to, (r) => ({ text: { ...r.text, [field]: text } }))
                      }
                      onResetText={() => patchRow(to, () => ({ text: {} }))}
                      onDragStart={() => setDragged(to)}
                      onDragEnd={endDrag}
                      onDragOver={(e) => {
                        const box = e.currentTarget.getBoundingClientRect();
                        const below = e.clientY > box.top + box.height / 2;
                        hover(e, section.id, below ? index + 1 : index);
                      }}
                    />
                  );
                })}
              </ol>
            )}
          </section>
        );
      })}

      <button
        type="button"
        disabled={disabled}
        onClick={addSection}
        className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-dashed border-border px-3 py-2.5 text-xs font-medium text-muted-foreground transition hover:border-primary/50 hover:bg-primary/5 hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
      >
        <Plus className="size-3.5" /> Add section
      </button>
    </div>
  );
}

function SectionName({
  section,
  disabled,
  selectOnMount,
  onChange,
}: {
  section: NavMenuSection;
  disabled: boolean;
  selectOnMount: boolean;
  onChange: (label: string) => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (!selectOnMount) return;
    ref.current?.focus();
    ref.current?.select();
  }, [selectOnMount]);
  return (
    <Input
      ref={ref}
      value={section.label}
      // Shown while blank, and what the menu then uses.
      placeholder={sectionLabel({ id: section.id, label: "" })}
      disabled={disabled}
      maxLength={40}
      aria-label={`Name of section ${sectionLabel(section)}`}
      onChange={(e) => onChange(e.target.value)}
      className="h-7 w-44 min-w-0 text-xs font-semibold"
    />
  );
}

/** Every page of the other sections; choosing one moves it here. */
function AddPageMenu({
  sections,
  into,
  disabled,
  onAdd,
}: {
  sections: NavMenuSection[];
  into: string;
  disabled: boolean;
  onAdd: (to: string) => void;
}) {
  const filled = sections.filter((s) => s.rows.length);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          disabled={disabled || !filled.length}
          aria-label={`Add a page to ${into}`}
          className="inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium text-primary transition hover:bg-primary/10 disabled:pointer-events-none disabled:opacity-40"
        >
          <Plus className="size-3" /> Add page
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="custom-scrollbar max-h-80 w-56 overflow-y-auto">
        {filled.map((s) => (
          <div key={s.id} role="group" aria-label={sectionLabel(s)}>
            <DropdownMenuLabel className="py-1 text-[10px] text-muted-foreground">
              From {sectionLabel(s)}
            </DropdownMenuLabel>
            {s.rows.map((r) => {
              const Icon = r.item.icon;
              return (
                <DropdownMenuItem
                  key={r.item.to}
                  onSelect={() => onAdd(r.item.to)}
                  className="gap-2 text-xs"
                >
                  <Icon className="size-3.5 text-muted-foreground" />
                  <span className="truncate">{navLabel(r)}</span>
                </DropdownMenuItem>
              );
            })}
          </div>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Deleting a section keeps its pages: this asks which section takes them. */
function DeleteSection({
  name,
  pages,
  others,
  onCancel,
  onDelete,
}: {
  name: string;
  pages: number;
  others: NavMenuSection[];
  onCancel: () => void;
  onDelete: (moveTo: string) => void;
}) {
  const [picked, setPicked] = useState("");
  // The picked section can itself be deleted while this is open.
  const target = others.some((s) => s.id === picked) ? picked : others[0]!.id;
  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-red/20 bg-red/5 px-3 py-2 text-[11px] text-foreground">
      <label className="flex flex-wrap items-center gap-2">
        Delete “{name}” and move its {pages} page{pages === 1 ? "" : "s"} to
        <select
          value={target}
          onChange={(e) => setPicked(e.target.value)}
          className="h-7 max-w-44 rounded-md border border-border bg-background px-2 text-[11px] text-foreground"
        >
          {others.map((s) => (
            <option key={s.id} value={s.id}>
              {sectionLabel(s)}
            </option>
          ))}
        </select>
      </label>
      <span className="ml-auto flex gap-1">
        <button type="button" onClick={onCancel} className={textButton}>
          Cancel
        </button>
        <button
          type="button"
          onClick={() => onDelete(target)}
          className="rounded-md bg-red/10 px-2 py-1 text-[11px] font-medium text-red transition hover:bg-red/20"
        >
          Delete section
        </button>
      </span>
    </div>
  );
}

function PageRow({
  row,
  disabled,
  open,
  dragged,
  dropLine,
  moveTargets,
  canMoveUp,
  canMoveDown,
  onStep,
  onMoveTo,
  onToggleOpen,
  onHidden,
  onText,
  onResetText,
  onDragStart,
  onDragEnd,
  onDragOver,
}: {
  row: NavRow;
  disabled: boolean;
  /** Its texts are being edited. */
  open: boolean;
  dragged: boolean;
  dropLine: "before" | "after" | null;
  moveTargets: NavMenuSection[];
  canMoveUp: boolean;
  canMoveDown: boolean;
  onStep: (by: -1 | 1) => void;
  onMoveTo: (section: string) => void;
  onToggleOpen: () => void;
  onHidden: (hidden: boolean) => void;
  onText: (field: TextField, text: string) => void;
  onResetText: () => void;
  onDragStart: () => void;
  onDragEnd: () => void;
  onDragOver: (e: DragEvent<HTMLLIElement>) => void;
}) {
  const Icon = row.item.icon;
  const label = navLabel(row);
  const locked = LOCKED_NAV.has(row.item.to);
  const isRenamed = Object.keys(row.text).length > 0;
  return (
    <li
      // Not while its texts are open: a draggable parent fights text selection.
      draggable={!disabled && !open}
      onDragStart={(e) => {
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", row.item.to);
        onDragStart();
      }}
      onDragOver={onDragOver}
      onDragEnd={onDragEnd}
      className={cn(
        "relative transition-colors",
        row.hidden ? "bg-transparent" : "bg-background-elevated/40",
        dragged && "opacity-40",
        dropLine === "before" && "shadow-[inset_0_2px_0_0_var(--primary)]",
        dropLine === "after" && "shadow-[inset_0_-2px_0_0_var(--primary)]",
      )}
    >
      <div className="flex items-center gap-2.5 px-2.5 py-2">
        <span
          aria-hidden
          className={cn(
            "grid size-6 shrink-0 place-items-center rounded text-muted-foreground",
            disabled || open
              ? "opacity-40"
              : "cursor-grab hover:bg-accent hover:text-foreground active:cursor-grabbing",
          )}
          title={open ? "Close the texts to drag" : "Drag to reorder or to another section"}
        >
          <GripVertical className="size-3.5" />
        </span>
        <Icon
          className={cn(
            "size-4 shrink-0",
            row.hidden ? "text-muted-foreground/50" : "text-primary",
          )}
        />
        <div className="min-w-0 flex-1">
          <p
            className={cn(
              "flex min-w-0 items-center gap-1.5 text-xs font-medium",
              row.hidden
                ? "text-muted-foreground line-through decoration-muted-foreground/40"
                : "text-foreground",
            )}
          >
            <span className="truncate">{label}</span>
            {isRenamed ? (
              <span className="shrink-0 rounded border border-blue/30 bg-blue/10 px-1 text-[9px] font-semibold tracking-wide text-blue uppercase no-underline">
                renamed
              </span>
            ) : null}
          </p>
          <p className="truncate font-mono text-[10px] text-muted-foreground/70">
            {row.item.to}
            {label !== row.item.label ? (
              <span className="font-sans"> · was “{row.item.label}”</span>
            ) : null}
          </p>
        </div>

        <div className="flex shrink-0 items-center gap-0.5">
          <button
            type="button"
            disabled={disabled}
            onClick={onToggleOpen}
            aria-expanded={open}
            aria-label={`Rename ${label}`}
            title="Rename this feature and edit its page texts"
            className={cn(iconButton, open && "bg-primary/10 text-primary")}
          >
            <PencilLine className="size-3.5" />
          </button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                disabled={disabled || !moveTargets.length}
                aria-label={`Move ${label} to another section`}
                title="Move to another section"
                className={iconButton}
              >
                <FolderInput className="size-3.5" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-48">
              <DropdownMenuLabel className="py-1 text-[10px] text-muted-foreground">
                Move to
              </DropdownMenuLabel>
              {moveTargets.map((s) => (
                <DropdownMenuItem key={s.id} onSelect={() => onMoveTo(s.id)} className="text-xs">
                  <span className="truncate">{sectionLabel(s)}</span>
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
          <button
            type="button"
            disabled={disabled || !canMoveUp}
            onClick={() => onStep(-1)}
            aria-label={`Move ${label} up`}
            className={iconButton}
          >
            <ArrowUp className="size-3.5" />
          </button>
          <button
            type="button"
            disabled={disabled || !canMoveDown}
            onClick={() => onStep(1)}
            aria-label={`Move ${label} down`}
            className={iconButton}
          >
            <ArrowDown className="size-3.5" />
          </button>
        </div>

        <div className="flex w-20 shrink-0 items-center justify-end gap-1.5">
          {locked ? (
            <span
              className="inline-flex items-center gap-1 text-[10px] text-muted-foreground"
              title="Settings is always shown, so this menu can always be reached"
            >
              <Lock className="size-3" /> Always
            </span>
          ) : (
            <>
              {row.hidden ? (
                <EyeOff className="size-3 text-muted-foreground/60" />
              ) : (
                <Eye className="size-3 text-emerald" />
              )}
              <Switch
                checked={!row.hidden}
                disabled={disabled}
                onCheckedChange={(on) => onHidden(!on)}
                aria-label={`${row.hidden ? "Show" : "Hide"} ${label}`}
              />
            </>
          )}
        </div>
      </div>

      {open ? (
        <TextEditor row={row} disabled={disabled} onChange={onText} onReset={onResetText} />
      ) : null}
    </li>
  );
}

/** The four renamable texts of one feature; each placeholder is the built-in text. */
function TextEditor({
  row,
  disabled,
  onChange,
  onReset,
}: {
  row: NavRow;
  disabled: boolean;
  onChange: (field: TextField, text: string) => void;
  onReset: () => void;
}) {
  const { item, text } = row;
  const id = (f: string) => `nav-text-${item.to}-${f}`;
  return (
    <div className="space-y-3 border-t border-border/40 bg-background/50 px-4 py-3 sm:pl-[4.75rem]">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field id={id("label")} label="Sidebar label" hint="The name in the navigation menu.">
          <Input
            id={id("label")}
            value={text.label ?? ""}
            placeholder={item.label}
            disabled={disabled}
            maxLength={40}
            onChange={(e) => onChange("label", e.target.value)}
            className="h-8 text-xs"
          />
        </Field>
        <Field
          id={id("tab")}
          label="Browser tab name"
          hint="Shown before the product name in the tab."
        >
          <Input
            id={id("tab")}
            value={text.tab ?? ""}
            placeholder={item.page.tab}
            disabled={disabled}
            maxLength={60}
            onChange={(e) => onChange("tab", e.target.value)}
            className="h-8 text-xs"
          />
        </Field>
      </div>
      <Field
        id={id("title")}
        label="Page title"
        hint="The page heading. The last word — or the last line, if it has two — takes the accent colour."
      >
        <Textarea
          id={id("title")}
          value={text.title ?? ""}
          placeholder={item.page.title}
          disabled={disabled}
          rows={item.page.title.includes("\n") ? 2 : 1}
          maxLength={120}
          onChange={(e) => onChange("title", e.target.value)}
          className="min-h-8 resize-y text-xs"
        />
      </Field>
      {item.page.description !== null ? (
        <Field id={id("description")} label="Page description" hint="The line under the title.">
          <Textarea
            id={id("description")}
            value={text.description ?? ""}
            placeholder={item.page.description}
            disabled={disabled}
            rows={2}
            maxLength={400}
            onChange={(e) => onChange("description", e.target.value)}
            className="resize-y text-xs"
          />
        </Field>
      ) : null}
      <div className="flex items-center justify-between gap-2">
        <p className="text-[10px] text-muted-foreground">
          Leave a field empty to keep the built-in text.
        </p>
        <button
          type="button"
          disabled={disabled || !Object.keys(text).length}
          onClick={onReset}
          className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-muted-foreground transition hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
        >
          <RotateCcw className="size-3" /> Restore built-in texts
        </button>
      </div>
    </div>
  );
}

function Field({
  id,
  label,
  hint,
  children,
}: {
  id: string;
  label: string;
  hint: string;
  children: ReactNode;
}) {
  return (
    <div className="min-w-0">
      <label htmlFor={id} className="text-[11px] font-medium text-foreground">
        {label}
      </label>
      <div className="mt-1">{children}</div>
      <p className="mt-1 text-[10px] text-muted-foreground">{hint}</p>
    </div>
  );
}
