/**
 * Saving to the browser without depending on it.
 *
 * A site gets a few megabytes of local storage, and a write past that throws.
 * What the app keeps there is a convenience, so a failed save must never reach
 * the code that made the change: it would break off a live stream, or take the
 * page down from inside an effect.
 */
import { createJSONStorage, type StateStorage } from "zustand/middleware";

const warned = new Set<string>();

/** Save a value. False when it could not be saved (storage full or disabled). */
export function saveLocal(key: string, value: string): boolean {
  try {
    window.localStorage.setItem(key, value);
    warned.delete(key);
    return true;
  } catch (err) {
    if (!warned.has(key)) {
      warned.add(key);
      console.warn(`"${key}" was not saved in this browser: its storage is full or disabled.`, err);
    }
    return false;
  }
}

/** Local storage for a persisted store: a change that cannot be saved still applies in this tab. */
export function localStoreStorage<S>() {
  return createJSONStorage<S>(() => {
    const local = window.localStorage; // Throws on the server, where nothing is persisted.
    return {
      getItem: (key) => local.getItem(key),
      setItem: (key, value) => void saveLocal(key, value),
      removeItem: (key) => local.removeItem(key),
    } satisfies StateStorage;
  });
}

/**
 * The most a history of past runs may take in the browser, in characters. The
 * server has the full record of recent runs; these are only for older ones.
 */
export const HISTORY_BUDGET = 750_000;

/** Entries (newest first) in full while they fit the budget; the rest reduced to a summary. */
export function withinBudget<T>(
  entries: T[],
  summarise: (entry: T) => T,
  budget = HISTORY_BUDGET,
): T[] {
  let left = budget;
  return entries.map((entry) => {
    const size = JSON.stringify(entry).length;
    if (size <= left) {
      left -= size;
      return entry;
    }
    const summary = summarise(entry);
    left -= JSON.stringify(summary).length;
    return summary;
  });
}
