// Tests for lib/text.ts: which characters are marked and which text is left alone.
// Run from the repo root:  node --experimental-strip-types --test "frontend/tests/*.test.ts"
// (outside src/, so `tsc` does not check it and CI does not run it).

import assert from "node:assert/strict";
import { test } from "node:test";

import { displayParts, displayString } from "../src/lib/text.ts";

const marked = (s: string) => displayParts(s).filter((p) => p.marked).map((p) => p.text);

test("displayParts marks bidi controls, C1 controls, line separators and the tag block", () => {
  assert.deepEqual(marked("a‮b"), ["U+202E"]);
  assert.deepEqual(marked("⁦x⁩"), ["U+2066", "U+2069"]);
  assert.deepEqual(marked("a؜b"), ["U+061C"]);
  assert.deepEqual(marked("a\u0085b"), ["U+0085"]);
  assert.deepEqual(marked("a b c"), ["U+2028", "U+2029"]);
  assert.deepEqual(marked("a\u0000b"), ["U+0000"]);
  assert.deepEqual(marked("a\u{E0041}b\u{E007F}\u{E0002}"), ["U+E0041", "U+E007F", "U+E0002"]); // E0002 is unassigned
});

test("displayParts marks runs of invisibles and a whole invisible word, but not a single legitimate one", () => {
  assert.deepEqual(marked("a​​b"), ["U+200B U+200B"]);
  assert.deepEqual(marked("a ​ b"), ["U+200B"]);
  assert.deepEqual(marked("a ⠀ b"), ["U+2800"]);
  assert.deepEqual(marked("a​b"), []); // one zero-width space inside a word is let through
});

test("displayParts leaves ordinary text alone: CRLF, emoji, Persian, tabs and newlines", () => {
  assert.deepEqual(displayParts("a\r\nb\r\nc"), [{ text: "a\nb\nc", marked: false }]);
  const family = "\u{1F468}‍\u{1F469}‍\u{1F467}";
  assert.deepEqual(displayParts(family), [{ text: family, marked: false }]);
  const heart = "❤️";
  assert.deepEqual(displayParts(heart), [{ text: heart, marked: false }]);
  const persian = "می‌خواهم";
  assert.deepEqual(displayParts(persian), [{ text: persian, marked: false }]);
  assert.deepEqual(displayParts("col1\tcol2\nrow"), [{ text: "col1\tcol2\nrow", marked: false }]);
  assert.deepEqual(displayParts("src/main.py: def f():"), [{ text: "src/main.py: def f():", marked: false }]);
  assert.deepEqual(displayParts(""), []);
});

test("displayParts: a marker typed into the text stays ordinary text", () => {
  assert.deepEqual(displayParts("a⟦U+202E⟧b"), [{ text: "a⟦U+202E⟧b", marked: false }]);
  assert.equal(displayString("a‮b"), "a⟦U+202E⟧b");
});
