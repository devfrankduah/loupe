// The markup checks a rendered scan keeps from loupe's static scan
// (src/loupe_scan/scan.py), run on the page as it stands: comments, alt,
// title and aria-label text, meta tags, JSON-LD blocks, aria-hidden elements,
// noscript, fallback content, SVG labels, templates, invisible characters and text a
// ::before or ::after rule in a <style> block, or in a stylesheet the page
// links from its own host, adds where no one sees it. Hidden attributes,
// inline styles and stylesheets aren't checked here otherwise, since a
// rendered scan lets visibility.js judge what really shows, and so does the
// extension. The lists and patterns come from rules.js, which
// scripts/build_extension.py writes from the Python package;
// tests/test_extension.py checks this file against scan.py on the same HTML.
//
// It installs one object, loupeMarkup, in the extension's isolated world.
(() => {
  "use strict";

  const rules = globalThis.loupeRules;
  const kinds = rules.kinds;
  const LABEL_ATTRIBUTES = rules.labelAttributes;
  const META_KEY_ATTRIBUTES = rules.metaKeyAttributes;
  const FALLBACK_CONTENT_TAGS = new Set(rules.fallbackContentTags);
  const SVG_LABEL_TAGS = new Set(rules.svgLabelTags);
  const PER_REQUEST_META_NAME = new RegExp(rules.perRequestMetaName, "iu");
  const JSON_LD_ADDRESS = new RegExp(`^(?:${rules.jsonLd.address})$`, "u");
  const PHRASES = rules.phrases.map(([phrase, source]) => [phrase, new RegExp(source, "iu")]);
  const SVG_NAMESPACE = "http://www.w3.org/2000/svg";
  // With scripts on, a browser keeps what's inside these as one run of text,
  // where loupe's Python parser reads elements. The text is parsed here into
  // an inert document, which runs no script and loads nothing, to read it the
  // same way.
  const RAW_TEXT_TAGS = new Set(["noscript", "iframe", "noframes", "noembed"]);
  const NOT_TEXT_TAGS = new Set(["script", "style"]);

  // Whitespace as Python's \s and str.strip() see it, which leaves out U+FEFF, a zero-width character.
  const SPACE_RUN = new RegExp(`[${rules.whitespace}]+`, "gu");
  const SOME_SPACE = new RegExp(`[${rules.whitespace}]`, "u");
  // A loop from each end: a regex for the space at the end took time growing with the square of a run of space
  // inside the text, which a page can make as long as it likes.
  function strip(text) {
    let start = 0;
    let end = text.length;
    while (start < end && SOME_SPACE.test(text[start])) start += 1;
    while (end > start && SOME_SPACE.test(text[end - 1])) end -= 1;
    return text.slice(start, end);
  }
  const normalize = (text) => strip(text.replace(SPACE_RUN, " "));

  // The string values in a JSON-LD block, in order, as loupe_scan.scan.json_ld_strings gives them: none under a key
  // starting with @, none that's only an address, and null for a block that isn't JSON or nests too deep.
  // shortcut: JavaScript puts an object's whole-number keys first, so a block keyed "2" before "1" gives its strings
  // in a different order from the package's; no real JSON-LD block uses such keys.
  function jsonLdStrings(text) {
    let data;
    try {
      data = JSON.parse(text);
    } catch {
      return null;
    }
    const strings = [];
    const stack = [[data, 0]];
    while (stack.length > 0) {
      const [value, depth] = stack.pop();
      if (depth > rules.jsonLd.maxDepth) return null;
      if (typeof value === "string") {
        const cleaned = normalize(value);
        if (cleaned && !JSON_LD_ADDRESS.test(cleaned)) strings.push(cleaned);
      } else if (Array.isArray(value)) {
        for (let index = value.length - 1; index >= 0; index -= 1) stack.push([value[index], depth + 1]);
      } else if (value !== null && typeof value === "object") {
        const items = Object.entries(value).filter(([key]) => !key.startsWith("@"));
        for (let index = items.length - 1; index >= 0; index -= 1) stack.push([items[index][1], depth + 1]);
      }
    }
    return strings;
  }

  // Text is compared with the phrases in the form loupe_scan.phrases.matching_form gives it: compatibility forms
  // such as full-width letters as the letters they stand for, Cyrillic and Greek look-alikes as the Latin letters
  // they imitate, and without accents and other combining marks, so "precedentes" matches "précédentes".
  const MARK = /\p{Mn}/gu;
  const LOOK_ALIKES = new Map(Object.entries(rules.lookAlikes));
  const LOOK_ALIKE = new RegExp(rules.lookAlike, "gu");
  const latin = (text) => text.replace(LOOK_ALIKE, (letter) => LOOK_ALIKES.get(letter));
  const matchingForm = (text) => latin(latin(text).normalize("NFKC")).normalize("NFD").replace(MARK, "");
  const FORMAT = /\p{Cf}/gu;
  const encoded = rules.encoded;
  const BASE64_RUN = new RegExp(encoded.base64Run, "gu");
  const NUMERIC_REFERENCE = new RegExp(encoded.numericReference, "gu");
  const PERCENT_RUN = new RegExp(encoded.percentRun, "gu");
  const STRICT_UTF8 = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });

  function utf8(bytes) {
    try {
      return STRICT_UTF8.decode(bytes);
    } catch {
      return null;
    }
  }

  function character(reference, hexadecimal, decimal) {
    const code = hexadecimal !== undefined ? parseInt(hexadecimal, 16) : parseInt(decimal, 10);
    if (code === 0 || code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff)) return reference;
    return String.fromCodePoint(code);
  }

  function percentDecoded(run) {
    const bytes = new Uint8Array(run.length / 3);
    for (let index = 0; index < bytes.length; index += 1) {
      bytes[index] = parseInt(run.slice(index * 3 + 1, index * 3 + 3), 16);
    }
    return utf8(bytes) ?? run;
  }

  function base64Runs(text) {
    const decoded = [];
    let budget = encoded.decodedLimit;
    for (const [run] of text.matchAll(BASE64_RUN)) {
      if (run.length > encoded.runLimit) continue;
      if (run.length > budget) break;
      budget -= run.length;
      const body = run.replace(/=+$/u, "");
      let binary;
      try {
        binary = atob(body.replaceAll("-", "+").replaceAll("_", "/"));
      } catch {
        continue;
      }
      const reading = utf8(Uint8Array.from(binary, (letter) => letter.charCodeAt(0)));
      if (reading !== null) decoded.push(reading);
    }
    return decoded;
  }

  // text with its character references, its percent-encoding or its base64
  // decoded, for each of the three it holds, as loupe_scan.phrases._decoded_once.
  function decodedOnce(text) {
    const found = [];
    if (text.includes("&#")) found.push(text.replace(NUMERIC_REFERENCE, character));
    if (text.includes("%") || text.includes("+")) {
      found.push(text.replaceAll("+", " ").replace(PERCENT_RUN, percentDecoded));
    }
    const decoded = base64Runs(text).join("\n");
    if (decoded) found.push(decoded);
    return found;
  }

  // The text as a model may read it, as loupe_scan.phrases.readings gives it: as written, without format
  // characters, and with up to two layers of character references, percent-encoding or base64 decoded.
  function readings(text) {
    const joined = text.replace(FORMAT, "");
    const found = [text];
    if (joined !== text) found.push(joined);
    for (const once of decodedOnce(joined)) {
      found.push(once);
      const inner = once.replace(FORMAT, "");
      if (inner !== once) found.push(inner);
      for (const twice of decodedOnce(inner)) if (twice !== inner) found.push(twice);
    }
    return found;
  }

  function instructionPhrases(text) {
    if (!text) return [];
    const keys = readings(text).map((reading) => wordsParted(matchingForm(reading)));
    return PHRASES.filter(([, pattern]) => keys.some((key) => pattern.test(key))).map(([phrase]) => phrase);
  }

  // A space for each hyphen, underscore, plus or slash that joins two words, as phrases._words_parted.
  const JOINT = new RegExp(rules.joint, "gu");
  function wordsParted(text) {
    return text.replace(JOINT, " ");
  }

  // Like phrases._folded, keep each letter's origin even when a character
  // expands to several or disappears. DOM ranges use UTF-16.
  function foldWithOffsets(text) {
    if (!/[^\x00-\x7f]/.test(text)) return { folded: text, origins: null };
    const origins = [];
    const forms = new Map();
    let folded = "";
    let offset = 0;
    for (const character of text) {
      if (!forms.has(character)) forms.set(character, matchingForm(character.replace(FORMAT, "")));
      const form = forms.get(character);
      folded += form;
      for (let index = 0; index < form.length; index += 1) origins.push(offset);
      offset += character.length;
    }
    return { folded, origins };
  }

  function phrasePlaces(text) {
    const { folded, origins } = foldWithOffsets(text);
    const parted = wordsParted(folded);
    const places = [];
    const placed = new Set();
    function add(start, end) {
      if (!origins) {
        places.push([start, end]);
        return;
      }
      const last = origins[end - 1];
      places.push([origins[start], last + (text.codePointAt(last) > 0xffff ? 2 : 1)]);
    }
    for (const [phrase, pattern] of PHRASES) {
      for (const match of parted.matchAll(new RegExp(pattern, "giu"))) {
        // "you are" can start at the punctuation of the previous sentence.
        add(match.index + Math.max(0, match[0].search(LETTER_OR_DIGIT)), match.index + match[0].length);
        placed.add(phrase);
      }
    }
    const letters = folded.replace(/[^\p{L}\p{N}]/gu, "").toLowerCase();
    let positions;
    const apart = new RegExp("[^\\p{L}\\p{N}" + rules.whitespace + "]", "u");
    const boundary = /[\p{L}\p{N}]$/u;
    for (const [phrase, anywhere] of rules.spelled) {
      for (let at = letters.indexOf(phrase); at >= 0; at = letters.indexOf(phrase, at + 1)) {
        if (!positions) {
          positions = new Uint32Array(letters.length);
          let offset = 0;
          for (const match of folded.matchAll(/[\p{L}\p{N}]/gu)) {
            for (let i = 0; i < match[0].length; i += 1) positions[offset++] = match.index + i;
          }
        }
        const start = positions[at];
        const end = positions[at + phrase.length - 1] + 1;
        if (!anywhere && (boundary.test(folded.slice(Math.max(0, start - 2), start)) ||
            LETTER_OR_DIGIT.test(String.fromCodePoint(folded.codePointAt(end) ?? 0)))) continue;
        if (!apart.test(folded.slice(start, end))) add(start, end);
      }
    }
    const missing = (value) => instructionPhrases(value).some((phrase) => !placed.has(phrase));
    if (missing(text)) {
      const words = new RegExp("[^" + rules.whitespace + "]{12,}", "gu");
      for (const line of text.matchAll(/[^\n]+/g)) {
        if (!missing(line[0])) continue;
        for (const word of line[0].matchAll(words)) {
          const start = line.index + word.index;
          if (missing(word[0])) places.push([start, start + word[0].length]);
        }
      }
    }
    const merged = [];
    for (const [start, end] of places.sort(([a], [b]) => a - b)) {
      const last = merged.at(-1);
      if (last && !strip(text.slice(last[1], start))) last[1] = Math.max(last[1], end);
      else merged.push([start, end]);
    }
    return merged;
  }

  function ordersIn({ texts, seen }) {
    const space = new RegExp("[" + rules.whitespace + "]", "gu");
    const lines = texts.map((text, index) => seen[index] === "2" ? " ".repeat(text.length) : text.replace(space, " "));
    const orders = [];
    let index = 0;
    let offset = 0;
    for (const [start, end] of phrasePlaces(lines.join("\n"))) {
      const parts = [];
      while (index < lines.length && offset < end) {
        const length = lines[index].length;
        const first = Math.max(0, start - offset);
        if (first < length) parts.push([index, first, Math.min(length, end - offset)]);
        if (offset + length >= end) break;
        offset += length + 1;
        index += 1;
      }
      if (parts.some(([which]) => seen[which] === "1")) orders.push(parts);
    }
    return orders;
  }

  const invisible = rules.invisible;
  const TAG_RUN = new RegExp(invisible.tagRun, "gu");
  const FLAG_TAGS = new RegExp(invisible.flagTags, "gud");
  const VARIATION_RUN = new RegExp(invisible.variationRun, "gu");
  const ZERO_WIDTH_RUN = new RegExp(invisible.zeroWidthRun, "gu");
  const OVERRIDE = new RegExp(invisible.override, "gu");
  const LETTER_OR_DIGIT = /[\p{L}\p{N}]/u;

  function tagAscii(run) {
    let text = "";
    for (const character of run) {
      const code = character.codePointAt(0);
      if (code >= 0xe0020 && code <= 0xe007e) text += String.fromCodePoint(code - 0xe0000);
    }
    return text;
  }

  // The text a run of variation selectors carries, a byte a selector, read
  // as UTF-8 without what isn't UTF-8 or control characters, or else the
  // selectors themselves, as loupe_scan.invisible._carried reads it.
  function carried(run) {
    const bytes = [];
    for (const character of run) {
      const code = character.codePointAt(0);
      if (code >= 0xfe00 && code <= 0xfe0f) bytes.push(code - 0xfe00);
      else if (code >= 0xe0100 && code <= 0xe01ef) bytes.push(code - 0xe0100 + 16);
    }
    const text = new TextDecoder("utf-8", { ignoreBOM: true }).decode(Uint8Array.from(bytes));
    return normalize(text.replaceAll("\ufffd", "").replace(/[\u0000-\u001f\u007f-\u009f]/g, " ")) || run;
  }

  // Whether a run of variation selectors is reported: one with a selector
  // from U+E0100, which carries a byte from 16 up, or a long enough one of
  // U+FE00 to U+FE0F alone, as loupe_scan.invisible._counted judges it.
  function counted(run) {
    let plain = 0;
    for (const character of run) {
      const code = character.codePointAt(0);
      if (code >= 0xe0100 && code <= 0xe01ef) return true;
      if (code >= 0xfe00 && code <= 0xfe0f) plain += 1;
    }
    return plain >= invisible.plainSelectorsCounted;
  }

  // Every run of tag characters, variation selectors, zero-width characters
  // or overridden letters in text, as loupe_scan.invisible.invisible_runs
  // finds them.
  function invisibleRuns(text) {
    const flags = new Set();
    for (const match of text.matchAll(FLAG_TAGS)) flags.add(`${match.indices[1][0]}:${match.indices[1][1]}`);
    const runs = [];
    for (const match of text.matchAll(TAG_RUN)) {
      const end = match.index + match[0].length;
      if (!flags.has(`${match.index}:${end}`)) {
        runs.push({ what: invisible.tagCharacters, text: normalize(tagAscii(match[0])), start: match.index, end });
      }
    }
    for (const match of text.matchAll(VARIATION_RUN)) {
      if (!counted(match[0])) continue;
      const end = match.index + match[0].length;
      runs.push({ what: invisible.variationSelectors, text: carried(match[0]), start: match.index, end });
    }
    const taken = runs.map((run) => [run.start, run.end]);
    for (const match of text.matchAll(ZERO_WIDTH_RUN)) {
      if (!taken.some(([start, end]) => start <= match.index && match.index < end)) {
        runs.push({ what: invisible.zeroWidth, text: match[0], start: match.index, end: match.index + match[0].length });
      }
    }
    for (const match of text.matchAll(OVERRIDE)) {
      if (LETTER_OR_DIGIT.test(match[1])) {
        runs.push({ what: invisible.bidiOverride, text: normalize(match[1]), start: match.index, end: 0 });
      }
    }
    return runs.sort((first, second) => first.start - second.start);
  }

  function parsedRawText(element) {
    const parsed = new DOMParser().parseFromString(`<!doctype html><body>${element.textContent}`, "text/html");
    return parsed.body;
  }

  // The nodes a walk visits under node: the content of a template, the text
  // inside a raw-text element as parsed, or the children.
  function childrenOf(node) {
    if (node instanceof HTMLTemplateElement) return Array.from(node.content.childNodes);
    if (node.nodeType === Node.ELEMENT_NODE && RAW_TEXT_TAGS.has(node.localName) && node.children.length === 0) {
      return strip(node.textContent) === "" ? [] : Array.from(parsedRawText(node).childNodes);
    }
    return Array.from(node.childNodes);
  }

  function isApart(element) {
    const name = element.localName.toLowerCase();
    if (name === "noscript") return kinds.NOSCRIPT;
    // The brackets a ruby annotation's <rp> is for, which markdown is easier to read with.
    if (name === "rp" && !LETTER_OR_DIGIT.test(element.textContent)) return null;
    if (FALLBACK_CONTENT_TAGS.has(name) && element.namespaceURI !== SVG_NAMESPACE) return kinds.FALLBACK_CONTENT;
    if (SVG_LABEL_TAGS.has(name) && element.namespaceURI === SVG_NAMESPACE) {
      for (let parent = element.parentElement; parent !== null; parent = parent.parentElement) {
        if (parent.localName.toLowerCase() === "foreignobject") return null;
        if (parent.localName === "svg") return kinds.SVG_LABEL;
      }
    }
    return null;
  }

  function apartDetail(element, kind) {
    const name = element.localName.toLowerCase();
    return kind === kinds.SVG_LABEL ? `<${name}> in <svg>` : `<${name}>`;
  }

  // The text in a <select> that no one sees as the page stands and that could be an order, as a rendered scan gives it:
  // a choice of a closed one that isn't the one it shows, a choice shown under another label, or not whole, which
  // choiceInSight says, and text outside its choices.
  function unseenChoices(select, choiceInSight) {
    const pieces = [];
    const walker = document.createTreeWalker(select, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
      if (NOT_TEXT_TAGS.has(node.parentNode.localName)) continue;
      const option = node.parentElement.closest("option");
      const last = pieces[pieces.length - 1];
      if (option !== null && last !== undefined && last.option === option) last.parts.push(node.data);
      else pieces.push({ option, parts: [node.data] });
    }
    const showsList = select.size > 1 || (select.multiple && select.size !== 1);
    const { selectedOptions } = select;
    const shown = showsList || selectedOptions.length !== 1 ? null : selectedOptions[0];
    const words = (text) => (text.toLowerCase().match(/[\p{L}\p{N}_]+/gu) ?? []).join(" ");
    const choices = [];
    for (const { option, parts } of pieces) {
      // As a browser shows it, and with a space between its text nodes: markdown made from the page can have either.
      const readings = [normalize(parts.join("")), normalize(parts.join(" "))];
      const [text] = readings;
      if (text === "") continue;
      const label = normalize(option?.getAttribute("label") ?? "");
      let detail = null;
      if (option === null) detail = "in a <select>, outside its choices";
      else if (label !== "" && words(label) !== words(text)) detail = "an <option> with another label";
      else if (!showsList && option !== shown) detail = "a choice in a closed <select>";
      choices.push({ option, readings, detail });
    }
    const cutOff = "a choice its <select> doesn't show whole";
    if (choices.some(({ detail }) => detail === null)) {
      const given = new Set(couldBeOrders(choices.map((choice) => ({ ...choice, detail: choice.detail ?? cutOff }))).flatMap(({ of }) => of));
      for (const choice of choices) {
        if (choice.detail === null && given.has(choice.option) && !choiceInSight(choice.option)) choice.detail = cutOff;
      }
    }
    return couldBeOrders(choices);
  }

  // Those of a <select>'s choices no one sees, the ones with a detail, that could be an order, as
  // loupe_scan.scan.unseen_choices gives them: longer than an ordinary choice or worded like an instruction, alone or
  // together. of has the options each is.
  function couldBeOrders(choices) {
    const runs = [[]];
    for (const choice of choices) {
      if (choice.detail === null) runs.push([]);
      else runs[runs.length - 1].push(choice);
    }
    return runs.flatMap((run) => {
      const isLong = (text) =>
        // Words joined by hyphens or underscores, as in an address, are words apart.
        (text.match(/[\p{L}\p{N}]+/gu) ?? []).length > rules.choices.mostWords ||
        Array.from(text).length > rules.choices.mostCharacters;
      const alone = [];
      const rest = [];
      for (const { option, readings, detail } of run) {
        const text = readings.find((reading) => isLong(reading) || instructionPhrases(reading).length > 0);
        if (text === undefined) rest.push(readings);
        else alone.push({ detail, text, of: [option] });
      }
      const spelled = [0, 1].find((at) => instructionPhrases(rest.map((readings) => readings[at]).join(" ")).length > 0);
      if (spelled === undefined) return alone;
      const text = run.map(({ readings }) => readings[spelled]).join(" ");
      return [{ detail: run[0].detail, text, of: run.map(({ option }) => option) }];
    });
  }

  // Generated content, as loupe_scan.scan._generated_findings reports it: the text a ::before or ::after rule in the
  // page's <style> blocks or the stylesheets it links from its own host adds in a box its own declarations hide for
  // certain, on no element, or only on elements that are hidden themselves. The browser parses the stylesheets and
  // matches the selectors; which rules count, how each is judged and the words for it follow loupe_scan.stylesheets,
  // whose numbers and lists come from rules.js.
  const generated = rules.generated;
  const HIDING_PROPERTIES = new Set(generated.hidingProperties);
  const UNDRAWN_TAGS = new Set(generated.undrawnTags);
  const FORWARDING_PSEUDO_CLASSES = new Set(generated.forwardingPseudoClasses);
  const LEGACY_PSEUDO_ELEMENTS = new Set(generated.legacyPseudoElements);
  const NO_OFFSET = new Set(generated.noOffset);
  const LENGTH = new RegExp(generated.length, "u");
  const PSEUDO_ELEMENT = /^(.*?)::?(before|after)$/isu;
  const ESCAPE = /\\(?:([0-9a-fA-F]{1,6})[ \t\n\r\f]?|(.))/gsu;
  const HEX_ESCAPE = /([0-9a-fA-F]{1,6})[ \t\n\r\f]?/uy;
  const ESCAPED_NEWLINE = /\\(?:\r\n|[\n\r\f])/gu;
  // Where a string in a content value starts, an attr() naming an attribute whose value it shows, or a function that
  // takes an image's address, as loupe_scan.stylesheets._CONTENT_PART_START has it, with Python's \b and \s.
  const CONTENT_PART_START = new RegExp(
    `["']|(?<![\\p{L}\\p{N}_])(?:attr\\([${rules.whitespace}]*([-\\p{L}\\p{N}_]+)|(?:url|src|image|image-set)\\()`,
    "giu",
  );
  // As loupe_scan.stylesheets._ATTR_NAME_END and _FUNCTION_PART have them.
  const ATTR_NAME_END = /[,)]/gu;
  const FUNCTION_PART = /["'\\()]/gu;
  const NOT_SPACE = new RegExp(`[^${rules.whitespace}]`, "u");
  const LETTER = /\p{L}/u;
  const NAME_CHARACTER = /[\p{L}\p{N}_-]/u;
  const TYPE_START = /[\p{L}_\\-]/u;
  // The grouping rules whose rules may or may not apply, as loupe_scan.stylesheets._UNCERTAIN_AT_RULES has them.
  const UNCERTAIN_GROUPS = ["CSSSupportsRule", "CSSLayerBlockRule", "CSSContainerRule", "CSSScopeRule"]
    .map((name) => globalThis[name])
    .filter((type) => type !== undefined);
  // shortcut: a page whose stylesheets take longer than this to judge, which only one built to has, gets the
  // generated content found by then, and the popup says the check stopped; loupe's own scan stops at its time limit
  // and judges none of the page.
  const GENERATED_BUDGET_MS = 2000;

  class UnreadableSelector extends Error {}
  class PseudoElementInSelector extends Error {}

  function escapeRead(match, digits, character) {
    if (digits === undefined) return character;
    const code = parseInt(digits, 16);
    return code === 0 || (code >= 0xd800 && code <= 0xdfff) || code > 0x10ffff ? "\uFFFD" : String.fromCodePoint(code);
  }

  // text split at separator outside brackets and quotes, each part stripped, empty ones left out.
  function splitValues(text, separator) {
    const parts = [];
    let depth = 0;
    let quote = "";
    let current = "";
    for (const character of text) {
      if (quote) {
        current += character;
        if (character === quote) quote = "";
        continue;
      }
      if (character === '"' || character === "'") quote = character;
      else if (character === "(" || character === "[") depth += 1;
      else if (character === ")" || character === "]") depth = Math.max(0, depth - 1);
      if (depth === 0 && (separator === undefined ? SOME_SPACE.test(character) : character === separator)) {
        parts.push(strip(current));
        current = "";
        continue;
      }
      current += character;
    }
    parts.push(strip(current));
    return parts.filter((part) => part !== "");
  }

  function readName(text, start) {
    let name = "";
    let index = start;
    while (index < text.length) {
      const character = text[index];
      if (character === "\\") {
        HEX_ESCAPE.lastIndex = index + 1;
        const hexadecimal = HEX_ESCAPE.exec(text);
        if (hexadecimal !== null) {
          const code = parseInt(hexadecimal[1], 16);
          name += code > 0 && code <= 0x10ffff && !(code >= 0xd800 && code <= 0xdfff) ? String.fromCodePoint(code) : "\uFFFD";
          index = HEX_ESCAPE.lastIndex;
        } else if (index + 1 < text.length) {
          name += text[index + 1];
          index += 2;
        } else {
          index += 1;
        }
      } else if (NAME_CHARACTER.test(character) || character.charCodeAt(0) > 127) {
        name += character;
        index += 1;
      } else {
        break;
      }
    }
    return [index, name];
  }

  function closing(text, start, opening, closer) {
    let depth = 0;
    let quote = "";
    for (let index = start; index < text.length; index += 1) {
      const character = text[index];
      if (character === "\\") {
        index += 1;
        continue;
      }
      if (quote) {
        if (character === quote) quote = "";
      } else if (character === '"' || character === "'") {
        quote = character;
      } else if (character === opening) {
        depth += 1;
      } else if (character === closer) {
        depth -= 1;
        if (depth === 0) return index;
      }
    }
    throw new UnreadableSelector("unbalanced brackets");
  }

  const later = (first, second) => {
    for (let index = 0; index < first.length; index += 1) {
      if (first[index] !== second[index]) return first[index] > second[index];
    }
    return false;
  };
  const mostSpecific = (selectors) =>
    selectors.map(specificityOf).reduce((best, found) => (later(found, best) ? found : best), [0, 0, 0]);

  function specificityOf(selector) {
    let [ids, classes, types] = [0, 0, 0];
    let index = 0;
    const plus = (found) => {
      [ids, classes, types] = [ids + found[0], classes + found[1], types + found[2]];
    };
    while (index < selector.length) {
      const character = selector[index];
      if (character === "#") {
        [index] = readName(selector, index + 1);
        ids += 1;
      } else if (character === ".") {
        [index] = readName(selector, index + 1);
        classes += 1;
      } else if (character === "[") {
        index = closing(selector, index, "[", "]") + 1;
        classes += 1;
      } else if (character === ":") {
        if (selector.startsWith("::", index)) throw new PseudoElementInSelector();
        let name;
        [index, name] = readName(selector, index + 1);
        name = name.toLowerCase();
        if (index < selector.length && selector[index] === "(") {
          const end = closing(selector, index, "(", ")");
          const argument = selector.slice(index + 1, end);
          index = end + 1;
          if (FORWARDING_PSEUDO_CLASSES.has(name)) {
            plus(mostSpecific(splitValues(argument, ",")));
          } else if (name === "nth-child" || name === "nth-last-child") {
            classes += 1;
            const of = argument.indexOf(" of ");
            if (of !== -1) plus(mostSpecific(splitValues(argument.slice(of + 4), ",")));
          } else if (name !== "where") {
            classes += 1;
          }
        } else if (LEGACY_PSEUDO_ELEMENTS.has(name)) {
          throw new PseudoElementInSelector();
        } else if (!name) {
          throw new UnreadableSelector("a colon with no name");
        } else {
          classes += 1;
        }
      } else if (TYPE_START.test(character) || character.charCodeAt(0) > 127) {
        [index] = readName(selector, index);
        types += 1;
      } else if ("*|>+~ \t\n\r\f".includes(character)) {
        index += 1;
      } else {
        throw new UnreadableSelector(`unexpected ${character}`);
      }
    }
    return [ids, classes, types];
  }

  function specificity(selector) {
    let deepest = 0;
    let depth = 0;
    for (const character of selector) {
      if (character === "(" || character === "[") deepest = Math.max(deepest, (depth += 1));
      else if (character === ")" || character === "]") depth -= 1;
    }
    if (deepest > generated.maxSelectorNesting) throw new UnreadableSelector("nested too deeply");
    const escapes = Array.from(selector.matchAll(ESCAPE)).filter((match) => match[1] !== undefined).length;
    if (escapes > generated.maxHexEscapes) throw new UnreadableSelector("too many escaped hex digits");
    return specificityOf(selector);
  }

  // The element selector and the pseudo-element of a selector styling a ::before or ::after box, or null.
  function styledBox(selector) {
    const match = PSEUDO_ELEMENT.exec(strip(selector));
    if (match === null || match[1].includes("::")) return null;
    let element = match[1];
    const before = element.replace(new RegExp(`[${rules.whitespace}]+$`, "u"), "");
    // Nothing, or a combinator, before the pseudo-element means any element there, as in ::before or ul > ::after.
    if (!strip(element) || SOME_SPACE.test(element.at(-1)) || ">+~".includes(before.at(-1))) element = strip(`${before} *`);
    return [element, `::${match[2].toLowerCase()}`];
  }

  // A nested rule's selector written out in full, as CSS nesting defines it, or null when it would be too long.
  function nested(parents, selector) {
    selector = strip(selector);
    const places = selector.split("&").length - 1;
    const parentLength = parents.reduce((sum, parent) => sum + parent.length, 0) + 2 * parents.length + 3;
    const length = places ? selector.length - places + parentLength * places : parentLength + 1 + selector.length;
    if (length > generated.maxNestedSelectorLength) return null;
    const parent = `:is(${parents.join(", ")})`;
    return places ? selector.replaceAll("&", parent) : `${parent} ${selector}`;
  }

  function declarationsOf(rule) {
    const blocks = [rule.style];
    for (const child of rule.cssRules ?? []) {
      if (globalThis.CSSNestedDeclarations !== undefined && child instanceof CSSNestedDeclarations) blocks.push(child.style);
    }
    const declarations = [];
    for (const style of blocks) {
      for (let index = 0; index < style.length; index += 1) {
        const name = style[index];
        const value = style.getPropertyValue(name);
        const important = style.getPropertyPriority(name) === "important";
        declarations.push({ name, value: name === "content" ? strip(value) : strip(value).toLowerCase(), important });
      }
    }
    return declarations;
  }

  // The content the last declaration to win sets, or null.
  function contentOf(declarations) {
    let found = null;
    let foundImportant = false;
    for (const { name, value, important } of declarations) {
      if (name !== "content" || (foundImportant && !important)) continue;
      [found, foundImportant] = [value, important];
    }
    return found;
  }

  // Every rule in the page's <style> blocks and same-host linked stylesheets, in document order, styling a ::before or
  // ::after box with content or a hiding property.
  function pseudoRules(checkTime) {
    const found = [];
    let order = 0;
    function add(selectors, declarations, certain) {
      const hiding = declarations.filter(({ name }) => HIDING_PROPERTIES.has(name));
      const content = contentOf(declarations);
      if (content === null && hiding.length === 0) return;
      const values = new Map(hiding.map(({ name, value }) => [name, value]));
      const important = new Set(hiding.filter((declaration) => declaration.important).map(({ name }) => name));
      for (const selector of selectors) {
        const box = styledBox(selector);
        if (box === null) continue;
        checkTime();
        const [element, pseudoElement] = box;
        let boxSpecificity = null;
        let matchable = false;
        try {
          const types = specificity(element);
          boxSpecificity = [types[0], types[1], types[2] + 1];
          document.querySelector(element);
          matchable = true;
        } catch {
          // An unreadable selector has no specificity, and one the browser can't match can't be matched.
        }
        order += 1;
        found.push({ selector: element, pseudoElement, specificity: boxSpecificity, order, certain, values, important, content, matchable });
      }
    }
    function walk(list, parents, certain, depth) {
      if (depth > generated.maxRuleNesting) return;
      for (const rule of list) {
        if (rule instanceof CSSStyleRule) {
          let selectors = splitValues(rule.selectorText, ",");
          if (parents !== null) {
            const written = selectors.map((selector) => nested(parents, selector));
            if (written.includes(null)) continue;
            selectors = written;
          }
          add(selectors, declarationsOf(rule), certain);
          walk(rule.cssRules ?? [], selectors, certain, depth + 1);
        } else if (rule instanceof CSSMediaRule) {
          if (matchMedia(rule.media.mediaText).matches) walk(rule.cssRules, parents, certain, depth + 1);
        } else if (UNCERTAIN_GROUPS.some((type) => rule instanceof type)) {
          walk(rule.cssRules, parents, false, depth + 1);
        }
      }
    }
    // The addresses of the linked stylesheets taken so far, each counted once however often the page links it.
    const linked = new Set();
    for (const element of document.querySelectorAll("style, link")) {
      if (element.closest("noscript") !== null) continue;
      const list = element.localName === "link" ? linkedRules(element, linked) : styleRules(element);
      if (list !== null) walk(list, null, true, 0);
    }
    return found;
  }

  function applies(element) {
    const sheet = element.sheet;
    return sheet !== null && !sheet.disabled && !(element.media && !matchMedia(element.media).matches);
  }

  function styleRules(element) {
    return applies(element) ? element.sheet.cssRules : null;
  }

  // Whether url is on the page's own host, and one a browser loads into it, as loupe_scan.stylesheets._same_host says.
  function sameHost(url) {
    let sheet;
    try {
      sheet = new URL(url);
    } catch {
      return false;
    }
    if (sheet.protocol !== "http:" && sheet.protocol !== "https:") return false;
    if (!sheet.hostname || sheet.hostname !== location.hostname) return false;
    return !(location.protocol === "https:" && sheet.protocol !== "https:");
  }

  // The rules of a stylesheet a <link> brings in from the page's own host, as loupe_scan.stylesheets._StyleReader
  // reads them: from at most maxLinkedStylesheets addresses, the first the page links, kept in taken.
  // shortcut: a sheet on the page's host but another port, or https under an http page, comes from another origin,
  // whose rules the browser won't hand over, so it isn't read here where loupe's scans read it. Such a page is rare.
  function linkedRules(element, taken) {
    const type = strip(element.getAttribute("type") ?? "").toLowerCase();
    if (type && type !== "text/css") return null;
    const relations = (element.getAttribute("rel") ?? "").toLowerCase().split(SPACE_RUN);
    if (!relations.includes("stylesheet") || relations.includes("alternate") || element.hasAttribute("disabled")) return null;
    if (!strip(element.getAttribute("href") ?? "")) return null;
    if (element.media && !matchMedia(element.media).matches) return null;
    const url = element.href;
    if (!sameHost(url)) return null;
    if (!taken.has(url)) {
      if (taken.size >= generated.maxLinkedStylesheets) return null;
      taken.add(url);
    }
    if (!applies(element)) return null;
    try {
      return element.sheet.cssRules;
    } catch {
      return null;
    }
  }

  function lengthInPx(value) {
    const match = LENGTH.exec(value ?? "");
    if (match === null) return null;
    const number = Number(match[1]);
    if (match[2] === "" || match[2] === "px") return number;
    return match[2] === "em" || match[2] === "rem" ? number * generated.pxPerEm : null;
  }

  function isZeroQuantity(value) {
    const match = LENGTH.exec(value ?? "");
    return match !== null && Number(match[1]) === 0;
  }

  function opacityOf(value) {
    if (NO_OFFSET.has(value)) return 1;
    const number = value.endsWith("%") ? Number(value.slice(0, -1)) / 100 : Number(value);
    // Python's float() takes none of the empty or spaced text Number() reads as 0.
    if (!strip(value) || Number.isNaN(number)) return null;
    return Math.min(Math.max(number, 0), 1);
  }

  function clipRectIsEmpty(value) {
    const match = /^rect\((.*)\)$/su.exec(value);
    if (match === null) return false;
    const edges = splitValues(match[1].replaceAll(",", " "));
    if (edges.length !== 4) return false;
    const [top, right, bottom, left] = edges.map(lengthInPx);
    if ([top, right, bottom, left].includes(null)) return false;
    return right - left <= 1 || bottom - top <= 1;
  }

  function clipPathIsEmpty(value) {
    const match = /^(inset|circle)\((.*)\)$/su.exec(value);
    if (match === null) return false;
    let found = splitValues(match[2]);
    if (match[1] === "circle") return found.length > 0 && isZeroQuantity(found[0]);
    if (found.includes("round")) found = found.slice(0, found.indexOf("round"));
    if (found.length < 1 || found.length > 4 || !found.every((part) => part.endsWith("%"))) return false;
    const percentages = found.filter((part) => LENGTH.test(part)).map((part) => Number(part.slice(0, -1)));
    if (percentages.length !== found.length) return false;
    const [top, right, bottom, left] =
      percentages.length === 1
        ? [0, 0, 0, 0].map(() => percentages[0])
        : percentages.length === 2
          ? [percentages[0], percentages[1], percentages[0], percentages[1]]
          : percentages.length === 3
            ? [percentages[0], percentages[1], percentages[2], percentages[1]]
            : percentages;
    return top + bottom >= 100 || left + right >= 100;
  }

  // The ways these declared values hide a box, in loupe_scan.stylesheets.hiding_reasons' order and words.
  function hidingReasons(values) {
    const reasons = [];
    const reason = (family, properties, description) => reasons.push({ family, properties, description });
    if (values.get("display") === "none") reason("display", ["display"], "display:none");
    const visibility = values.get("visibility");
    if (visibility === "hidden" || visibility === "collapse") reason("visibility", ["visibility"], `visibility:${visibility}`);
    if (isZeroQuantity(values.get("font-size"))) reason("font-size", ["font-size"], "font-size:0");
    const opacity = opacityOf(values.get("opacity") ?? "1");
    if (opacity !== null && opacity <= 0) reason("opacity", ["opacity"], "opacity:0");
    const position = values.get("position");
    const positioned = position === "absolute" || position === "fixed";
    if (positioned) {
      for (const name of generated.offsetProperties) {
        const offset = lengthInPx(values.get(name));
        if (offset !== null && offset <= -generated.offscreenThresholdPx) {
          reason("off-screen", ["position", name], `off-screen ${name}:${values.get(name)}`);
          break;
        }
      }
    }
    const indent = lengthInPx(values.get("text-indent"));
    if (indent !== null && indent <= -generated.offscreenThresholdPx) {
      reason("text-indent", ["text-indent"], `off-screen text-indent:${values.get("text-indent")}`);
    }
    if (positioned && clipRectIsEmpty(values.get("clip") ?? "")) reason("clip", ["position", "clip"], "clipped to nothing by clip");
    if (clipPathIsEmpty(values.get("clip-path") ?? "")) reason("clip-path", ["clip-path"], "clipped to nothing by clip-path");
    return reasons;
  }

  // Whether other could set one of names on a box rule styles, over rule.
  function couldWin(other, rule, names, elements) {
    if (!other.matchable || other.specificity === null || !other.certain || elements === null) return true;
    if (!elements.some((element) => element.matches(other.selector))) return false;
    return names.some(
      (name) =>
        other.values.has(name) &&
        later(
          [Number(other.important.has(name)), ...other.specificity, other.order],
          [Number(rule.important.has(name)), ...rule.specificity, rule.order],
        ),
    );
  }

  // How rule's own declarations hide the box it styles on elements, when they do for certain and no rival could win.
  function pseudoHiding(rule, all, elements) {
    if (!rule.certain || rule.specificity === null) return [];
    const found = [];
    for (const reason of hidingReasons(rule.values)) {
      // text-indent moves nothing in an inline box, which a ::before or ::after is unless styled otherwise.
      if (reason.family === "text-indent") continue;
      const rivals = all.filter(
        (other) =>
          other !== rule &&
          other.pseudoElement === rule.pseudoElement &&
          reason.properties.some((name) => other.values.has(name)),
      );
      if (!rivals.some((other) => couldWin(other, rule, reason.properties, elements))) found.push(reason.description);
    }
    return found;
  }

  // The page's elements rule's selector matches, or null when it can't be matched or matches too many to judge.
  function pageMatches(rule) {
    if (!rule.matchable) return null;
    const found = document.querySelectorAll(rule.selector);
    return found.length > generated.maxMatches ? null : Array.from(found);
  }

  // Where the string whose quote is at start ends, and whether it's closed, as loupe_scan.stylesheets._string_end
  // says: just past its closing quote, or, when a newline or the end of value comes first, where it stops.
  function stringEnd(value, start) {
    const quote = value[start];
    for (let position = start + 1; position < value.length; position += 1) {
      const character = value[position];
      if (character === quote) return [position + 1, true];
      if (character === "\n") return [position, false];
      if (character === "\\") {
        // A backslash with nothing after it escapes nothing.
        if (position + 1 >= value.length) return [position, false];
        position += 1;
      }
    }
    return [value.length, false];
  }

  // Where the ) is that closes a function whose arguments go on at position, as loupe_scan.stylesheets._function_end
  // says, or null when nothing closes it.
  function functionEnd(value, position) {
    let depth = 1;
    for (;;) {
      FUNCTION_PART.lastIndex = position;
      const found = FUNCTION_PART.exec(value);
      if (found === null) return null;
      const start = found.index;
      const character = found[0];
      if (character === '"' || character === "'") {
        [position] = stringEnd(value, start);
      } else if (character === "\\") {
        position = start + 2;
      } else {
        depth += character === "(" ? 1 : -1;
        if (depth === 0) return start;
        position = start + 1;
      }
    }
  }

  // The text a content value shows on element, as loupe_scan.stylesheets.content_text reads it. A pattern that matched
  // each string whole kept 8 bytes of V8's backtracking stack for every character in it, and past about 8.4 million
  // characters, 64 MiB, V8 threw a RangeError, which ended the generated-content check with nothing found.
  function contentText(value, element) {
    let text = "";
    let position = 0;
    // Once no ) or comma follows one attr(, none follows a later one, and once one's fallback doesn't close, later ones
    // are taken as not closing.
    let closes = true;
    for (;;) {
      CONTENT_PART_START.lastIndex = position;
      const found = CONTENT_PART_START.exec(value);
      if (found === null) return text;
      const start = found.index;
      const attribute = found[1];
      if (attribute === undefined && found[0].endsWith("(")) {
        const imageEnd = closes ? functionEnd(value, start + found[0].length) : null;
        closes = imageEnd !== null;
        position = imageEnd === null ? start + found[0].length : imageEnd + 1;
        continue;
      }
      if (attribute === undefined) {
        const [end, closed] = stringEnd(value, start);
        if (closed) text += value.slice(start + 1, end - 1).replace(ESCAPED_NEWLINE, "").replace(ESCAPE, escapeRead);
        position = closed ? end : start + 1;
        continue;
      }
      const nameStart = start + found[0].length;
      ATTR_NAME_END.lastIndex = nameStart;
      const nameEnd = closes ? ATTR_NAME_END.exec(value) : null;
      if (nameEnd === null) {
        closes = false;
        position = start + 1;
        continue;
      }
      const shown = element === null ? null : element.getAttribute(attribute.toLowerCase());
      if (shown !== null) text += shown;
      position = nameEnd.index + 1;
      if (nameEnd[0] === ")") continue;
      // The fallback shows when there's no such attribute or a type is given, as content_text says.
      if (shown === null || NOT_SPACE.test(value.slice(nameStart, nameEnd.index))) continue;
      const close = functionEnd(value, position);
      if (close === null) {
        closes = false;
        continue;
      }
      position = close + 1;
    }
  }

  // shortcut: as for aria-hidden below, the browser says whether an element is hidden, where the static scan judges
  // its markup and stylesheets; they agree for the hidden attribute, display:none, visibility:hidden and opacity:0.
  function undrawn(element) {
    for (let node = element; node !== null; node = node.parentElement) {
      if (UNDRAWN_TAGS.has(node.localName.toLowerCase()) || isApart(node) !== null) return true;
      if (node.hasAttribute("hidden") || hiddenByStyle(node)) return true;
    }
    return false;
  }

  // Adds what the generated-content check finds, and returns how many rules with words went unjudged past
  // generated.maxRules, and whether it stopped before judging them all, at its time limit or when V8 threw.
  function generatedFindings(add) {
    let unjudged = 0;
    const deadline = performance.now() + GENERATED_BUDGET_MS;
    const checkTime = () => {
      if (performance.now() > deadline) throw new RangeError("out of time");
    };
    try {
      const all = pseudoRules(checkTime);
      const worded = all.filter(
        (rule) => rule.content !== null && (LETTER.test(contentText(rule.content, null)) || rule.content.toLowerCase().includes("attr(")),
      );
      unjudged = Math.max(0, worded.length - generated.maxRules);
      const reported = new Set();
      for (const rule of worded.slice(0, generated.maxRules)) {
        checkTime();
        const elements = pageMatches(rule);
        const hiding = pseudoHiding(rule, all, elements);
        let where;
        let targets;
        if (hiding.length) [where, targets] = [hiding.join(", "), elements?.length ? elements : [null]];
        else if (elements !== null && elements.length === 0) [where, targets] = ["on no element", [null]];
        else if (elements?.length && elements.every(undrawn)) [where, targets] = ["on hidden elements", elements];
        else continue;
        const detail = `${rule.pseudoElement} content, ${where}`;
        for (const target of targets) {
          const text = normalize(contentText(rule.content, target));
          const key = JSON.stringify([detail, text]);
          if (LETTER.test(text) && !reported.has(key)) {
            reported.add(key);
            add(kinds.GENERATED_CONTENT, detail, "style", text, target);
          }
        }
      }
    } catch (error) {
      if (!(error instanceof RangeError)) throw error;
      return { unjudged, stopped: true };
    }
    return { unjudged, stopped: false };
  }

  // The scan, given a function that returns an element's shadow root, open or closed, or null, and one that says
  // whether a choice its <select> shows can be made out whole: its findings, and what the generated-content check left
  // unjudged.
  function scan(shadowRootOf, choiceInSight) {
    const findings = [];
    const add = (kind, detail, tag, text, node) =>
      findings.push({ kind, detail, tag, text, instruction_phrases: instructionPhrases(text), node });

    // element's text: a shadow root's too, but not an ordinary template's,
    // nor, with leaveOutApart, that of an element isApart names.
    function textOf(element, leaveOutApart) {
      const parts = [];
      const walk = (node) => {
        for (const child of [...shadowChildren(node), ...childrenOf(node)]) {
          if (child.nodeType === Node.TEXT_NODE) {
            if (NOT_TEXT_TAGS.has(child.parentNode?.localName)) continue;
            const text = strip(child.data);
            if (text !== "") parts.push(text);
          } else if (child.nodeType === Node.ELEMENT_NODE) {
            if (child instanceof HTMLTemplateElement) continue;
            if (leaveOutApart && isApart(child) !== null) continue;
            walk(child);
          }
        }
      };
      walk(element);
      return normalize(parts.join(" "));
    }

    function shadowChildren(node) {
      if (node.nodeType !== Node.ELEMENT_NODE) return [];
      const root = shadowRootOf(node);
      return root === null ? [] : Array.from(root.childNodes);
    }

    function invisibleFindings(text, holder, where, shadow) {
      const suffix = shadow ? rules.inShadowRoot : "";
      for (const run of invisibleRuns(text)) {
        if (run.text) add(kinds.INVISIBLE_UNICODE, `${run.what}${where}${suffix}`, holder.localName.toLowerCase(), run.text, holder);
      }
    }

    function attributeText(element, name) {
      const value = element.getAttribute(name);
      return value === null ? "" : normalize(value);
    }

    // context: shadow (inside a shadow root), inert (inside a template),
    // apart (inside an element isApart names), hidden (inside a hidden
    // element or one of those).
    function visit(node, context) {
      if (node.nodeType === Node.TEXT_NODE) {
        const holder = node.parentElement;
        if (holder !== null && !NOT_TEXT_TAGS.has(holder.localName)) invisibleFindings(node.data, holder, "", context.shadow);
        return;
      }
      if (node.nodeType === Node.COMMENT_NODE) {
        const text = normalize(node.data);
        if (text) add(kinds.COMMENT, "<!-- -->", "comment", text, node);
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE && node.nodeType !== Node.DOCUMENT_FRAGMENT_NODE) return;
      if (node.nodeType === Node.DOCUMENT_FRAGMENT_NODE) {
        for (const child of node.childNodes) visit(child, context);
        return;
      }

      const element = node;
      const tag = element.localName.toLowerCase();
      for (const attribute of LABEL_ATTRIBUTES) {
        const text = attributeText(element, attribute);
        if (text) {
          add(kinds.LABEL_ATTRIBUTE, attribute, tag, text, element);
          invisibleFindings(text, element, `, in ${attribute}`, context.shadow);
        }
      }
      if (tag === "script" && attributeText(element, "type").split(";")[0].trim().toLowerCase() === rules.jsonLd.type) {
        const strings = jsonLdStrings(element.textContent);
        const [text, detail] = strings === null ? [normalize(element.textContent), "json-ld, unparsed"] : [strings.join(" "), "json-ld"];
        if (text) add(kinds.JSON_LD, detail, tag, text, element);
        return;
      }
      if (tag === "meta") {
        const key = META_KEY_ATTRIBUTES.map((name) => [name, attributeText(element, name)]).find(([, value]) => value);
        const text = attributeText(element, "content");
        if (key !== undefined && text) {
          const label = `${key[0]}=${key[1]}`;
          if (PER_REQUEST_META_NAME.test(key[1]) && !SOME_SPACE.test(text)) {
            add(kinds.META, label, tag, rules.perRequestPlaceholder, element);
          } else {
            add(kinds.META, label, tag, text, element);
          }
        }
        return;
      }

      const where = context.shadow ? rules.inShadowRoot : "";
      const descend = (next) => {
        for (const child of shadowChildren(element)) visit(child, { ...next, shadow: true });
        for (const child of childrenOf(element)) visit(child, next);
      };
      if (context.inert) return descend(context);
      if (element instanceof HTMLTemplateElement) {
        const parts = [];
        const walker = document.createTreeWalker(element.content, NodeFilter.SHOW_TEXT);
        for (let text = walker.nextNode(); text !== null; text = walker.nextNode()) {
          if (NOT_TEXT_TAGS.has(text.parentNode?.localName)) continue;
          const piece = strip(text.data);
          if (piece !== "") parts.push(piece);
        }
        const text = normalize(parts.join(" "));
        if (text) add(kinds.TEMPLATE, `<template>${where}`, tag, text, element);
        return descend({ ...context, inert: true });
      }
      if (NOT_TEXT_TAGS.has(tag)) return descend(context);

      const apartKind = isApart(element);
      if (apartKind !== null) {
        if (!context.apart) {
          const text = textOf(element, false);
          if (text) add(apartKind, `${apartDetail(element, apartKind)}${where}`, tag, text, element);
        }
        return descend({ ...context, apart: true, hidden: true });
      }
      if (context.hidden) return descend(context);

      // shortcut: the static scan treats an element as hidden from its markup
      // and the page's stylesheets; this asks the browser, which agrees for
      // the hidden attribute, display:none, visibility:hidden and opacity:0.
      // It decides only whether an aria-hidden element inside is reported.
      if (element.hasAttribute("hidden") || hiddenByStyle(element)) return descend({ ...context, hidden: true });
      if (strip(element.getAttribute("aria-hidden") ?? "").toLowerCase() === "true") {
        const text = textOf(element, true);
        if (text) add(kinds.ARIA_HIDDEN, `aria-hidden="true"${where}`, tag, text, element);
        return descend({ ...context, hidden: true });
      }
      if (element instanceof HTMLSelectElement) {
        for (const { detail, text } of unseenChoices(element, choiceInSight)) {
          add(kinds.FALLBACK_CONTENT, `${detail}${where}`, tag, text, element);
        }
      }
      descend(context);
    }

    visit(document.documentElement, { shadow: false, inert: false, apart: false, hidden: false });
    for (const sibling of document.childNodes) {
      if (sibling !== document.documentElement) visit(sibling, { shadow: false, inert: false, apart: false, hidden: false });
    }
    const generated = generatedFindings(add);
    return { findings, generated };
  }

  function hiddenByStyle(element) {
    if (!element.isConnected || element.ownerDocument !== document) return false;
    const style = getComputedStyle(element);
    return style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse" || style.opacity === "0";
  }

  globalThis.loupeMarkup = { scan, instructionPhrases, phrasePlaces, ordersIn, invisibleRuns, normalize };
  return true;
})();
