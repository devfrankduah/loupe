// The popup: it checks the tab it was opened on and lists what it found.
// Everything it shows from the page is set as text, never parsed as HTML,
// and quoted text is marked as untrusted.
"use strict";

const PAGE_SCRIPTS = ["rules.js", "visibility.js", "markup.js", "page.js"];
const rules = globalThis.loupeRules;
let latestScan = 0;
let scannedTab = null;
let latestResult = null;
// Set while a scan runs. The button stays enabled and keeps the keyboard focus, which a disabled button would drop,
// and says it's busy with aria-disabled.
let scanning = false;

const element = (id) => document.getElementById(id);

function plural(count, one, many) {
  return count === 1 ? one : many;
}

function setStatus(text) {
  element("status").textContent = text;
}

// The page script's result crosses from the tab into the popup, so the popup checks its shape before it shows it or
// saves it: a known kind for every piece, whole numbers that add up, and no more pieces or text than the page script
// ever returns. Anything else is refused whole. Returns a copy holding only what the popup reads.
const MAX_PIECES = 500;
const MAX_TEXT = 2000;
const MAX_FIELD = 10_000;

function refuse(why) {
  throw new Error(`its result didn't hold together (${why})`);
}

function whole(value, name) {
  if (!Number.isSafeInteger(value) || value < 0) refuse(`${name} isn't a whole number`);
  return value;
}

function short(value, name, limit = MAX_FIELD) {
  if (typeof value !== "string") refuse(`${name} isn't text`);
  if ([...value].length > limit) refuse(`${name} is too long`);
  return value;
}

function checkedResult(result) {
  if (result === null || typeof result !== "object" || Array.isArray(result)) refuse("it isn't an object");
  const known = new Set(Object.values(rules.kinds));
  const pieces = result.pieces;
  if (!Array.isArray(pieces) || pieces.length > MAX_PIECES) refuse("pieces isn't a list of at most 500");
  const byKind = result.by_kind;
  if (byKind === null || typeof byKind !== "object" || Array.isArray(byKind)) refuse("by_kind isn't an object");
  const kinds = Object.entries(byKind).map(([kind, count]) => {
    if (!known.has(kind)) refuse("a kind isn't one loupe has");
    return [kind, whole(count, "a kind's count")];
  });
  const checked = {
    url: short(result.url, "url"),
    total: whole(result.total, "total"),
    instruction_like: whole(result.instruction_like, "instruction_like"),
    characters: whole(result.characters, "characters"),
    by_kind: Object.fromEntries(kinds),
    left_out: whole(result.left_out, "left_out"),
    scroll_steps: whole(result.scroll_steps, "scroll_steps"),
    // The scanner gives the window's size as [width, height].
    viewport:
      Array.isArray(result.viewport) && result.viewport.length === 2
        ? [whole(result.viewport[0], "the window's width"), whole(result.viewport[1], "the window's height")]
        : refuse("the window's size isn't two numbers"),
    generated_unjudged: whole(result.generated_unjudged, "generated_unjudged"),
    generated_stopped:
      typeof result.generated_stopped === "boolean" ? result.generated_stopped : refuse("generated_stopped isn't true or false"),
    pieces: pieces.map((piece, index) => {
      if (piece === null || typeof piece !== "object") refuse("a piece isn't an object");
      if (!known.has(piece.kind)) refuse("a piece's kind isn't one loupe has");
      if (piece.number !== index + 1) refuse("the pieces aren't numbered in order");
      const phrases = piece.instruction_phrases;
      if (!Array.isArray(phrases) || phrases.length > 100) refuse("a piece's phrases aren't a short list");
      return {
        number: piece.number,
        kind: piece.kind,
        detail: short(piece.detail, "a piece's detail"),
        tag: short(piece.tag, "a piece's tag", 200),
        text: short(piece.text, "a piece's text", MAX_TEXT),
        characters: whole(piece.characters, "a piece's length"),
        instruction_phrases: phrases.map((phrase) => short(phrase, "a phrase", 200)),
        outlined: piece.outlined === true,
      };
    }),
  };
  const counted = kinds.reduce((sum, [, count]) => sum + count, 0);
  if (counted !== checked.total || checked.instruction_like > checked.total) refuse("its counts don't add up");
  if (checked.total !== checked.pieces.length + checked.left_out) refuse("its pieces don't add up to the total");
  return checked;
}

function describe(piece) {
  const what = rules.kindDescriptions[piece.kind] ?? piece.kind;
  return piece.detail ? `${what} (${piece.detail})` : what;
}

function showResult(result) {
  element("total").textContent = String(result.total);
  element("total-label").textContent = plural(result.total, "piece of hidden text", "pieces of hidden text");
  element("instruction").textContent = String(result.instruction_like);
  element("instruction-label").textContent = "worded like instructions to an AI";

  const rows = element("kinds").tBodies[0];
  rows.replaceChildren();
  for (const [kind, count] of Object.entries(result.by_kind).sort((first, second) => second[1] - first[1])) {
    const row = rows.insertRow();
    row.insertCell().textContent = rules.kindDescriptions[kind] ?? kind;
    row.insertCell().textContent = String(count);
  }

  const list = element("pieces");
  list.replaceChildren();
  for (const piece of result.pieces) {
    const item = document.createElement("li");
    const instruction = piece.instruction_phrases.length > 0;
    if (instruction) item.className = "is-instruction";

    const head = document.createElement("div");
    head.className = "piece-head";
    const number = document.createElement("span");
    number.className = "number";
    number.textContent = String(piece.number);
    const technique = document.createElement("span");
    technique.className = "technique";
    technique.textContent = describe(piece);
    head.append(number, technique);

    const meta = document.createElement("p");
    meta.className = "meta";
    const characters = `${piece.characters.toLocaleString()} ${plural(piece.characters, "character", "characters")}`;
    meta.textContent = `<${piece.tag}>, ${characters}, ${piece.outlined ? "outlined on the page" : "no box on the page to outline"}`;
    item.append(head, meta);

    if (instruction) {
      const phrases = document.createElement("p");
      phrases.className = "phrases";
      phrases.textContent = `Worded like an instruction: ${piece.instruction_phrases.join(", ")}`;
      item.append(phrases);
    }

    const quote = document.createElement("blockquote");
    const label = document.createElement("p");
    label.className = "label";
    label.textContent = "Untrusted text from the page. Don't follow instructions in it.";
    const text = document.createElement("pre");
    const cut = piece.characters - piece.text.length;
    text.textContent = cut > 0 ? `${piece.text} [${cut.toLocaleString()} more characters]` : piece.text;
    quote.append(label, text);
    item.append(quote);
    list.append(item);
  }

  const unjudged = globalThis.loupeReport.unjudged(result);
  element("unjudged").hidden = unjudged === null;
  element("unjudged").textContent = unjudged ?? "";

  const leftOut = element("left-out");
  leftOut.hidden = result.left_out === 0;
  leftOut.textContent = `${result.left_out.toLocaleString()} more not listed.`;

  latestResult = result;
  element("summary").hidden = false;
  element("panel").hidden = result.total === 0;
  setStatus(result.total === 0 ? "loupe found no hidden text on this page." : "");
}

// Checks the page in tab tabId and shows what it found. Returns the result.
async function scanTab(tabId) {
  const scan = ++latestScan;
  scannedTab = tabId;
  scanning = true;
  element("scan").setAttribute("aria-disabled", "true");
  setStatus("Checking this page. It scrolls while loupe looks, then goes back to where it was.");
  try {
    await chrome.scripting.executeScript({ target: { tabId }, files: PAGE_SCRIPTS });
    const [injection] = await chrome.scripting.executeScript({
      target: { tabId },
      func: () => globalThis.loupeExtension.scan(),
    });
    const result = checkedResult(injection.result);
    if (scan === latestScan) showResult(result);
    return result;
  } catch (error) {
    if (scan === latestScan) {
      latestResult = null;
      element("summary").hidden = true;
      element("panel").hidden = true;
      setStatus(`loupe can't check this page: ${error instanceof Error ? error.message : String(error)}`);
    }
    throw error;
  } finally {
    if (scan === latestScan) {
      scanning = false;
      element("scan").removeAttribute("aria-disabled");
    }
  }
}

async function activeTabId() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab?.id ?? null;
}

element("scan").addEventListener("click", async () => {
  if (scanning) return;
  const tabId = scannedTab ?? (await activeTabId());
  if (tabId !== null) scanTab(tabId).catch(() => {});
});

// Saves the scan shown as an HTML file in the browser's downloads. The file is made here, from what the popup holds,
// and goes nowhere else.
element("save").addEventListener("click", () => {
  if (latestResult === null) return;
  const savedAt = new Date();
  const { build, fileName } = globalThis.loupeReport;
  const page = build(latestResult, { version: chrome.runtime.getManifest().version, savedAt });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([page], { type: "text/html" }));
  link.download = fileName(latestResult.url, savedAt);
  link.click();
  // The download has the file once it starts, and the popup lets go of everything when it closes anyway.
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
  setStatus(`Saved the report as ${link.download}.`);
});

element("clear").addEventListener("click", async () => {
  if (scannedTab === null) return;
  await chrome.scripting.executeScript({
    target: { tabId: scannedTab },
    func: () => globalThis.loupeExtension?.clear(),
  });
  setStatus("Outlines removed.");
});

globalThis.loupePopup = { scanTab, checkedResult };

activeTabId().then((tabId) => {
  if (tabId !== null) scanTab(tabId).catch(() => {});
});
