// Folding text for quote matching, the same rules as review/text.py (keep the two in step):
// NFKC per character, curly quotes and dashes unified, soft hyphens and zero-width characters
// and all whitespace dropped, and a hyphen between two letters dropped (a line-end break in a PDF).

const QUOTES = new Map([..."‘’‚‛′´`"].map((c) => [c, "'"]));
for (const c of "“”„‟″«»") QUOTES.set(c, '"');
const DASHES = new Set([..."‐‑‒–—―−﹣－"]);
const DROPPED = new Set([..."­​‌‍⁠﻿"]);
const SPACE = /\s/u;
const LETTER = /\p{L}/u;

// Returns { text, index } where index[k] is the position in `source` of folded character k.
// Positions count UTF-16 code units, as JavaScript strings do.
export function foldMap(source) {
  const chars = [];
  const index = [];
  let i = 0;
  for (const ch of source) {
    if (!DROPPED.has(ch)) {
      for (let c of ch.normalize("NFKC")) {
        c = QUOTES.get(c) ?? c;
        if (DASHES.has(c)) c = "-";
        if (SPACE.test(c) || DROPPED.has(c)) continue;
        chars.push(c);
        index.push(i);
      }
    }
    i += ch.length;
  }
  const keepText = [];
  const keepIndex = [];
  for (let k = 0; k < chars.length; k++) {
    const c = chars[k];
    if (c === "-" && k > 0 && k < chars.length - 1 && LETTER.test(chars[k - 1]) && LETTER.test(chars[k + 1])) continue;
    keepText.push(c);
    keepIndex.push(index[k]);
  }
  return { text: keepText.join(""), index: keepIndex };
}

export function fold(source) {
  return foldMap(source).text;
}

// Where `quote` is in a folded haystack: { start, end } in folded positions, and how it matched.
// Tries the whole quote, then ignoring case, then its first or last 80 characters.
export function findFolded(folded, quote) {
  const wanted = fold(quote);
  if (!wanted) return null;
  let at = folded.text.indexOf(wanted);
  if (at >= 0) return { start: at, end: at + wanted.length, how: "exact" };
  const lower = folded.lower ?? (folded.lower = folded.text.toLowerCase());
  const low = wanted.toLowerCase();
  if (lower.length !== folded.text.length) return null; // Rare letters change length in lower case.
  at = lower.indexOf(low);
  if (at >= 0) return { start: at, end: at + low.length, how: "case" };
  if (low.length > 120) {
    const head = low.slice(0, 80);
    at = lower.indexOf(head);
    if (at >= 0) return { start: at, end: at + head.length, how: "start" };
    const tail = low.slice(-80);
    at = lower.indexOf(tail);
    if (at >= 0) return { start: at, end: at + tail.length, how: "end" };
  }
  return null;
}
