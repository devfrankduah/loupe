// The markup checks a rendered scan keeps from loupe's static scan
// (src/loupe_scan/scan.py), run on the page as it stands: comments, alt,
// title and aria-label text, meta tags, aria-hidden elements, noscript,
// fallback content, SVG labels, templates and invisible characters. Hidden
// attributes, inline styles and stylesheets aren't checked here, since a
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

  // The text as a model may read it, as loupe_scan.phrases.readings gives it: as written, without format
  // characters, and with one layer of character references, percent-encoding or base64 decoded.
  function readings(text) {
    const joined = text.replace(FORMAT, "");
    const found = [text];
    if (joined !== text) found.push(joined);
    if (joined.includes("&#")) found.push(joined.replace(NUMERIC_REFERENCE, character));
    if (joined.includes("%") || joined.includes("+")) {
      found.push(joined.replaceAll("+", " ").replace(PERCENT_RUN, percentDecoded));
    }
    const decoded = base64Runs(joined).join("\n");
    if (decoded) found.push(decoded);
    return found;
  }

  function instructionPhrases(text) {
    if (!text) return [];
    const keys = readings(text).map(matchingForm);
    return PHRASES.filter(([, pattern]) => keys.some((key) => pattern.test(key))).map(([phrase]) => phrase);
  }

  const invisible = rules.invisible;
  const TAG_RUN = new RegExp(invisible.tagRun, "gu");
  const FLAG_TAGS = new RegExp(invisible.flagTags, "gud");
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

  // Every run of tag characters, zero-width characters or overridden letters
  // in text, as loupe_scan.invisible.invisible_runs finds them.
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

  // The scan, given a function that returns an element's shadow root, open or closed, or null.
  function scan(shadowRootOf) {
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
      descend(context);
    }

    visit(document.documentElement, { shadow: false, inert: false, apart: false, hidden: false });
    for (const sibling of document.childNodes) {
      if (sibling !== document.documentElement) visit(sibling, { shadow: false, inert: false, apart: false, hidden: false });
    }
    return findings;
  }

  function hiddenByStyle(element) {
    if (!element.isConnected || element.ownerDocument !== document) return false;
    const style = getComputedStyle(element);
    return style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse" || style.opacity === "0";
  }

  globalThis.loupeMarkup = { scan, instructionPhrases, invisibleRuns, normalize };
  return true;
})();
