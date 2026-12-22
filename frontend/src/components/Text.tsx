import { useMemo } from "react";
import { displayParts } from "../lib/text";

/** Text from outside, as React text. A dangerous character becomes a styled marker
 *  that only the page can draw; nothing here is markup or an attribute. Ordinary
 *  text prints exactly as it is. */
export function Text({ value }: { value: string }) {
  const parts = useMemo(() => displayParts(value), [value]);
  return (
    <>
      {parts.map((part, i) =>
        part.marked ? (
          <span
            key={i}
            className="mx-0.5 rounded bg-fuchsia-100 px-1 font-mono text-xs text-fuchsia-800 dark:bg-fuchsia-900/60 dark:text-fuchsia-200"
          >
            {part.text}
          </span>
        ) : (
          <span key={i}>{part.text}</span>
        ),
      )}
    </>
  );
}
