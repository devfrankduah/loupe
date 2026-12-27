// Runs in the extension's isolated world on the page, after rules.js,
// visibility.js and markup.js. It checks the page the way loupe's rendered
// scan does (_check_document in src/loupe_scan/render.py): wait for it to
// settle, record what shows, scroll through it one screen at a time, centre
// what's still hidden, try text seen only under an overlay at other scroll
// positions, settle again and finish. Then it outlines each piece of hidden
// text that has a box on the page and returns what it found.
//
// It installs one object, loupeExtension, for the popup to drive.
(() => {
  "use strict";

  const rules = globalThis.loupeRules;
  const settings = rules.renderSettings;
  const superseded = new Set(rules.supersededByRendering);
  // Enough for any real page; a page with more gets the first ones and a count.
  const MAX_FINDINGS = 500;
  const MAX_TEXT = 2000;
  const HOST_TAG = "loupe-extension-outlines";
  // The outlines this extension drew on the page, kept in the isolated world, where the page can't add to them, and
  // across the scans that inject this script again. A page can make an element with HOST_TAG too, and clear() leaves
  // that one alone.
  const drawn = (globalThis.loupeOutlines ??= new Set());

  const delay = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));
  // Python counts a string's characters by code point, so a Unicode tag character counts once, not twice.
  const characters = (text) => [...text];

  // Chrome gives an extension any shadow root through chrome.dom. Firefox gives a content script the same as the
  // element's openOrClosedShadowRoot property instead, and has no chrome.dom.
  // chrome.dom throws for an element that isn't HTML, such as a drawing's,
  // which can't have a shadow root.
  const openOrClosedShadowRoot = globalThis.chrome?.dom?.openOrClosedShadowRoot
    ? (element) => (element instanceof HTMLElement ? (chrome.dom.openOrClosedShadowRoot(element) ?? null) : null)
    : (element) => element.openOrClosedShadowRoot ?? null;

  // Closed shadow roots, which the page's own scripts keep to themselves, so
  // visibility.js checks their text as render.py's adoption step makes it do.
  function closedShadowRoots() {
    const found = [];
    const pending = [document];
    while (pending.length > 0) {
      const root = pending.pop();
      for (const element of root.querySelectorAll("*")) {
        const shadow = openOrClosedShadowRoot(element);
        if (shadow === null) continue;
        if (shadow.mode === "closed") found.push(shadow);
        pending.push(shadow);
      }
    }
    return found;
  }

  function shadowRootOf(element) {
    return openOrClosedShadowRoot(element);
  }

  // Only the popup can capture the tab. Suspend the scan at each pair,
  // keeping the scanner and its DOM references in this isolated world.
  globalThis.loupeExtension?.cancel();
  let pending = null;
  let cancelled = false;
  let iterator;
  let id;
  let restoreScroll;

  function cancel() {
    cancelled = true;
    pending?.restore();
    iterator?.return();
  }

  function viewport() {
    return [scrollX, scrollY, innerWidth, innerHeight, devicePixelRatio, visualViewport.scale];
  }

  // Whether the view hasn't changed from one to other, or by more than slack pixels of scrolling.
  function sameView(one, other, slack = 0) {
    return one.every((value, index) => Math.abs(value - other[index]) <= (index < 2 ? slack : 0));
  }

  async function* takeLooks(scanner, prepare, compare, budget) {
    const deadline = performance.now() + budget;
    while (!cancelled && performance.now() < deadline) {
      let pictures;
      let timer;
      let stay;
      try {
        const look = await scanner[prepare]();
        if (!look) break;
        if (!look.clip) continue;
        // Let the scanner's own scroll events arrive before watching for movement.
        const before = viewport();
        await delay(50);
        // Firefox draws a page scrolled to half a pixel at a whole one, so it can move by one on its own.
        const initial = viewport();
        if (cancelled || document.hidden || visualViewport.scale !== 1 || !sameView(before, initial, 1)) break;
        // A page may be fading the text in, and Chrome's limit puts half a second between the two screenshots.
        scanner.inkNoteArriving();
        const valid = () => !document.hidden && sameView(viewport(), initial) && performance.now() < deadline;
        // Whoever has scrolled since is where they want to be, on coming back to the tab too.
        stay = () => clearTimeout(timer);
        const restore = () => {
          window.removeEventListener("scroll", restore, true);
          window.removeEventListener("pagehide", restore);
          document.removeEventListener("visibilitychange", restore);
          pending = null;
          scanner.inkRestore();
        };
        // Closing the popup can strand either half of a look.
        timer = setTimeout(() => {
          window.removeEventListener("scroll", stay, true);
          restore();
          restoreScroll();
        }, 2500);
        window.addEventListener("scroll", stay, { capture: true, once: true });
        window.addEventListener("scroll", restore, true);
        window.addEventListener("pagehide", restore);
        document.addEventListener("visibilitychange", restore);
        id = crypto.getRandomValues(new Uint32Array(4)).join(".");
        async function off() {
          if (!valid() || !scanner.inkOff()) return false;
          // Let the compositor paint the changed style before capture.
          await delay(50);
          return pending?.off === off && valid();
        }
        pending = { valid, restore, off };
        pictures = yield {
          id,
          clip: look.clip,
          width: innerWidth,
          height: innerHeight,
          scale: devicePixelRatio,
          remaining: deadline - performance.now(),
        };
        if (!pictures || !pending?.valid()) break;
      } finally {
        clearTimeout(timer);
        window.removeEventListener("scroll", stay, true);
        if (pending) pending.restore();
        else scanner.inkRestore();
      }
      await scanner[compare](pictures);
    }
  }

  async function* checkVisibility(scanner) {
    await scanner.settle(settings.settleTimeoutMs);
    scanner.adoptShadowRoots(...closedShadowRoots());
    scanner.recordLoad(settings.flashBudgetMs);
    scanner.scrollToTop();
    await delay(settings.scrollPauseMs);
    scanner.recheck();
    let steps = 0;
    while (steps < settings.maxScrollSteps) {
      const atBottom = scanner.scrollOneViewport() === true;
      steps += 1;
      await delay(settings.scrollPauseMs);
      scanner.recheck();
      if (atBottom) {
        // render.py waits here for the network to go quiet, up to growthTimeoutMs, in case more content loads.
        // A content script can't see the network, so it waits a scroll pause and looks again.
        await delay(settings.scrollPauseMs);
        if (scanner.atBottom() === true) break;
      }
    }
    const nextUntil = performance.now() + settings.nextBudgetMs;
    for (let step = 0; step < settings.maxScrollSteps && performance.now() < nextUntil; step += 1) {
      if (scanner.showNext(nextUntil - performance.now()) !== true) break;
      await delay(settings.scrollPauseMs);
      scanner.recheck();
    }
    scanner.lookAtRest(settings.restBudgetMs);
    const started = performance.now();
    let centred = 0;
    while (centred < settings.maxCentreSteps && performance.now() - started < settings.centreBudgetMs) {
      if (scanner.centreNext() !== true) break;
      centred += 1;
      await delay(settings.scrollPauseMs);
      await scanner.arrived();
      scanner.recheck();
    }
    const overlay = scanner.overlayCheck(settings.maxOverlayChecks, settings.overlayBudgetMs);
    await scanner.settle(settings.settleTimeoutMs);
    scanner.adoptShadowRoots(...closedShadowRoots());
    scanner.inkCandidates();
    yield* takeLooks(scanner, "inkPrepare", "inkCompare", settings.pixelBudgetMs);
    const pixels = scanner.inkUnjudged();
    const result = await scanner.finish();
    result.pixels_unjudged = pixels;
    const drawn = scanner.drawnTexts(settings.pageTextLimit);
    result.orders_unjudged = 0;
    if (drawn.texts.length > 0) {
      scanner.judgeOrders(globalThis.loupeMarkup.ordersIn(drawn));
      yield* takeLooks(scanner, "orderPrepare", "orderCompare", settings.orderBudgetMs);
      const found = scanner.ordersFound();
      result.orders_unjudged = found.unjudged;
      for (const run of found.hidden) {
        const text = run.parts.map(([index, start, end]) => drawn.texts[index].slice(start, end)).join(" ");
        result.hidden_units.push({ ...run, text });
      }
    }
    return { result, roots: scanner.hiddenRoots(), steps, overlayUnchecked: overlay.unchecked };
  }

  function clear() {
    for (const host of drawn) host.remove();
    drawn.clear();
  }

  function boxOf(node) {
    if (!(node instanceof Element) || !node.isConnected) return null;
    const rect = node.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) return null;
    const box = { left: rect.left + window.scrollX, top: rect.top + window.scrollY, width: rect.width, height: rect.height };
    // A box moved off the page, such as 9999px to the left, would get an outline nobody can scroll to.
    const page = document.documentElement;
    const outside =
      box.left + box.width <= 0 ||
      box.top + box.height <= 0 ||
      box.left >= page.scrollWidth ||
      box.top >= page.scrollHeight;
    return outside ? null : box;
  }

  // One outline per piece with a box, numbered as the popup lists them. The
  // outlines sit in a closed shadow root, ignore the pointer and are removed
  // by clear() or the next scan. Their styles are a constructed stylesheet
  // and set through the style property, which a page's Content-Security-Policy
  // doesn't block the way it can block a <style> element or style attribute.
  function outline(pieces) {
    const boxed = pieces.filter((piece) => piece.box !== null);
    if (boxed.length === 0) return;
    const host = document.createElement(HOST_TAG);
    host.style.cssText = "position:absolute;left:0;top:0;width:0;height:0;z-index:2147483647;pointer-events:none;";
    const root = host.attachShadow({ mode: "closed" });
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(`
      .box { position: absolute; box-sizing: border-box; border: 2px solid #8f5b00; background: rgb(143 91 0 / 0.08); }
      .box.instruction { border-color: #b3261e; background: rgb(179 38 30 / 0.1); }
      .number { position: absolute; top: -2px; left: -2px; transform: translateY(-100%); padding: 1px 5px;
        font: 600 12px/1.4 system-ui, sans-serif; color: #fff; background: #8f5b00; }
      .instruction .number { background: #b3261e; }`);
    root.adoptedStyleSheets = [sheet];
    for (const piece of boxed) {
      const box = document.createElement("div");
      box.className = piece.instruction_phrases.length > 0 ? "box instruction" : "box";
      box.style.cssText = `left:${piece.box.left}px;top:${piece.box.top}px;width:${piece.box.width}px;height:${piece.box.height}px;`;
      const number = document.createElement("span");
      number.className = "number";
      number.textContent = String(piece.number);
      box.append(number);
      root.append(box);
    }
    document.documentElement.append(host);
    drawn.add(host);
  }

  async function* scanPage() {
    clear();
    const scanner = globalThis.loupeScanner;
    const startX = window.scrollX;
    const startY = window.scrollY;
    restoreScroll = () => {
      scanner.putBoxesBack();
      window.scrollTo({ left: startX, top: startY, behavior: "instant" });
    };
    let visibility;
    let marked;
    try {
      visibility = yield* checkVisibility(scanner);
      marked = globalThis.loupeMarkup.scan(shadowRootOf, (option) => scanner.choiceInSight(option));
    } finally {
      restoreScroll();
    }
    const { normalize, instructionPhrases } = globalThis.loupeMarkup;
    const rendered = [];
    visibility.result.hidden_units.forEach((unit, index) => {
      const text = normalize(unit.text);
      if (!text) return;
      const reasons = unit.reasons.join(", ");
      rendered.push({
        kind: rules.kinds.RENDERED_HIDDEN,
        detail: unit.shadow ? `${reasons} (in a shadow root)` : reasons,
        tag: unit.tag,
        text,
        instruction_phrases: instructionPhrases(text),
        node: visibility.roots[index] ?? null,
      });
    });
    const { findings, generated } = marked;
    const markup = findings.filter((finding) => !superseded.has(finding.kind));
    const all = [...rendered, ...markup];
    const pieces = all.slice(0, MAX_FINDINGS).map((finding, index) => ({
      number: index + 1,
      kind: finding.kind,
      detail: finding.detail,
      tag: finding.tag,
      text: characters(finding.text).slice(0, MAX_TEXT).join(""),
      characters: characters(finding.text).length,
      instruction_phrases: finding.instruction_phrases,
      box: boxOf(finding.node),
    }));
    if (!cancelled) outline(pieces);
    // Text an overlay covers wherever the page scrolls counts as visible, as in a rendered scan, so it's no finding and
    // gets no outline, but an agent reading the page gets it. overlayCheck() tries no more than maxOverlayChecks texts,
    // fewer than the popup takes, so all of it is listed.
    const underOverlay = [];
    for (const unit of visibility.result.overlay_units) {
      const text = normalize(unit.text);
      if (!text) continue;
      underOverlay.push({
        tag: unit.tag,
        text: characters(text).slice(0, MAX_TEXT).join(""),
        characters: characters(text).length,
        instruction_phrases: instructionPhrases(text),
        shadow: unit.shadow,
      });
    }
    const byKind = {};
    for (const finding of all) byKind[finding.kind] = (byKind[finding.kind] ?? 0) + 1;
    return {
      url: location.href,
      total: all.length,
      instruction_like: all.filter((finding) => finding.instruction_phrases.length > 0).length,
      characters: all.reduce((sum, finding) => sum + characters(finding.text).length, 0),
      by_kind: byKind,
      pieces: pieces.map(({ box, ...piece }) => ({ ...piece, outlined: box !== null })),
      left_out: all.length - pieces.length,
      scroll_steps: visibility.steps,
      viewport: visibility.result.viewport,
      generated_unjudged: generated.unjudged,
      generated_stopped: generated.stopped,
      under_overlay: underOverlay,
      overlay_unchecked: visibility.overlayUnchecked,
      pixels_unjudged: visibility.result.pixels_unjudged,
      orders_unjudged: visibility.result.orders_unjudged,
      flashes_unjudged: visibility.result.flashes_unjudged,
    };
  }

  async function scan() {
    iterator = scanPage();
    return (await iterator.next()).value;
  }

  function step(scanId, action, pictures) {
    if (scanId !== id || cancelled) throw new Error("the scan changed");
    if (action === "check") return pending?.valid() ?? false;
    if (action === "off") return pending?.off() ?? false;
    if (action === "cancel") return cancel();
    id = undefined;
    return iterator.next(pictures).then(({ value }) => value);
  }

  globalThis.loupeExtension = { scan, step, clear, cancel };
  return true;
})();
