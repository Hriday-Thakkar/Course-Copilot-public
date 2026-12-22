// How text from outside (a repository, a schedule, a judge, the model) is made safe to
// print: a dangerous character becomes a visible marker, anything else is left alone.
// No React and no fetch, so Node can run this file directly. The <Text> component that
// draws the result is in components/Text.tsx; the rules are in
// docs/plan-assignment-tracker.md.

export interface TextPart {
  text: string;
  /** True for a marker the page draws as a styled element, not for typed text. */
  marked: boolean;
}

const BIDI = new Set([
  0x061c, 0x200e, 0x200f, 0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x2066, 0x2067, 0x2068, 0x2069,
]);
const hex = (cp: number) => "U+" + cp.toString(16).toUpperCase().padStart(4, "0");

/** "always": marked wherever it occurs. "soft": invisible, but legitimate alone
 *  (a joiner in an emoji sequence, a selector, a ZWNJ in Persian); marked only in a
 *  run of two or more or when a whole word is invisible. "plain": everything else. */
function classify(ch: string): "always" | "soft" | "plain" {
  const cp = ch.codePointAt(0) as number;
  if (BIDI.has(cp)) return "always";
  if (cp === 0x09 || cp === 0x0a) return "plain";
  if (/\p{Cc}|\p{Zl}|\p{Zp}|\p{Cs}/u.test(ch)) return "always";
  if (cp >= 0xe0000 && cp <= 0xe007f) return "always"; // the tag block, assigned or not
  if (cp === 0x2800 || /\p{Default_Ignorable_Code_Point}/u.test(ch)) return "soft";
  return "plain";
}

/** Text from outside (a repository, a schedule, a judge) as segments: unmarked text
 *  verbatim, dangerous characters as marked `U+XXXX` segments. The page renders a
 *  marked segment as a styled element, so a "⟦U+202E⟧" typed into a file is ordinary
 *  text and cannot pass for a marker. CRLF becomes LF first. */
export function displayParts(text: string): TextPart[] {
  const chars = Array.from(text.replace(/\r\n?/g, "\n"));
  const kinds = chars.map(classify);
  const parts: TextPart[] = [];
  let plain = "";
  const flush = () => {
    if (plain) parts.push({ text: plain, marked: false });
    plain = "";
  };
  let i = 0;
  while (i < chars.length) {
    if (kinds[i] === "plain") {
      plain += chars[i++];
      continue;
    }
    if (kinds[i] === "always") {
      flush();
      parts.push({ text: hex(chars[i].codePointAt(0) as number), marked: true });
      i++;
      continue;
    }
    let end = i;
    while (end < chars.length && kinds[end] === "soft") end++;
    const wholeWord =
      (i === 0 || /\s/.test(chars[i - 1])) && (end === chars.length || /\s/.test(chars[end]));
    if (end - i >= 2 || wholeWord) {
      flush();
      parts.push({
        text: chars.slice(i, end).map((c) => hex(c.codePointAt(0) as number)).join(" "),
        marked: true,
      });
    } else {
      plain += chars.slice(i, end).join("");
    }
    i = end;
  }
  flush();
  return parts;
}

/** The same, flattened for contexts that cannot render elements. */
export const displayString = (text: string): string =>
  displayParts(text)
    .map((p) => (p.marked ? `⟦${p.text}⟧` : p.text))
    .join("");
