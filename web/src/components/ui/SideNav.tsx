import type { LucideIcon } from "lucide-react";

/**
 * A column of pages to switch between, beside the page it shows: Settings'
 * sections. The current page is marked with aria-current, so a screen reader
 * hears which one is open.
 */

export interface SideNavItem<Id extends string> {
  id: Id;
  label: string;
  icon: LucideIcon;
}

interface SideNavProps<Id extends string> {
  items: SideNavItem<Id>[];
  current: Id;
  onSelect: (id: Id) => void;
  /** What the pages are, for assistive tech: "Settings sections". */
  label: string;
}

const ITEM =
  "flex items-center gap-2.5 w-full px-3 py-2 rounded-ctl text-sm text-left " +
  "transition-app focus-visible:outline-none focus-visible:ring-2 " +
  "focus-visible:ring-app-ring";

export function SideNav<Id extends string>({
  items,
  current,
  onSelect,
  label,
}: SideNavProps<Id>) {
  return (
    <nav
      aria-label={label}
      className="flex flex-col gap-0.5 w-52 shrink-0 p-3 border-r border-app-border bg-app-sidebar"
    >
      {items.map(({ id, label: itemLabel, icon: Icon }) => {
        const active = id === current;
        return (
          <button
            key={id}
            type="button"
            aria-current={active ? "page" : undefined}
            onClick={() => onSelect(id)}
            className={
              ITEM +
              (active
                ? " bg-app-active text-app-fg font-medium"
                : " text-app-fg-muted hover:bg-app-hover hover:text-app-fg")
            }
          >
            <Icon aria-hidden className="w-4 h-4 shrink-0" />
            {itemLabel}
          </button>
        );
      })}
    </nav>
  );
}
