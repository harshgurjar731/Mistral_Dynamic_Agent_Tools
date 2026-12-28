import { useRouterState } from "@tanstack/react-router";
import { useMemo } from "react";
import { canOpen, useCurrentUser } from "@/lib/auth";
import { useUiConfig } from "@/lib/uiConfig";
import { arrangeNav, navLabel, parseNavLayout, sectionLabel, type NavItem } from "./nav-items";

export type ShownNavItem = NavItem & { label: string };

/**
 * The menu as this user sees it — sections, pages in the saved order with
 * their renamed labels, only what their role can open — and the current page.
 * Shared by the sidebar (the tabs) and the header (the breadcrumb).
 */
export function useNavSections() {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const ui = useUiConfig();
  const user = useCurrentUser();

  const sections = useMemo(
    () =>
      // Sections, order, visibility and labels come from the admin console's
      // Navigation menu page. A section with nothing to show is left out.
      arrangeNav(parseNavLayout(ui.UI_NAV_LAYOUT))
        .map((section) => ({
          group: { id: section.id, label: sectionLabel(section) },
          items: section.rows
            .filter((r) => !r.hidden && canOpen(user, r.item.to))
            .map((r): ShownNavItem => ({ ...r.item, label: navLabel(r) })),
        }))
        .filter((section) => section.items.length > 0),
    [ui.UI_NAV_LAYOUT, user],
  );

  const matches = (to: string) =>
    to === "/" ? pathname === "/" : pathname === to || pathname.startsWith(`${to}/`);
  // Only the most specific item lights up (/workflows/activities/x → Activities, not Workflows).
  const active = sections
    .flatMap((s) => s.items.map((item) => ({ item, group: s.group })))
    .filter(({ item }) => matches(item.to))
    .sort((a, b) => b.item.to.length - a.item.to.length)[0];

  return { sections, active, pathname };
}
