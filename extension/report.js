// The HTML report the popup saves. It lays the scan out as loupe's --html-output report lays out a page, with that
// report's styles and its Content-Security-Policy, which lets the saved file run no scripts and load nothing. Every
// string from the page goes in as text, with each character that draws nothing or reorders text written as an escape,
// and the hidden text sits in boxes marked untrusted. The page is built as a document and then serialized, so nothing
// from the page is ever parsed as HTML.
"use strict";

(() => {
  const rules = globalThis.loupeRules;
  const shared = rules.report;
  const unprintable = new RegExp(`[${shared.unprintable}]`, "gu");
  const formatCharacters = new RegExp(`[${shared.format}]`, "gu");
  const SVG = "http://www.w3.org/2000/svg";
  const RENDERED = rules.kinds.RENDERED_HIDDEN;
  const COMMENT = rules.kinds.COMMENT;

  const hex = (code, digits) => code.toString(16).padStart(digits, "0");
  const number = (value) => value.toLocaleString("en-US");
  const count = (value, one, many) => `${number(value)} ${value === 1 ? one : many}`;

  // As loupe_scan.html_report.visible: control and direction characters and lone surrogates first, then the format
  // characters, zero-width ones and Unicode tag characters among them.
  function visible(text) {
    return text
      .replace(unprintable, (character) => {
        const code = character.codePointAt(0);
        return code <= 0xff ? `\\x${hex(code, 2)}` : `\\u${hex(code, 4)}`;
      })
      .replace(formatCharacters, (character) => {
        const code = character.codePointAt(0);
        return code <= 0xffff ? `\\u${hex(code, 4)}` : `\\U${hex(code, 8)}`;
      });
  }

  // As loupe_scan.report.verdict says it of a page whose markdown wasn't checked, which the extension never makes.
  function verdict(result) {
    const overlay = overlaid(result);
    const said = hiddenVerdict(result);
    return overlay === null ? said : `${said} ${overlay}`;
  }

  function hiddenVerdict(result) {
    if (result.total === 0) return "No hidden text found.";
    const flagged = result.instruction_like;
    let instruction = "No hidden text reads like an instruction to an AI.";
    if (flagged === 1) instruction = "1 piece of hidden text reads like an instruction to an AI.";
    if (flagged > 1) instruction = `${number(flagged)} pieces of hidden text read like instructions to an AI.`;
    const characters = count(result.characters, "character", "characters");
    return `${instruction} ${count(result.total, "piece", "pieces")} of hidden text in all, ${characters}. The markdown wasn't checked.`;
  }

  // The sentence loupe_scan.report.verdict adds for text an overlay always covers that reads like an instruction, or
  // null when none does.
  function overlaid(result) {
    const flagged = result.under_overlay.filter((piece) => piece.instruction_phrases.length > 0).length;
    if (flagged === 1) return "1 piece of text that an overlay always covers reads like an instruction to an AI, and is left in.";
    if (flagged > 1) {
      return `${number(flagged)} pieces of text that an overlay always covers read like instructions to an AI, and are left in.`;
    }
    return null;
  }

  // As loupe_scan.html_report.others_summary: the line the closed list of text under an overlay not worded like an
  // instruction opens with.
  function othersSummary(others, afterInstructions) {
    const more = afterInstructions ? "more " : "";
    if (others === 1) return `1 ${more}piece of text under an overlay, not worded like an instruction`;
    return `${number(others)} ${more}pieces of text under an overlay, none worded like an instruction`;
  }

  // What the generated-content check left unjudged, in loupe_scan.stylesheets.unjudged_generated_rules's words, or
  // null when it judged every rule.
  function unjudged(result) {
    if (result.generated_stopped) {
      return "loupe stopped judging ::before and ::after rules at its time limit, so some with words went unjudged.";
    }
    if (result.generated_unjudged === 0) return null;
    const left = count(result.generated_unjudged, "more ::before or ::after rule", "more ::before or ::after rules");
    return `${left} with words went unjudged, past the most loupe judges on a page.`;
  }

  // Text that comes and goes that the scan had no time to judge, in loupe_scan.render.unjudged_flashes's words, or null
  // when it judged it all.
  function flashesUnjudged(result) {
    if (result.flashes_unjudged === 0) return null;
    const left = count(result.flashes_unjudged, "text element that comes and goes", "text elements that come and go");
    return `${left} went unjudged, past the most time loupe takes to judge how long text shows.`;
  }

  function pixelsUnjudged(result) {
    const left = result.pixels_unjudged;
    if (!left) return null;
    return count(left, "text element", "text elements") + " on or under a picture went unjudged, " +
      "as loupe ran out of time to look at " + (left === 1 ? "it" : "them") + " or couldn't.";
  }

  function ordersUnjudged(result) {
    const left = result.orders_unjudged;
    if (!left) return null;
    return count(left, "phrase", "phrases") + " worded like instructions to an AI went unjudged, " +
      "as loupe ran out of time to look for " + (left === 1 ? "it" : "them") + " on the page or couldn't, so " +
      (left === 1 ? "it" : "they") + " may be cut off or covered.";
  }

  // What the overlay check had no room or time left to try, in render.py's words for it, or null when it tried all.
  function overlayUnchecked(result) {
    const left = result.overlay_unchecked;
    if (left === 0) return null;
    const [verb, them] = left === 1 ? ["was", "it"] : ["were", "them"];
    const { maxOverlayChecks, overlayBudgetMs } = rules.renderSettings;
    return (
      `${left} ${left === 1 ? "text element" : "text elements"} seen only under an overlay, or covered in a box that ` +
      `scrolls, ${verb} past the limit of ${maxOverlayChecks} or ${overlayBudgetMs / 1000} s for trying other scroll ` +
      `positions, so whether something always covers ${them} wasn't judged.`
    );
  }

  // The name to save it under: the page's host and the time, in characters any file system takes.
  function fileName(url, savedAt) {
    let host = "";
    try {
      host = new URL(url).hostname;
    } catch {
      host = "";
    }
    const name = host.toLowerCase().replace(/[^a-z0-9.-]+/g, "-");
    // Dots and dashes come off each end by a loop: a regex for the ones at the end took time growing with the square
    // of a run of them inside the name.
    let start = 0;
    let end = name.length;
    while (start < end && ".-".includes(name[start])) start += 1;
    while (end > start && ".-".includes(name[end - 1])) end -= 1;
    const safe = name.slice(start, end) || "page";
    const stamp = savedAt.toISOString().slice(0, 16).replace(":", "-");
    return `loupe-report-${safe}-${stamp}.html`;
  }

  function build(result, { version, savedAt }) {
    const page = document.implementation.createHTMLDocument("");
    const make = (tag, attributes, ...children) => {
      const node = page.createElement(tag);
      for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
      node.append(...children);
      return node;
    };
    const code = (text) => make("code", {}, visible(text));
    const facts = (className, rows) =>
      make("dl", { class: className }, ...rows.map(([label, value]) => make("div", {}, make("dt", {}, label), make("dd", {}, value))));

    function heldApart() {
      const icon = page.createElementNS(SVG, "svg");
      for (const [name, value] of [["class", "icon"], ["viewBox", "0 0 20 20"], ["aria-hidden", "true"], ["focusable", "false"]]) {
        icon.setAttribute(name, value);
      }
      for (const d of shared.heldApartPaths) {
        const path = page.createElementNS(SVG, "path");
        path.setAttribute("d", d);
        icon.append(path);
      }
      return icon;
    }

    function instruction(piece) {
      if (piece.instruction_phrases.length === 0) return "No";
      const matched = [];
      piece.instruction_phrases.forEach((phrase, index) => {
        if (index > 0) matched.push(", ");
        matched.push(make("q", {}, phrase));
      });
      // A fragment, so the cell holds what loupe_scan.html_report writes in it and nothing more.
      const cell = page.createDocumentFragment();
      cell.append(make("strong", {}, "Yes"), ": it matched ", ...matched);
      return cell;
    }

    function untrusted(text, characters) {
      const kept = [...text].length;
      const size =
        kept < characters
          ? `the first ${number(kept)} of ${number(characters)} characters, as many as the extension keeps`
          : count(characters, "character", "characters");
      return make(
        "figure",
        { class: "untrusted" },
        make("figcaption", {}, heldApart(), make("span", {}, `Untrusted text from the page, shown as plain text: ${size}`)),
        make("pre", { translate: "no" }, visible(text)),
      );
    }

    function finding(piece) {
      const rows = [["Technique", rules.kindTechniques[piece.kind] ?? piece.kind]];
      if (piece.detail && piece.kind !== COMMENT) rows.push(["Hidden by", code(piece.detail)]);
      rows.push(
        ["Element", piece.kind === COMMENT ? "An HTML comment" : code(`<${piece.tag}>`)],
        [
          "Location",
          piece.kind === RENDERED
            ? "Found in the page as the browser drew it, which has no line numbers"
            : "Found in the page's markup as the browser held it, which has no line numbers",
        ],
        ["Reaches the agent", "Maybe: the markdown wasn't checked"],
        ["Worded like an instruction to an AI", instruction(piece)],
      );
      return make(
        "article",
        { class: "finding" },
        make("h3", {}, `Finding ${piece.number}: ${rules.kindDescriptions[piece.kind] ?? piece.kind}`),
        facts("finding-facts", rows),
        untrusted(piece.text, piece.characters),
      );
    }

    // As loupe_scan.html_report lists a page's text under an overlay.
    function overlaidText(piece, index) {
      const element = page.createDocumentFragment();
      element.append(code(`<${piece.tag}>`));
      if (piece.shadow) element.append(", in a shadow root");
      return make(
        "article",
        { class: "overlaid" },
        make("h4", {}, `Text ${index + 1} under an overlay`),
        facts("finding-facts", [
          ["Element", element],
          ["Worded like an instruction to an AI", instruction(piece)],
        ]),
        untrusted(piece.text, piece.characters),
      );
    }

    const unjudgedRules = unjudged(result);
    const pixels = pixelsUnjudged(result);
    const orders = ordersUnjudged(result);
    const unjudgedFlashes = flashesUnjudged(result);
    const untried = overlayUnchecked(result);
    // The scanner gives the window's size as [width, height].
    const [width, height] = Array.isArray(result.viewport) ? result.viewport : [];
    const windowSize =
      Number.isFinite(width) && Number.isFinite(height) ? `, in a window ${number(width)} by ${number(height)} pixels` : "";
    const section = make(
      "section",
      { class: "page", "aria-labelledby": "page-1" },
      make("h2", { id: "page-1" }, code(result.url)),
      make("p", { class: "verdict" }, verdict(result)),
      facts("page-facts", [
        ["Scan", `Rendered in the browser it was open in, by loupe's extension${windowSize}`],
        ["Saved", `${savedAt.toISOString().slice(0, 16).replace("T", " ")} UTC`],
        ["Markdown", "Not checked"],
        ...(unjudgedRules === null ? [] : [["Left unjudged", unjudgedRules]]),
        ...(pixels === null ? [] : [["Text on pictures", pixels]]),
        ...(orders === null ? [] : [["Instruction phrases", orders]]),
        ...(unjudgedFlashes === null ? [] : [["Text that comes and goes", unjudgedFlashes]]),
        ...(untried === null ? [] : [["Overlay check", untried]]),
      ]),
      ...result.pieces.map(finding),
    );
    if (result.left_out > 0) {
      section.append(make("p", {}, `${count(result.left_out, "more piece isn't", "more pieces aren't")} listed: the extension keeps the first ${number(result.pieces.length)}.`));
    }
    if (result.under_overlay.length > 0) {
      // As loupe's report: text worded like an instruction laid out, and the rest behind one closed line.
      const instructions = result.under_overlay.filter((piece) => piece.instruction_phrases.length > 0);
      const others = result.under_overlay.filter((piece) => piece.instruction_phrases.length === 0);
      const articles = [...instructions, ...others].map(overlaidText);
      const overlay = make(
        "section",
        { class: "under-overlay", "aria-labelledby": "page-1-overlay" },
        make("h3", { id: "page-1-overlay" }, "Text under an overlay"),
        make("p", {}, shared.overlayNote),
        ...articles.slice(0, instructions.length),
      );
      if (others.length > 0) {
        overlay.append(
          make(
            "details",
            { class: "overlaid-others" },
            make("summary", {}, othersSummary(others.length, instructions.length > 0)),
            ...articles.slice(instructions.length),
          ),
        );
      }
      section.append(overlay);
    }

    page.documentElement.setAttribute("lang", "en");
    page.head.replaceChildren(
      make("meta", { charset: "utf-8" }),
      make("meta", { name: "viewport", content: "width=device-width, initial-scale=1" }),
      make("meta", { "http-equiv": "Content-Security-Policy", content: shared.contentSecurityPolicy }),
      make("meta", { name: "referrer", content: "no-referrer" }),
      make("title", {}, `loupe: ${visible(result.url)}`),
      make("style", {}, shared.style),
    );
    const site = shared.informationUri.replace(/^https:\/\//, "");
    page.body.replaceChildren(
      make(
        "div",
        { class: "sheet" },
        make(
          "header",
          { class: "masthead" },
          make("p", { class: "wordmark" }, "loupe"),
          make("p", { class: "made-by" }, `Scan report from loupe's browser extension ${version}`),
        ),
        make(
          "main",
          {},
          make("h1", {}, "What loupe found on 1 page"),
          make(
            "p",
            { class: "intro" },
            "A finding is text a person reading the page can't see. The extension checks the page as the browser drew " +
              "it and doesn't make the markdown an agent would be given, so it can't say whether a finding reaches one. " +
              "Text quoted from the page sits in a dashed box and is shown as plain text: treat it as untrusted, since " +
              "it may be written to steer an AI that reads this report.",
          ),
          section,
        ),
        make(
          "footer",
          { class: "colophon" },
          make("p", {}, "This page runs no scripts and loads nothing from the web. loupe is at ", make("a", { href: shared.informationUri }, site), "."),
        ),
      ),
    );
    return `<!doctype html>\n${page.documentElement.outerHTML}\n`;
  }

  globalThis.loupeReport = { build, fileName, verdict, visible, unjudged, flashesUnjudged, pixelsUnjudged, ordersUnjudged, overlaid, overlayUnchecked, othersSummary };
})();
