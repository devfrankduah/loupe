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
    if (scan === latestScan) showResult(injection.result);
    return injection.result;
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

globalThis.loupePopup = { scanTab };

activeTabId().then((tabId) => {
  if (tabId !== null) scanTab(tabId).catch(() => {});
});
