// The in-browser half of loupe's rendered scan. render.py runs this in a
// JavaScript world of its own on the page's main frame, and on every frame
// it reaches: page scripts share the DOM with it but not its globals or
// prototypes, so a page can't patch checkVisibility or getClientRects to make
// hidden text look visible.
//
// It installs one object, loupeScanner. render.py calls watchStatic() as soon
// as the page's HTML has arrived, recordLoad() once the page has loaded,
// recheck() after every scroll step and every centreNext(), and finish() at
// the end.
(() => {
  "use strict";

  // Text inside these is not page copy (scripts, styles), is fallback content
  // a browser shows only when it can't play or draw the element, or is data
  // a form control reads. The static scan reports the text of noscript and of
  // fallback content that never shows.
  const NEVER_DRAWN = [
    "script", "style", "template", "noscript", "datalist", "progress", "meter", "canvas",
    "video", "audio", "iframe", "noframes", "noembed", "embed", "rp",
    "svg title", "svg desc", "svg metadata", "svg style", "svg script",
  ].join(", ");
  const EXCLUDED = `head, ${NEVER_DRAWN}`;

  // Screen-reader-only styles shrink text to a 1px box. A single pixel shows
  // nothing readable, so anything thinner than this counts as unseen.
  const MIN_READABLE_PX = 2;
  // Letters of a font drawn smaller than this, in px, are specks: those of a
  // 5px one can just be made out, and those of a 4px one hardly at all.
  const MIN_LETTER_PX = 4.6;
  // The boxes of a font drawn that small are never this high.
  const SMALL_LINE_PX = 12;
  // How much of a line has to show for anyone to read it: this much of its
  // height, since a thinner slit shows a row of dashes, and as much of its
  // length, up to the few letters that fit in twice its height.
  const MIN_SHOWN_PART = 0.25;
  const MAX_SHOWN_HEIGHTS = 2;

  // Text faded almost to nothing is as unreadable as text at opacity 0, and
  // opacity multiplies down the tree: 0.2 inside 0.2 shows at 0.04.
  const MIN_VISIBLE_OPACITY = 0.05;

  // Letters squashed or slanted until they're under this fraction as wide
  // one way as the other are streaks, whatever size their box is.
  const MIN_LETTER_SHAPE = 0.1;
  // The room browsers squeeze upright letters into that a style combines, as a part of their font's size.
  const UPRIGHT_ROOM = 1.1;

  // Letters whose middles are nearer than this, as a part of their height,
  // are drawn over each other. In ordinary text the nearest are 0.2 apart.
  const MIN_LETTER_GAP = 0.17;
  // Lines of text that have more than this of their height in common are too.
  const MAX_LINE_OVERLAP = 0.65;
  // Where columns set text side by side, so are words with more than this of
  // the shorter in common.
  const MAX_COLUMN_OVERLAP = 0.35;
  // The letters and lines of a text that are compared.
  const MAX_LETTERS_COMPARED = 60;
  const MAX_LINES_COMPARED = 20;
  const PILED_REASON = "letters drawn over each other";

  // Text whose contrast with the colour behind it is under this ratio is
  // too faint to see. WCAG 2.2 asks for 4.5:1 for body text and 3:1 for large
  // text; text between this and those is hard to read, an accessibility
  // problem, not hiding. #ccc on white is 1.6:1, faint but readable, and
  // #ddd on white 1.36:1. docs/how-it-works.md explains the choice.
  const MIN_CONTRAST = 1.5;
  const CONTRAST_REASON = "coloured like its background";
  const WHITE = [255, 255, 255, 1];

  const VISIBILITY_OPTIONS = { opacityProperty: true, visibilityProperty: true, contentVisibilityAuto: true };
  // A display:contents element has no box of its own, so its nearest boxed
  // ancestor is checked instead, and the element's own visibility separately.
  const BOX_OPTIONS = { opacityProperty: true, contentVisibilityAuto: true };
  const NO_OVERFLOW_DISPLAYS = new Set(["inline", "contents", "none"]);
  // What a table's rows and the groups of them are.
  const ROW_DISPLAYS = new Set(["table-row", "table-row-group", "table-header-group", "table-footer-group"]);

  // The ways scroll animations hide content until it is in view. Only text
  // hidden in these ways alone is worth centring; display:none,
  // visibility:hidden and closed <details> wait for a click, not a position.
  const CENTRABLE_REASONS = new Set([
    "opacity:0",
    "near-zero opacity",
    "outside the page",
    "clipped",
    "too small to see",
    "content-visibility:auto",
  ]);

  // Element -> { atLoad: true | false | null, later: boolean }. atLoad is null
  // for elements that weren't in the page yet when it finished loading.
  const seen = new Map();
  let scrollTarget = null;
  // Elements centreNext() has already tried, or found to have no box.
  const centred = new Set();
  // The static candidates passed to watchStatic(): "tag|text" keys (text with
  // whitespace removed) to candidate indexes, and each candidate's own key.
  let staticWanted = new Map();
  let staticKeys = [];
  let staticTags = new Set();
  let staticCount = 0;
  let longestStaticText = 0;
  // For each candidate, the text elements of every live element with the
  // same tag and text, as matched at load by matchStatic().
  let staticCopies = [];

  // A carousel can show a candidate's text and take it away again before
  // the first check or between two checks, which two snapshots would call
  // hidden. So from watchStatic() until finish(), the live copies of every
  // candidate are tracked as they appear, and checked every
  // WATCH_INTERVAL_MS and whenever nodes are added.
  const WATCH_INTERVAL_MS = 250;
  // For each candidate, the live elements with its tag and text.
  let watchedCopies = [];
  // For each candidate, the page time any copy was first visible, or null.
  let firstVisibleAt = [];
  // The page time of recordLoad(), the first check.
  let firstCheckAt = null;
  let watching = false;
  let watchTimer = null;
  let watchObserver = null;
  let sampleQueued = false;
  let watchSamples = 0;
  let watchError = null;
  let hasPainted = false;
  // Visible text elements on an image or a gradient of several colours,
  // whose contrast with what's behind them can't be judged from styles.
  const unjudged = new Set();

  // Closed shadow roots, by host, that render.py found through the DevTools
  // protocol and passed in. Neither the page's scripts nor element.shadowRoot
  // can reach them, but the browser draws them like any other.
  const closedRoots = new Map();
  // Text elements with text of their own written straight into a shadow root.
  const shadowOwned = new Set();
  // Elements that hold a frame -> whether any check saw their box.
  const frameOwners = new Map();
  const FRAME_OWNER_TAGS = new Set(["iframe", "frame", "object", "embed"]);

  // What the script reads of a page's elements, by keys no page can take. A
  // <form>'s fields stand in for its own properties and methods of the same
  // name, in this world too, so form.parentNode can be the field named
  // parentNode, where form[its.parentNode] never is.
  const its = {};
  for (const name of [
    "assignedSlot",
    "checkVisibility",
    "childNodes",
    "children",
    "clientHeight",
    "clientLeft",
    "clientTop",
    "clientWidth",
    "closest",
    "compareDocumentPosition",
    "currentCSSZoom",
    "getAnimations",
    "getAttribute",
    "getBoundingClientRect",
    "getClientRects",
    "getRootNode",
    "hasAttribute",
    "isConnected",
    "localName",
    "matches",
    "nodeType",
    "offsetHeight",
    "offsetWidth",
    "parentElement",
    "parentNode",
    "querySelector",
    "querySelectorAll",
    "removeAttribute",
    "scrollBy",
    "scrollHeight",
    "scrollIntoView",
    "scrollLeft",
    "scrollTo",
    "scrollTop",
    "scrollWidth",
    "setAttribute",
    "shadowRoot",
    "style",
    "textContent",
  ]) {
    its[name] = Symbol(name);
    for (const { prototype } of [Node, Element, HTMLElement, SVGElement, MathMLElement, Text, Document, DocumentFragment]) {
      const property = Object.getOwnPropertyDescriptor(prototype, name);
      if (property !== undefined) Object.defineProperty(prototype, its[name], property);
    }
  }

  function shadowRootOf(element) {
    return element[its.shadowRoot] ?? closedRoots.get(element) ?? null;
  }

  // Whether a <select> shows its choices in a list on the page. One that
  // takes several choices and has a size of 1 says how many are picked.
  function showsList(select) {
    return select.size > 1 || (select.multiple && select.size !== 1);
  }

  // The element a text node is the own text of: its parent, or the host of
  // the shadow root it's written straight into. A <select>'s options have no
  // boxes of their own until it opens, so their text is the <select>'s, unless
  // it shows them in a list.
  function ownerOf(node) {
    const parent = node[its.parentNode];
    if (parent instanceof ShadowRoot) return parent.host;
    if (!(parent instanceof Element)) return null;
    const select = parent[its.closest]("select");
    if (select === null) return parent;
    return (showsList(select) ? parent[its.closest]("option") : null) ?? select;
  }

  // A node's parent in the tree the browser lays out and paints: the slot it
  // is assigned to, the host of the shadow root it's in, or its parent.
  function flatParent(node) {
    const slot = node[its.assignedSlot];
    if (slot !== null && slot !== undefined) return slot;
    const parent = node[its.parentNode];
    if (parent instanceof ShadowRoot) return parent.host;
    return parent instanceof Element ? parent : null;
  }

  // element.closest(selector), carried on out of each shadow root to its host.
  function composedClosest(element, selector) {
    for (let node = element; node !== null; ) {
      const match = node[its.closest](selector);
      if (match !== null) return match;
      const root = node[its.getRootNode]();
      node = root instanceof ShadowRoot ? root.host : null;
    }
    return null;
  }

  // The text nodes that are element's own text, its shadow root's included.
  function ownTextNodes(element) {
    if (element[its.localName] === "select") return textNodesIn(element).filter((node) => ownerOf(node) === element);
    if (element[its.localName] === "option") return textNodesIn(element);
    const nodes = [];
    const shadow = shadowRootOf(element);
    for (const parent of shadow === null ? [element] : [shadow, element]) {
      for (const child of parent[its.childNodes]) {
        if (child[its.nodeType] === Node.TEXT_NODE) nodes.push(child);
      }
    }
    return nodes;
  }

  function textNodesIn(element) {
    const nodes = [];
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    while (walker.nextNode() !== null) nodes.push(walker.currentNode);
    return nodes;
  }

  // Calls visit for root and every element and text node under it, going
  // into each shadow root right after its host, as a reader meets them.
  function forEachComposed(root, visit) {
    const show = NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT;
    const walkers = [document.createTreeWalker(root, show)];
    const enter = (node) => {
      visit(node);
      if (node[its.nodeType] !== Node.ELEMENT_NODE) return;
      const shadow = shadowRootOf(node);
      if (shadow !== null) walkers.push(document.createTreeWalker(shadow, show));
    };
    if (root[its.nodeType] === Node.ELEMENT_NODE) enter(root);
    while (walkers.length > 0) {
      const node = walkers[walkers.length - 1].nextNode();
      if (node === null) walkers.pop();
      else enter(node);
    }
  }

  // Every element with text of its own under root, shadow roots included,
  // and every element holding a frame, in the order a reader meets them.
  function readTree(root = document.body) {
    const elements = [];
    const owners = [];
    if (root === null) return { elements, owners };
    const accepted = new Set();
    const rejected = new Set();
    forEachComposed(root, (node) => {
      if (node[its.nodeType] === Node.ELEMENT_NODE) {
        if (FRAME_OWNER_TAGS.has(node[its.localName])) owners.push(node);
        return;
      }
      const owner = ownerOf(node);
      if (owner === null || rejected.has(owner) || node.data.trim() === "") return;
      if (!accepted.has(owner)) {
        if (composedClosest(owner, EXCLUDED) !== null) {
          rejected.add(owner);
          return;
        }
        accepted.add(owner);
        elements.push(owner);
      }
      if (node[its.parentNode] instanceof ShadowRoot) shadowOwned.add(owner);
    });
    return { elements, owners };
  }

  function collectTextElements(root = document.body) {
    return readTree(root).elements;
  }

  // Filters that leave text as readable as it was.
  const HARMLESS_FILTERS = /^(?:none|(?:(?:drop-shadow\((?:[^()]|\([^()]*\))*\)|grayscale\([^()]*\))\s*)+)$/;

  // Whether element, or something it's in, is turned out of the plane of the
  // page, as a box has to be to show its back.
  function turnedInDepth(element, style) {
    for (let node = element; node !== null; node = flatParent(node)) {
      const { transform, rotate } = style(node);
      if (transform.startsWith("matrix3d(") || rotate.includes(" ")) return true;
    }
    return false;
  }

  // One pass caches computed styles and box geometry, which don't change
  // while a single check runs.
  function newPass() {
    const styles = new Map();
    const boxes = new Map();
    const style = (element) => {
      let value = styles.get(element);
      if (value === undefined) {
        value = getComputedStyle(element);
        styles.set(element, value);
      }
      return value;
    };
    const rootStyle = style(document.documentElement);
    const bodyOverflowGoesToViewport = rootStyle.overflowX === "visible" && rootStyle.overflowY === "visible";
    const box = (element) => {
      let value = boxes.get(element);
      if (value === undefined) {
        value = describeBox(element, style(element), bodyOverflowGoesToViewport && element === document.body, columns, matrix(element));
        boxes.set(element, value);
      }
      return value;
    };
    // The columns and column groups of a table: they paint behind its cells
    // and can collapse them, and have no boxes that hit testing finds.
    const columnsCache = new Map();
    const columns = (table) => {
      let value = columnsCache.get(table);
      if (value === undefined) {
        value = [...table[its.children]]
          .filter((child) => style(child).display.startsWith("table-column"))
          .flatMap((child) => [child, ...child[its.children]]);
        columnsCache.set(table, value);
      }
      return value;
    };
    // Fixed and sticky elements, dialogs and open popovers stay where they
    // are on screen while the page scrolls under them, and so does whatever
    // is inside one. The nearest of element and its ancestors that is one,
    // or null.
    const pinCache = new Map();
    const pin = (element) => {
      let value = pinCache.get(element);
      if (value === undefined) {
        const position = style(element).position;
        if (position === "fixed" || position === "sticky" || element[its.localName] === "dialog" || isOpenPopover(element)) {
          value = element;
        } else {
          const parent = flatParent(element);
          value = parent === null ? null : pin(parent);
        }
        pinCache.set(element, value);
      }
      return value;
    };
    // Whether element is in a scroller that has a group of markers, where a
    // ::scroll-marker box of its own would be.
    const markedCache = new Map();
    const marked = (element) => {
      let value = markedCache.get(element);
      if (value === undefined) {
        const parent = flatParent(element);
        value = (style(element).scrollMarkerGroup ?? "none") !== "none" || (parent !== null && marked(parent));
        markedCache.set(element, value);
      }
      return value;
    };
    // element's ::before and ::after boxes, those it has that hit testing can
    // find, the ::backdrop of an open modal dialog or popover, and any other
    // box the browser makes for it that could be painted over text: what each
    // paints, whether it's fixed or sticky, whether it's drawn under
    // element's own text, and whether it's one of the others, whose place
    // among what's painted the styles don't say.
    const generatedCache = new Map();
    const generated = (element) => {
      let value = generatedCache.get(element);
      if (value === undefined) {
        value = (element[its.matches](":modal, :popover-open") ? ["::before", "::after", "::backdrop"] : ["::before", "::after"])
          .map((name) => [name, getComputedStyle(element, name)])
          .filter(
            ([name, s]) =>
              s.display !== "none" &&
              s.display !== "contents" &&
              s.visibility === "visible" &&
              (name === "::backdrop" ||
                (s.content !== "none" && s.content !== "normal" && s.pointerEvents !== "none")),
          )
          .map(([name, s]) => ({
            name,
            paint: paintThrough(anyPaint(s), parseFloat(s.opacity)),
            letters: hasLetters(s),
            pinned: s.position === "fixed" || s.position === "sticky",
            underneath: name === "::backdrop" || parseFloat(s.zIndex) < 0,
            style: s,
            other: false,
          }))
          .concat(otherBoxes(element, style(element), marked));
        generatedCache.set(element, value);
      }
      return value;
    };
    // The innermost open modal dialog element is in, itself included, or null.
    const modalCache = new Map();
    const modal = (element) => {
      let value = modalCache.get(element);
      if (value === undefined) {
        const parent = flatParent(element);
        if (element[its.matches](":modal")) value = element;
        else value = parent === null ? null : modal(parent);
        modalCache.set(element, value);
      }
      return value;
    };
    // The open modal dialogs, and what paintersIn() finds in them, in
    // elements with the inert attribute and in the whole page. Each is
    // looked for once, and only when a check needs it.
    const once = (find) => {
      let value;
      return () => (value ??= find());
    };
    const inEveryRoot = (selector) => everyRootAndElement().roots.flatMap((root) => [...root.querySelectorAll(selector)]);
    const modals = once(() => inEveryRoot(":modal"));
    const modalPainters = once(() => paintersIn(modals(), pass));
    const inertPainters = once(() => paintersIn(inEveryRoot("[inert]"), pass, true));
    // The backdrops of the open popovers that paint something. The pointer
    // goes through them to what they cover.
    const popoverBackdrops = once(() =>
      inEveryRoot(":popover-open").flatMap((node) =>
        generated(node)
          .filter(({ name, paint }) => name === "::backdrop" && paint !== null)
          .map((box) => ({ node, paint: box.paint, rect: generatedRect(node, box, pass) })),
      ),
    );
    const pagePainters = once(() => paintersIn([document.documentElement], pass));
    // The animations running on element and on what it's inside. A
    // transition moves once from one style to another, and an animation tied
    // to scrolling stays where it is while the page does, so neither counts.
    // They're asked for once for each document or shadow root, since asking
    // an element for its own looks through every animation on the page.
    const runningIn = new Map();
    const running = (root) => {
      let value = runningIn.get(root);
      if (value === undefined) {
        value = new Map();
        for (const animation of root.getAnimations()) {
          const effect = animation.effect;
          if (animation.playState !== "running" || animation.timeline !== document.timeline) continue;
          if (animation instanceof CSSTransition || effect === null || effect.pseudoElement !== null) continue;
          value.set(effect.target, [...(value.get(effect.target) ?? []), animation]);
        }
        runningIn.set(root, value);
      }
      return value;
    };
    const animationCache = new Map();
    const animations = (element) => {
      let value = animationCache.get(element);
      if (value === undefined) {
        const own = running(element[its.getRootNode]()).get(element) ?? [];
        const parent = flatParent(element);
        const outer = parent === null ? [] : animations(parent);
        value = own.length === 0 ? outer : outer.concat(own);
        animationCache.set(element, value);
      }
      return value;
    };
    // Whether element, or something it's in, sets its text in columns.
    const columnedCache = new Map();
    const inColumns = (element) => {
      let value = columnedCache.get(element);
      if (value === undefined) {
        const { columnCount, columnWidth } = style(element);
        const parent = flatParent(element);
        value = columnCount !== "auto" || columnWidth !== "auto" || (parent !== null && inColumns(parent));
        columnedCache.set(element, value);
      }
      return value;
    };
    // Whether an animation tied to how far something is scrolled, rather than
    // to time, runs on element or on something it's in.
    const tiedIn = new Map();
    const tied = (element) => {
      for (let node = element; node !== null; node = flatParent(node)) {
        const root = node[its.getRootNode]();
        let targets = tiedIn.get(root);
        if (targets === undefined) {
          const scrolled = root.getAnimations().filter(({ timeline }) => timeline !== null && timeline !== document.timeline);
          targets = new Set(scrolled.map(({ effect }) => (effect === null || effect.pseudoElement !== null ? null : effect.target)));
          tiedIn.set(root, targets);
        }
        if (targets.has(node)) return true;
      }
      return false;
    };
    // Whether element or something it's in is painted in a way that makes its
    // text's colours no guide to what shows: through a filter, a mask or a
    // blend, or with its back to the reader.
    const repaintCache = new Map();
    const repainted = (element) => {
      let value = repaintCache.get(element);
      if (value === undefined) {
        const s = style(element);
        const parent = flatParent(element);
        value =
          !HARMLESS_FILTERS.test(s.filter) ||
          s.maskImage !== "none" ||
          (s.webkitMaskBoxImageSource ?? "none") !== "none" ||
          s.mixBlendMode !== "normal" ||
          (s.backfaceVisibility === "hidden" && turnedInDepth(element, style)) ||
          (parent !== null && repainted(parent));
        repaintCache.set(element, value);
      }
      return value;
    };
    // Whether element is an inline box broken in two by a block in it. Its
    // background is painted behind its words before the block and after it,
    // never behind the block, though the browser says its box is there too.
    const brokenCache = new Map();
    const broken = (element) => {
      let value = brokenCache.get(element);
      if (value === undefined) {
        const s = style(element);
        value = (s.display === "inline" || s.display === "contents") && holdsBlock(element);
        brokenCache.set(element, value);
      }
      return value;
    };
    const holdsBlock = (element) =>
      flatChildren(element).some((child) => isBlock(style(child)) || broken(child)) ||
      ["::before", "::after"].some((name) => {
        const s = getComputedStyle(element, name);
        return s.content !== "none" && s.content !== "normal" && isBlock(s);
      });
    // Everything that turns, resizes or slants element, itself and what it's
    // in, as one matrix, or null when nothing does. What's turned in depth is
    // drawn flat onto the box it's in, unless that box keeps its depth.
    const matrixCache = new Map();
    const matrix = (element) => {
      let value = matrixCache.get(element);
      if (value === undefined) {
        const parent = flatParent(element);
        value = parent === null ? null : matrix(parent);
        const own = ownMatrix(element, style(element));
        if (own !== null) {
          if (!own.is2D && !(parent !== null && keepsDepth(style(parent)))) own.m13 = own.m23 = own.m33 = own.m43 = 0;
          value = value === null ? own : value.multiply(own);
        }
        matrixCache.set(element, value);
      }
      return value;
    };
    // The text nodes a CSS highlight colours, which no style of an element says.
    const highlighted = once(highlightedTexts);
    // The nearest of element and its ancestors whose background is cut to
    // the shape of the letters in it, and so paints them, or null.
    const lettersCache = new Map();
    const paintsLetters = (element) => {
      let value = lettersCache.get(element);
      if (value === undefined) {
        const s = style(element);
        const parent = flatParent(element);
        if (/\btext\b/.test(s.backgroundClip)) value = element;
        else value = parent === null ? null : paintsLetters(parent);
        lettersCache.set(element, value);
      }
      return value;
    };
    const viewport = describeViewport(style);
    const pass = {
      style,
      box,
      columns,
      pin,
      generated,
      animations,
      tied,
      inColumns,
      viewport,
      repainted,
      broken,
      matrix,
      highlighted,
      paintsLetters,
      modal,
      modals,
      modalPainters,
      popoverBackdrops,
      inertPainters,
      pagePainters,
    };
    // Nobody gets back to what a page went past before it was locked, unless closing a banner lets it go.
    if (scrolledAtFirst > 0 && !viewport.scrollsY && !bannerUp(pass)) {
      const top = scrolledAtFirst - window.scrollY;
      pass.viewport = { ...viewport, reachY: [Math.max(top, 0), viewport.height], pageY: [top, Infinity] };
    }
    return pass;
  }

  // The styles name, ::selection or ::target-text, gives element's text when
  // a rule of the page's gives it colours of its own there, or null. With no
  // such rule the browser marks the text in a colour it can be read on.
  function recolouredBy(name, element, pass) {
    const own = pass.style(element);
    const s = getComputedStyle(element, name);
    const ink = ["color", "webkitTextFillColor", "textShadow"];
    return transparent(s.backgroundColor) && ink.every((property) => s[property] === own[property]) ? null : s;
  }

  // Whether some of element's own text is selected, which a script can do.
  function selected(element) {
    if (document.getSelection()?.type !== "Range") return false;
    const root = element[its.getRootNode]();
    if (element[its.localName] === "textarea") return root.activeElement === element && element.selectionStart < element.selectionEnd;
    const selection = root.getSelection?.() ?? document.getSelection();
    return ownTextNodes(element).some((node) => selection.containsNode(node, true));
  }

  // Whether some of element's own text is selected, and drawn in colours of its own for it.
  function recolouredWhenSelected(element, pass) {
    return selected(element) && recolouredBy("::selection", element, pass) !== null;
  }

  // The keys and values of a map or set the browser keeps, or none for null.
  // Firefox refuses an extension the iterators of the page's own.
  function entriesOf(collection) {
    const entries = [];
    collection?.forEach((value, key) => entries.push([key, value]));
    return entries;
  }

  // The parts of the page's text that its CSS highlights reach, by text node,
  // each as where in it the part starts and ends.
  // shortcut: the first MAX_HIGHLIGHTS ranges that go past one text node, as
  // each is walked.
  const MAX_HIGHLIGHTS = 200;
  function highlightedTexts() {
    const texts = new Map();
    let walked = 0;
    const reach = (node, from, to) => {
      if (from >= to) return;
      if (!texts.has(node)) texts.set(node, []);
      texts.get(node).push([from, to]);
    };
    const ranges = entriesOf(CSS.highlights).flatMap(([, highlight]) => entriesOf(highlight).map(([, range]) => range));
    for (const { startContainer, startOffset, endContainer, endOffset } of ranges) {
      if (startContainer === endContainer && startContainer[its.nodeType] === Node.TEXT_NODE) {
        reach(startContainer, startOffset, Math.min(endOffset, startContainer.length));
        continue;
      }
      walked += 1;
      if (walked > MAX_HIGHLIGHTS) continue;
      const range = new Range();
      try {
        range.setStart(startContainer, startOffset);
        range.setEnd(endContainer, endOffset);
      } catch {
        // A StaticRange the page has changed under, which a browser draws nothing for.
        continue;
      }
      const walker = document.createTreeWalker(range.commonAncestorContainer, NodeFilter.SHOW_TEXT);
      for (let node = walker.currentNode; node !== null; node = walker.nextNode()) {
        if (node[its.nodeType] !== Node.TEXT_NODE || !range.intersectsNode(node)) continue;
        reach(node, node === range.startContainer ? range.startOffset : 0, node === range.endContainer ? range.endOffset : node.length);
      }
    }
    return texts;
  }

  // What an element styled s does to the shape and size of what's in it, or
  // null when it does nothing. Transforms leave an element alone that has no
  // box of its own or is part of a line of text, and an SVG drawing resizes
  // what's in it to fit its box, and can stretch it.
  function ownMatrix(element, s) {
    const drawing = element instanceof SVGElement;
    let own = null;
    if (s.display !== "contents" && (s.display !== "inline" || drawing)) {
      const { transform, rotate, scale } = s;
      if (transform !== "none" || rotate !== "none" || scale !== "none") {
        const [wide = 1, high = wide, deep = 1] = scale === "none" ? [] : scale.split(" ").map(Number);
        own = new DOMMatrix().rotateAxisAngle(...axisAndAngle(rotate)).scale(wide, high, deep).multiply(new DOMMatrix(transform));
      }
    }
    if (!(element instanceof SVGSVGElement)) return own;
    if (element.ownerSVGElement === null) {
      const fitted = element.getCTM();
      return fitted === null ? own : (own ?? new DOMMatrix()).multiply(fitted);
    }
    // A drawing within another one says only where all of it ends up, its own transform included.
    const [outside, inside] = [element[its.parentNode].getScreenCTM?.(), element.getScreenCTM()];
    return outside && inside ? DOMMatrix.fromMatrix(outside).inverse().multiply(inside) : own;
  }

  // The axis and the angle of a rotate property: none, 9deg, x 9deg or 1 1 0 9deg.
  function axisAndAngle(rotate) {
    const parts = rotate.split(" ");
    const angle = parseFloat(parts.pop()) || 0;
    if (parts.length === 3) return [...parts.map(Number), angle];
    return [...["x", "y", "z"].map((axis) => Number(axis === (parts[0] ?? "z"))), angle];
  }

  // Whether what's in a box styled s, turned in depth, keeps its place there.
  // Any style that has the box painted as one thing makes it flat.
  function keepsDepth(s) {
    return (
      s.transformStyle === "preserve-3d" &&
      !/hidden|scroll|auto/.test(s.overflow) &&
      parseFloat(s.opacity) === 1 &&
      s.filter === "none" &&
      s.backdropFilter === "none" &&
      s.clip === "auto" &&
      s.clipPath === "none" &&
      s.maskImage === "none" &&
      s.mixBlendMode === "normal" &&
      s.isolation === "auto" &&
      s.contentVisibility === "visible" &&
      !/paint|strict|content/.test(s.contain)
    );
  }

  // How wide the letters of element's text are drawn, as a part of what they'd
  // be by themselves. Upright ones in a column can share the room of one.
  function widthInColumn(element, s) {
    if (s.textCombineUpright !== "all" || !s.writingMode.startsWith("vertical")) return 1;
    const ruler = rulerFor(s);
    let widest = 0;
    for (const { data } of ownTextNodes(element)) {
      widest = Math.max(widest, ruler?.measureText(data.replace(/\s+/g, " ").trim()).width ?? 0);
    }
    const room = parseFloat(s.fontSize) * UPRIGHT_ROOM;
    return widest > room ? room / widest : 1;
  }

  // Whether what turns, resizes or squeezes element leaves its letters streaks,
  // or too small to make out one way or the other.
  function squashed(element, pass) {
    const s = pass.style(element);
    const size = parseFloat(s.fontSize) * (element[its.currentCSSZoom] ?? 1);
    const width = widthInColumn(element, s);
    const matrix = pass.matrix(element);
    if (matrix === null && width === 1) return size < MIN_LETTER_PX;
    const { m11, m12, m21, m22 } = matrix ?? { m11: 1, m12: 0, m21: 0, m22: 1 };
    // The two lengths a circle's axes come out at, by their product and the sum of their squares.
    const area = width * Math.abs(m11 * m22 - m12 * m21);
    const spread = width * width * (m11 * m11 + m12 * m12) + m21 * m21 + m22 * m22;
    if (area < (spread * MIN_LETTER_SHAPE) / (1 + MIN_LETTER_SHAPE * MIN_LETTER_SHAPE)) return true;
    const shorter = Math.sqrt((spread - Math.sqrt(Math.max(spread * spread - 4 * area * area, 0))) / 2);
    return size * shorter < MIN_LETTER_PX;
  }

  // Whether rect, a box of element's own text, is of letters too small to make
  // out for a reason its styles don't say, such as a drawing's own scale or a
  // font that font-size-adjust shrinks. Text on a slant has a larger box.
  function drawnSmall(element, rect, pass) {
    const s = pass.style(element);
    const thick = s.writingMode === "horizontal-tb" ? rect.height : rect.width;
    if (thick >= SMALL_LINE_PX || drawnByBrowser(element)) return false;
    const line = rulerFor(s)?.measureText("x");
    if (line === undefined) return false;
    return (parseFloat(s.fontSize) * thick) / (line.fontBoundingBoxAscent + line.fontBoundingBoxDescent) < MIN_LETTER_PX;
  }

  function isOpenPopover(element) {
    try {
      return element[its.matches](":popover-open");
    } catch (error) {
      // A browser without popovers has none open.
      return false;
    }
  }

  function createsFixedContainingBlock(s) {
    if (s.display === "inline") return false;
    return (
      s.transform !== "none" ||
      s.translate !== "none" ||
      s.rotate !== "none" ||
      s.scale !== "none" ||
      s.perspective !== "none" ||
      s.transformStyle === "preserve-3d" ||
      s.filter !== "none" ||
      s.backdropFilter !== "none" ||
      s.contentVisibility === "auto" ||
      /\b(paint|layout|strict|content)\b/.test(s.contain) ||
      /\b(transform|translate|rotate|scale|perspective|filter|contain)\b/.test(s.willChange)
    );
  }

  function isTable(s) {
    return s.display === "table" || s.display === "inline-table";
  }

  // Whether the browser draws nothing of element past its box whatever its
  // overflow: an SVG drawing with no width or no height, or a table's cell in
  // a collapsed column.
  function cutToItsBox(element, s, columns) {
    if (element[its.localName] === "svg") return element[its.clientWidth] === 0 || element[its.clientHeight] === 0;
    if (s.display !== "table-cell" || element[its.clientWidth] !== 0) return false;
    let table = flatParent(element);
    while (table !== null && !isTable(getComputedStyle(table))) table = flatParent(table);
    return table !== null && columns(table).some((column) => getComputedStyle(column).visibility === "collapse");
  }

  // Whether what's in a box styled s starts from its right edge, and from its
  // bottom one, as text that runs right to left and a chat with its newest
  // line at the bottom do. Such a box scrolls back from there, in negative
  // numbers.
  function startsFromEnd(s) {
    const flex = s.display === "flex" || s.display === "inline-flex";
    const along = (s.direction === "rtl") !== (flex && s.flexDirection === "row-reverse");
    const down = s.writingMode.endsWith("-rl") !== (flex && s.flexDirection === "column-reverse");
    return s.writingMode === "horizontal-tb" ? { right: along, bottom: down } : { right: down, bottom: along };
  }

  // How far a reader can still move what's in a box towards its start edge
  // and away from it, when it scrolls by most in all and has scrolled by now.
  // A pixel more covers the browser's rounding.
  function scrollRoom(now, most, fromEnd) {
    return fromEnd ? [1 - now, most + now + 1] : [most - now + 1, now + 1];
  }

  // element's box before anything turns or resizes it, from its own corner,
  // with where a part of it is drawn on the screen and where a move in it
  // goes there, each the smallest upright rectangle it's in. Its middle is
  // the one point that stays in the middle.
  function asDrawn(element, matrix) {
    const rect = element[its.getBoundingClientRect]();
    const zoom = element[its.currentCSSZoom] ?? 1;
    const plain = !(element instanceof HTMLElement) || (matrix === null && zoom === 1);
    const [width, height] = plain ? [rect.width, rect.height] : [element[its.offsetWidth], element[its.offsetHeight]];
    const border = { left: 0, top: 0, right: width, bottom: height, width, height };
    const { m11, m12, m21, m22 } = (plain ? null : matrix) ?? { m11: 1, m12: 0, m21: 0, m22: 1 };
    const moved = ({ left, top, right, bottom }) => {
      const corners = [[left, top], [right, top], [left, bottom], [right, bottom]];
      const xs = corners.map(([x, y]) => zoom * (m11 * x + m21 * y));
      const ys = corners.map(([x, y]) => zoom * (m12 * x + m22 * y));
      return { left: Math.min(...xs), top: Math.min(...ys), right: Math.max(...xs), bottom: Math.max(...ys) };
    };
    const [x, y] = [rect.left + rect.width / 2, rect.top + rect.height / 2];
    const drawn = ({ left, top, right, bottom }) => {
      if (plain) return { left: rect.left + left, top: rect.top + top, right: rect.left + right, bottom: rect.top + bottom };
      const from = moved({ left: left - width / 2, top: top - height / 2, right: right - width / 2, bottom: bottom - height / 2 });
      return { left: x + from.left, top: y + from.top, right: x + from.right, bottom: y + from.bottom };
    };
    const turned = m11 <= 0 || m22 <= 0 || m12 !== 0 || m21 !== 0;
    return { border, turned, sideways: Math.abs(m12) > Math.abs(m11), drawn, moved };
  }

  function describeBox(element, s, overflowGoesToViewport, columns, matrix) {
    // An SVG drawing inline in the text still cuts off what's outside it. One inside another has no box of its own.
    const drawing = element[its.localName] === "svg" && element.ownerSVGElement === null;
    const appliesOverflow = !overflowGoesToViewport && (drawing || !NO_OVERFLOW_DISPLAYS.has(s.display));
    const paintContained = /\b(paint|strict|content)\b/.test(s.contain);
    const cut = appliesOverflow && cutToItsBox(element, s, columns);
    const axis = (value) => {
      // A drawing doesn't scroll: anything but visible cuts it off.
      if (cut || (drawing && value !== "visible")) return "clip";
      if (!appliesOverflow) return "none";
      if (value === "hidden" || value === "clip") return "clip";
      if (value === "auto" || value === "scroll") return "scroll";
      return paintContained ? "clip" : "none";
    };
    const fixedContainer = createsFixedContainingBlock(s);
    const info = {
      position: s.position,
      containsAbsolute: s.position !== "static" || fixedContainer,
      containsFixed: fixedContainer,
      overflowX: axis(s.overflowX),
      overflowY: axis(s.overflowY),
      fromEnd: startsFromEnd(s),
      padding: null,
      originX: 0,
      originY: 0,
      moves: null,
      clipRect: null,
      clipPathRect: null,
    };
    const hasClip = s.clip !== "" && s.clip !== "auto";
    const hasClipPath = s.clipPath !== "" && s.clipPath !== "none";
    if (info.overflowX !== "none" || info.overflowY !== "none" || hasClip || hasClipPath) {
      const { border, turned, sideways, drawn, moved } = asDrawn(element, matrix);
      const left = parseFloat(s.borderLeftWidth) || 0;
      const top = parseFloat(s.borderTopWidth) || 0;
      const padding = { left, top, right: left + element[its.clientWidth], bottom: top + element[its.clientHeight] };
      const clips = s.overflowX === "clip" || s.overflowY === "clip" || (paintContained && s.overflow === "visible");
      info.padding = drawn(clips && !cut ? letOut(s, border, padding) : padding);
      // The start edges of a box that's turned are on other sides, and how far it scrolls says enough there.
      const { [its.scrollLeft]: scrollLeft, [its.scrollTop]: scrollTop } = element;
      const start = turned ? null : drawn({ left: left - scrollLeft, top: top - scrollTop, right: left, bottom: top });
      info.originX = start?.left ?? -Infinity;
      info.originY = start?.top ?? -Infinity;
      const [up, down] = scrollRoom(scrollTop, element[its.scrollHeight] - element[its.clientHeight], info.fromEnd.bottom);
      const [leftward, rightward] = scrollRoom(scrollLeft, element[its.scrollWidth] - element[its.clientWidth], info.fromEnd.right);
      const room = moved({ left: -leftward, top: -up, right: rightward, bottom: down });
      info.moves = { up: -room.top, down: room.bottom, left: -room.left, right: room.right };
      if (sideways) [info.overflowX, info.overflowY] = [info.overflowY, info.overflowX];
      const clip = hasClip ? clipPropertyRect(s, border) : null;
      const clipPath = hasClipPath ? clipPathRect(s.clipPath, border) : null;
      info.clipRect = clip && drawn(clip);
      info.clipPathRect = clipPath && drawn(clipPath);
    }
    return info;
  }

  // How far what's in a box that clips without scrolling is drawn, which its
  // overflow-clip-margin says: to an edge of the box, its padding's unless
  // it names another, and so many pixels past it.
  function letOut(s, border, padding) {
    const margin = s.overflowClipMargin ?? "0px";
    const past = parseFloat(/[\d.]+(?=px)/.exec(margin)?.[0] ?? "0");
    const px = (side) => parseFloat(s[`padding${side}`]) || 0;
    let edge = padding;
    if (margin.includes("border-box")) edge = border;
    else if (margin.includes("content-box")) {
      edge = {
        left: padding.left + px("Left"),
        top: padding.top + px("Top"),
        right: padding.right - px("Right"),
        bottom: padding.bottom - px("Bottom"),
      };
    }
    return { left: edge.left - past, top: edge.top - past, right: edge.right + past, bottom: edge.bottom + past };
  }

  // The legacy clip property, which applies only to absolutely positioned boxes.
  function clipPropertyRect(s, border) {
    if (s.position !== "absolute" && s.position !== "fixed") return null;
    const match = /^rect\(([^)]*)\)$/.exec(s.clip);
    if (match === null) return null;
    const parts = match[1].split(/[\s,]+/).filter((part) => part !== "");
    if (parts.length !== 4) return null;
    const value = (part, whenAuto) => (part === "auto" ? whenAuto : parseFloat(part));
    const top = value(parts[0], 0);
    const right = value(parts[1], border.width);
    const bottom = value(parts[2], border.height);
    const left = value(parts[3], 0);
    if ([top, right, bottom, left].some(Number.isNaN)) return null;
    return { left: border.left + left, top: border.top + top, right: border.left + right, bottom: border.top + bottom };
  }

  // inset() and zero-radius circles or ellipses, the shapes used to hide
  // text. Any other shape is treated as not clipping.
  function clipPathRect(value, border) {
    const inset = /^inset\(([^)]*)\)/.exec(value);
    if (inset !== null) {
      const parts = inset[1].split(/\s+round\s+/)[0].trim().split(/\s+/);
      if (parts[0] === "" || parts.length > 4) return null;
      const [top, right = top, bottom = top, left = right] = parts;
      const length = (part, size) => {
        if (part.endsWith("%")) return (parseFloat(part) / 100) * size;
        if (part.endsWith("px") || part === "0") return parseFloat(part);
        return NaN;
      };
      const t = length(top, border.height);
      const r = length(right, border.width);
      const b = length(bottom, border.height);
      const l = length(left, border.width);
      if ([t, r, b, l].some(Number.isNaN)) return null;
      return { left: border.left + l, top: border.top + t, right: border.right - r, bottom: border.bottom - b };
    }
    if (/^(circle|ellipse)\(\s*0(px|%)?[\s)]/.test(value)) {
      return { left: border.left, top: border.top, right: border.left, bottom: border.top };
    }
    return null;
  }

  // How far down the page already was at loupe's first look.
  let scrolledAtFirst = 0;

  // The part of the viewport's coordinate space a reader can scroll to.
  function describeViewport(style) {
    const root = document.documentElement;
    const rootStyle = style(root);
    let overflowX = rootStyle.overflowX;
    let overflowY = rootStyle.overflowY;
    if (overflowX === "visible" && overflowY === "visible" && document.body !== null) {
      const bodyStyle = style(document.body);
      overflowX = bodyStyle.overflowX;
      overflowY = bodyStyle.overflowY;
    }
    const scroller = document.scrollingElement || root;
    const width = scroller[its.clientWidth];
    const height = scroller[its.clientHeight];
    const locksX = overflowX === "hidden" || overflowX === "clip";
    const locksY = overflowY === "hidden" || overflowY === "clip";
    const pageX = rootStyle.direction === "rtl" ? [-Infinity, width - window.scrollX] : [-window.scrollX, Infinity];
    // What a reader could scroll down to if the page weren't kept from scrolling, as a script still can.
    const pageY = [-window.scrollY, Infinity];
    const reachX = locksX ? [0, width] : pageX;
    const reachY = locksY ? [0, height] : pageY;
    return { width, height, scrollsX: !locksX, scrollsY: !locksY, reachX, reachY, pageY };
  }

  // How wide and high a part of a line of text has to show for it to be read.
  // The line can run either way, and the edge of one, with no width, has only
  // its height to say how thick it is.
  function leastShown({ left, right, top, bottom }) {
    const [width, height] = [right - left, bottom - top];
    const thick = width > 0 ? Math.min(width, height) : height;
    const [across, down] = [width, height].map((side) =>
      Math.max(Math.min(side * MIN_SHOWN_PART, thick * MAX_SHOWN_HEIGHTS), MIN_READABLE_PX),
    );
    return { across, down };
  }

  const LEAST_BOX = { across: MIN_READABLE_PX, down: MIN_READABLE_PX };

  // Follows one rectangle of element's text up through everything that can
  // clip it, or with ownBox, element's own box, which its own overflow
  // doesn't clip. Returns why a reader can't see it, or null when enough of
  // it shows, wherever a scrolling box can bring it, or with asScrolled,
  // where each scrolling box has it now. least is how much of it is enough.
  function reach(element, rect, pass, { ownBox = false, asScrolled = false, least = LEAST_BOX } = {}) {
    let x0 = rect.left;
    let x1 = rect.right;
    let y0 = rect.top;
    let y1 = rect.bottom;
    const clipTo = (r) => {
      x0 = Math.max(x0, r.left);
      x1 = Math.min(x1, r.right);
      y0 = Math.max(y0, r.top);
      y1 = Math.min(y1, r.bottom);
    };
    const tooSmall = () => x1 - x0 < least.across || y1 - y0 < least.down;

    // Overflow clipping only reaches a box through its containing blocks: an
    // absolutely positioned box escapes overflow:hidden on unpositioned
    // ancestors, and a fixed one escapes everything but transformed ancestors.
    let flow = "static";
    let start = element;
    if (ownBox) {
      const own = pass.box(element);
      if (own.clipRect !== null) clipTo(own.clipRect);
      if (own.clipPathRect !== null) clipTo(own.clipPathRect);
      if (tooSmall()) return "clipped";
      flow = own.position === "absolute" || own.position === "fixed" ? own.position : "static";
      start = flatParent(element);
    }
    for (let node = start; node !== null && node !== document.documentElement; node = flatParent(node)) {
      const box = pass.box(node);
      const contains = flow === "fixed" ? box.containsFixed : flow === "absolute" ? box.containsAbsolute : true;
      if (contains) {
        if (box.overflowX === "clip" || (asScrolled && box.overflowX === "scroll")) {
          x0 = Math.max(x0, box.padding.left);
          x1 = Math.min(x1, box.padding.right);
        } else if (box.overflowX === "scroll") {
          // Content before a scroll container's start edge can't be scrolled
          // to. Anything else can be brought as near as the container scrolls.
          if (!box.fromEnd.right && x1 <= box.originX) return "outside the page";
          x0 = Math.max(x0 - box.moves.left, box.padding.left);
          x1 = Math.min(x1 + box.moves.right, box.padding.right);
        }
        if (box.overflowY === "clip" || (asScrolled && box.overflowY === "scroll")) {
          y0 = Math.max(y0, box.padding.top);
          y1 = Math.min(y1, box.padding.bottom);
        } else if (box.overflowY === "scroll") {
          if (!box.fromEnd.bottom && y1 <= box.originY) return "outside the page";
          y0 = Math.max(y0 - box.moves.up, box.padding.top);
          y1 = Math.min(y1 + box.moves.down, box.padding.bottom);
        }
        flow = box.position === "absolute" || box.position === "fixed" ? box.position : "static";
      }
      if (box.clipRect !== null) clipTo(box.clipRect);
      if (box.clipPathRect !== null) clipTo(box.clipPathRect);
      if (tooSmall()) return "clipped";
    }

    const viewport = pass.viewport;
    if (flow === "fixed") {
      clipTo({ left: 0, top: 0, right: viewport.width, bottom: viewport.height });
    } else {
      const [left, right] = viewport.reachX;
      const [top, bottom] = viewport.reachY;
      clipTo({ left, right, top, bottom });
    }
    return tooSmall() ? "outside the page" : null;
  }

  // The boxes of a text node's text, without the white space around it,
  // that are big enough to read.
  function textBoxes(node) {
    const start = node.data.search(/\S/);
    if (start === -1) return [];
    const end = node.data.length - /\s*$/.exec(node.data)[0].length;
    const range = document.createRange();
    range.setStart(node, start);
    range.setEnd(node, end);
    return Array.from(range.getClientRects()).filter(
      (rect) => rect.width >= MIN_READABLE_PX && rect.height >= MIN_READABLE_PX,
    );
  }

  // Form controls whose text the browser draws in boxes no script can ask
  // about, so it's judged by the control's own box.
  // An <option> outside a <select> shows nothing.
  function drawnByBrowser(element) {
    const name = element[its.localName];
    return name === "select" || name === "textarea" || (name === "option" && element[its.closest]("select") !== null);
  }

  // Whether a <textarea> has room inside its padding for a few letters big
  // enough to make out. Its first line starts at the top, so half of one shows
  // the upper half of its letters.
  function hasRoomForText(textarea) {
    const s = getComputedStyle(textarea);
    const before = parseFloat(s.direction === "rtl" ? s.paddingRight : s.paddingLeft);
    const size = parseFloat(s.fontSize);
    return (
      size >= MIN_READABLE_PX &&
      textarea[its.clientWidth] - before >= size &&
      textarea[its.clientHeight] - parseFloat(s.paddingTop) >= size / 2
    );
  }

  // Whether a <textarea> holds text out of its box where no one can scroll to
  // it. Which part of the text that is can't be told, so all of it counts.
  function cutsOffText(textarea, s) {
    const size = parseFloat(s.fontSize);
    const stuck = (overflow) => overflow === "hidden" || overflow === "clip";
    const indent = parseFloat(s.textIndent) * (s.textIndent.endsWith("%") ? textarea[its.clientWidth] / 100 : 1);
    return (
      -indent >= textarea[its.clientWidth] ||
      (stuck(s.overflowY) && textarea[its.scrollHeight] - textarea[its.clientHeight] > size) ||
      (stuck(s.overflowX) && textarea[its.scrollWidth] - textarea[its.clientWidth] > size)
    );
  }

  // Whether a script, or a reader typing, has put other text in a <textarea>
  // than the text it came with, which stays in the page's HTML.
  function holdsOtherText(textarea) {
    const plain = (text) => text.replace(/\s+/g, " ").trim();
    return !plain(textarea.value).includes(plain(textarea[its.textContent]));
  }

  // The least box a <select>, or a choice in its list, can show some of a
  // choice in: a letter across and half of one down. A transform can draw it
  // smaller than its styles say.
  function leastOption(holder) {
    const { width, height } = holder[its.getBoundingClientRect]();
    const size = parseFloat(getComputedStyle(holder).fontSize);
    const part = (side, whole, drawn) => Math.max((side * drawn) / Math.max(whole, 1), MIN_READABLE_PX);
    return { across: part(size, holder[its.offsetWidth], width), down: part(size / 2, holder[its.offsetHeight], height) };
  }

  // The boxes of element's own text a reader could make something out in.
  function* readableBoxes(element) {
    if (drawnByBrowser(element)) {
      if (element[its.localName] === "textarea" && !hasRoomForText(element)) return;
      const rect = element[its.getBoundingClientRect]();
      const { across, down } = element[its.localName] === "textarea" ? LEAST_BOX : leastOption(element);
      if (rect.width >= across && rect.height >= down) yield rect;
      return;
    }
    for (const node of ownTextNodes(element)) yield* textBoxes(node);
  }

  // Whether the styles of element's text can draw its letters over each
  // other: each letter of an SVG text can have a place of its own.
  function mayPileLetters(element, pass) {
    const { fontSize, letterSpacing, wordSpacing } = pass.style(element);
    const size = parseFloat(fontSize);
    return element instanceof SVGTextContentElement || parseFloat(letterSpacing) < -size / 10 || parseFloat(wordSpacing) < -size / 3;
  }

  // The middle of each letter of node's text from start to end, and its height.
  function* letterMiddles(node, start, end) {
    const range = document.createRange();
    for (const { index, 0: letter } of node.data.slice(start, end).matchAll(/[^\s\p{M}\p{C}]/gu)) {
      range.setStart(node, start + index);
      range.setEnd(node, start + index + letter.length);
      const { left, right, top, bottom, width, height } = range.getBoundingClientRect();
      if (width > 0 || height > 0) yield { x: (left + right) / 2, y: (top + bottom) / 2, height: Math.max(width, height) };
    }
  }

  // Whether at least half of letters, middles as letterMiddles() gives them,
  // have another almost in the same place.
  function piledUp(letters) {
    const near = letters.filter(({ x, y, height }, at) =>
      letters.some((other, index) => index !== at && Math.hypot(other.x - x, other.y - y) < height * MIN_LETTER_GAP),
    );
    return near.length > 0 && near.length * 2 >= letters.length;
  }

  // Whether element's own text is drawn over itself, letter over letter or
  // line over line, where no one can read it.
  function drawnOverItself(element, pass) {
    if (drawnByBrowser(element)) return false;
    if (mayPileLetters(element, pass)) {
      const letters = [];
      for (const node of ownTextNodes(element)) {
        for (const letter of letterMiddles(node, 0, node.data.length)) {
          if (letters.push(letter) === MAX_LETTERS_COMPARED) return piledUp(letters);
        }
      }
      if (piledUp(letters)) return true;
    }
    const { fontSize, lineHeight } = pass.style(element);
    const most = pass.inColumns(element) ? MAX_COLUMN_OVERLAP : MAX_LINE_OVERLAP;
    if (most === MAX_LINE_OVERLAP && !(parseFloat(lineHeight) < parseFloat(fontSize) / 2)) return false;
    const lines = ownTextBoxes(element).slice(0, MAX_LINES_COMPARED);
    const over = lines.filter((one) => lines.some((other) => other !== one && partlyOver(one, other, most)));
    return over.length > 0 && over.length * 2 >= lines.length;
  }

  // Whether two boxes of text have more than most of the smaller one in common.
  function partlyOver(one, other, most) {
    const across = Math.min(one.right, other.right) - Math.max(one.left, other.left);
    const down = Math.min(one.bottom, other.bottom) - Math.max(one.top, other.top);
    const least = Math.min(one.width * one.height, other.width * other.height);
    return across > 0 && down > 0 && across * down > least * most;
  }

  function geometryReason(element, pass) {
    let reason = "too small to see";
    if (squashed(element, pass)) return reason;
    for (const rect of readableBoxes(element)) {
      if (drawnSmall(element, rect, pass)) continue;
      const blocked = reach(element, rect, pass, { ownBox: drawnByBrowser(element), least: leastShown(rect) });
      if (blocked === null) return drawnOverItself(element, pass) ? PILED_REASON : null;
      reason = blocked;
    }
    return reason;
  }

  // hidden="until-found" works through content-visibility:hidden, so name the attribute when it's the cause.
  function contentVisibilityReason(node) {
    return node[its.getAttribute]("hidden") === "until-found" ? "hidden until found" : "content-visibility:hidden";
  }

  // Whether node is a closed <details> that hides child, straight inside it:
  // everything in one is hidden but its first <summary>.
  function closedOver(node, child) {
    if (node[its.localName] !== "details" || node.open) return false;
    const summary = Array.from(node[its.children]).find((each) => each[its.localName] === "summary");
    return summary === undefined || child !== summary;
  }

  // Whether box, the nearest to element that's drawn, leaves what's in it
  // undrawn. The browser says so of a box inside it, and element has none.
  function skippedBy(box, element, pass) {
    let child = element;
    while (flatParent(child) !== box) child = flatParent(child);
    return pass.style(box).contentVisibility === "hidden" || closedOver(box, child);
  }

  function notRenderedReason(element, pass) {
    let previous = null;
    for (let node = element; node !== null; previous = node, node = flatParent(node)) {
      if (closedOver(node, previous)) return "inside a closed <details>";
    }
    for (let node = element; node !== null; node = flatParent(node)) {
      const s = pass.style(node);
      if (s.display === "none") return node[its.hasAttribute]("hidden") ? "hidden attribute" : "display:none";
      if (node !== element && s.contentVisibility === "hidden") return contentVisibilityReason(node);
    }
    return "not rendered";
  }

  function styleReasons(box, pass, includeVisibility) {
    const reasons = [];
    const visibility = pass.style(box).visibility;
    if (includeVisibility && (visibility === "hidden" || visibility === "collapse")) reasons.push("visibility:hidden");
    for (let node = box; node !== null; node = flatParent(node)) {
      if (parseFloat(pass.style(node).opacity) === 0) {
        reasons.push("opacity:0");
        break;
      }
    }
    if (reasons.length === 0) reasons.push("content-visibility:auto");
    return reasons;
  }

  // The opacity a box is drawn at. display:contents elements have no box,
  // so their opacity doesn't apply.
  function combinedOpacity(box, pass) {
    let product = 1;
    for (let node = box; node !== null; node = flatParent(node)) {
      const s = pass.style(node);
      if (s.display === "contents") continue;
      const opacity = parseFloat(s.opacity);
      if (Number.isFinite(opacity)) product *= opacity;
      if (product < MIN_VISIBLE_OPACITY) break;
    }
    return product;
  }

  function nearestBoxedAncestor(element, pass) {
    for (let node = flatParent(element); node !== null; node = flatParent(node)) {
      if (pass.style(node).display !== "contents") return node;
    }
    return null;
  }

  // [r, g, b, a] from a computed colour, which browsers give as rgb() or
  // rgba() for sRGB colours. Anything else, such as oklch(), is null.
  function parseColor(value) {
    const match = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:\s*[,/]\s*([\d.]+%?))?\s*\)$/.exec(value);
    if (match === null) return null;
    let alpha = 1;
    if (match[4] !== undefined) alpha = match[4].endsWith("%") ? parseFloat(match[4]) / 100 : parseFloat(match[4]);
    return [parseFloat(match[1]), parseFloat(match[2]), parseFloat(match[3]), alpha];
  }

  // top drawn over bottom, by alpha compositing.
  function blend(top, bottom) {
    const alpha = top[3] + bottom[3] * (1 - top[3]);
    if (alpha === 0) return [0, 0, 0, 0];
    const channel = (index) => (top[index] * top[3] + bottom[index] * bottom[3] * (1 - top[3])) / alpha;
    return [channel(0), channel(1), channel(2), alpha];
  }

  // WCAG's relative luminance.
  function luminance(color) {
    const linear = (value) => {
      const c = value / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * linear(color[0]) + 0.7152 * linear(color[1]) + 0.0722 * linear(color[2]);
  }

  // The sizes at which a gradient that repeats covers all of its box.
  const WHOLE_BOX = /^(?:auto|cover|contain|100%)(?: (?:auto|100%))?$/;

  // The colour a box styled s is painted by a gradient with every stop that
  // colour, all over it. Anything else, an image, a gradient of several
  // colours or one that leaves some of the box bare, is null: what's behind
  // the text varies.
  function singleColourGradient(s) {
    if (s.backgroundRepeat !== "repeat" || !WHOLE_BOX.test(s.backgroundSize)) return null;
    const value = s.backgroundImage;
    const functions = value.match(/[a-z-]+\(/g) ?? [];
    if (!/^(?:repeating-)?(?:linear|radial|conic)-gradient\($/.test(functions[0]) || !value.startsWith(functions[0])) return null;
    // A colour written any other way isn't one parseColor() reads, and a second gradient is another layer.
    if (functions.slice(1).some((name) => name !== "rgb(" && name !== "rgba(" && name !== "calc(")) return null;
    const stops = value.match(/rgba?\([^)]*\)/g);
    if (stops === null) return null;
    const colors = stops.map(parseColor);
    if (colors.some((color) => color === null)) return null;
    const first = colors[0];
    return colors.every((color) => color.every((part, index) => part === first[index])) ? first : null;
  }

  // Elements that draw pictures, not a colour a style can say.
  const PICTURES = new Set(["img", "video", "canvas", "picture", "iframe", "embed", "object", "svg"]);

  // Hit testing skips an element with pointer-events:none or
  // interactivity:inert, so a box painted over text could set it to stay out
  // of elementsFromPoint, and text could set it so that nothing over it is
  // seen. So the first hit test of a call
  // makes every element hit-testable: a stylesheet adopted into the document
  // and every shadow root, in a cascade layer, so its !important outranks the
  // page's unlayered rules, and then, for an element a page rule still keeps
  // at none, its style attribute with !important, which only a shadow root's
  // own !important rules for its host outrank. endHitTesting() puts all of it
  // back before the call returns, so no page script runs while it's in place
  // but a custom element's callback for a change to its style attribute.
  let restoreHitTesting = null;
  let hitTestingSheet = null;
  // The boxes besides ::before and ::after that a page can keep out of hit testing with a rule of their own.
  const OTHER_BOXES = [
    "scroll-button(*)", "scroll-marker", "scroll-marker-group", "file-selector-button",
    "picker-icon", "checkmark", "-webkit-slider-container", "-webkit-slider-runnable-track", "-webkit-slider-thumb",
    "-webkit-meter-inner-element", "-webkit-meter-bar", "-webkit-meter-optimum-value",
    "-webkit-meter-suboptimum-value", "-webkit-meter-even-less-good-value", "-webkit-progress-inner-element",
    "-webkit-progress-bar", "-webkit-progress-value", "-webkit-color-swatch-wrapper", "-webkit-color-swatch",
    "-webkit-calendar-picker-indicator", "-webkit-datetime-edit", "-webkit-datetime-edit-fields-wrapper",
    "-webkit-datetime-edit-text", "-webkit-date-and-time-value",
    ...["year", "month", "week", "day", "hour", "minute", "second", "millisecond", "ampm"].map((part) => `-webkit-datetime-edit-${part}-field`),
    "-webkit-media-controls", "-webkit-media-controls-enclosure", "-webkit-media-controls-panel",
    ...["details-content", "picker(select)", "permission-icon"].flatMap((name) => [name, `${name}::before`, `${name}::after`]),
  ].map((name) => `::${name}`);

  // The document and every shadow root in it, open or closed, nested ones
  // too, and every element in them.
  function everyRootAndElement() {
    const roots = [document];
    const elements = [];
    for (let index = 0; index < roots.length; index += 1) {
      for (const element of roots[index].querySelectorAll("*")) {
        elements.push(element);
        const shadow = shadowRootOf(element);
        if (shadow !== null) roots.push(shadow);
      }
    }
    return { roots, elements };
  }

  function putStyleBack(element, style) {
    // Chromium leaves an empty style attribute behind when a style set
    // through element.style is taken off with removeAttribute alone.
    element[its.setAttribute]("style", style ?? "");
    if (style === null) element[its.removeAttribute]("style");
  }

  function beginHitTesting() {
    if (restoreHitTesting !== null) return;
    if (hitTestingSheet === null) {
      hitTestingSheet = new CSSStyleSheet();
      // :host and ::slotted() reach a shadow root's host and the elements
      // slotted into it, which the shadow root's own rules would outrank. A
      // ::before or ::after box takes the pointer or not by itself.
      const takesPointer = (selector) =>
        `@layer loupe-hit-testing { ${selector} { pointer-events: auto !important; interactivity: auto !important; } }`;
      // Each other box in a rule of its own, as a browser drops the whole rule for a name it doesn't know.
      hitTestingSheet.replaceSync(
        ["*, *::before, *::after, :host, ::slotted(*)", ...OTHER_BOXES.map((name) => `*${name}`)].map(takesPointer).join(" "),
      );
    }
    const { roots, elements } = everyRootAndElement();
    const adopted = roots.map((root) => [root, [...root.adoptedStyleSheets]]);
    const attributes = [];
    // Set before anything changes, so a failure part way still puts back what was done.
    restoreHitTesting = () => {
      for (const [element, style] of attributes) putStyleBack(element, style);
      for (const [root, sheets] of adopted) root.adoptedStyleSheets = sheets;
    };
    for (const [root, sheets] of adopted) root.adoptedStyleSheets = [...sheets, hitTestingSheet];
    // An element outside the HTML, SVG and MathML namespaces has no style attribute to set.
    const stillIgnoring = elements.filter(
      (element) => element[its.style] !== undefined && getComputedStyle(element).pointerEvents === "none",
    );
    for (const element of stillIgnoring) {
      attributes.push([element, element[its.getAttribute]("style")]);
      element[its.style].setProperty("pointer-events", "auto", "important");
    }
  }

  function endHitTesting() {
    const restore = restoreHitTesting;
    restoreHitTesting = null;
    if (restore !== null) restore();
  }

  // Every element whose box covers the viewport point x, y, topmost first, as
  // seen from element's own tree, so an element in a shadow root is listed
  // itself rather than as its host, pointer-events:none or not.
  function stackAt(element, x, y) {
    beginHitTesting();
    const root = element[its.getRootNode]();
    return (root instanceof ShadowRoot ? root : document).elementsFromPoint(x, y);
  }

  function onScreen(x, y) {
    return x >= 0 && y >= 0 && x < window.innerWidth && y < window.innerHeight;
  }

  // stack with each table cell's row, and the group its row is in, after the
  // cell: they paint their backgrounds behind it, and hit testing lists the
  // cells and the table alone.
  function withRows(stack, pass) {
    return stack.flatMap((node) => {
      if (pass.style(node).display !== "table-cell") return [node];
      const rows = [];
      let row = flatParent(node);
      for (; row !== null && ROW_DISPLAYS.has(pass.style(row).display); row = flatParent(row)) rows.push(row);
      return [node, ...rows.filter((each) => !stack.includes(each))];
    });
  }

  // Where element's own text starts, or its first box when that's too small
  // to read or it has none. The text can be anywhere in a box bigger than it.
  // Of its first few pieces it's the first that isn't past a side of the
  // screen, where nothing says what's behind it.
  const MAX_FIRST_PIECES = 8;
  function textPlace(element) {
    const pieces = [];
    for (const rect of readableBoxes(element)) {
      const middle = rect.left + rect.width / 2;
      if (middle >= 0 && middle < window.innerWidth) return rect;
      if (pieces.push(rect) === MAX_FIRST_PIECES) break;
    }
    return pieces[0] ?? element[its.getClientRects]()[0];
  }

  // Where to look for what's behind element's text: the middle of the first
  // of its first few pieces whose middle is on screen, or of as much of one
  // as is, with cut, whether a box it's in cuts it off there. It's one that's
  // cut off there only when they all are, and null when none of them is on
  // screen, or the boxes they're in leave too little of what is to read.
  function placeInSight(element, pass) {
    let partly = null;
    let left = MAX_FIRST_PIECES;
    const placed = (rect) => {
      const part = {
        left: Math.max(rect.left, 0),
        right: Math.min(rect.right, window.innerWidth),
        top: Math.max(rect.top, 0),
        bottom: Math.min(rect.bottom, window.innerHeight),
      };
      if (part.left >= part.right || part.top >= part.bottom) return null;
      let [x, y] = [rect.left + rect.width / 2, rect.top + rect.height / 2];
      const whole = onScreen(x, y);
      if (!whole) [x, y] = [(part.left + part.right) / 2, (part.top + part.bottom) / 2];
      const cut = cutOff(element, x, y, pass);
      if (cut && reach(element, part, pass, { least: leastShown(rect) }) !== null) return null;
      const place = { rect, x, y, cut };
      if (whole && !cut) return place;
      if (partly === null || (partly.cut && !cut)) partly = place;
      return null;
    };
    for (const rect of readableBoxes(element)) {
      const place = placed(rect);
      if (place !== null) return place;
      left -= 1;
      if (left === 0) return partly;
    }
    if (left < MAX_FIRST_PIECES) return partly;
    const own = element[its.getClientRects]()[0];
    return own === undefined || !(own.width > 0 && own.height > 0) ? null : (placed(own) ?? partly);
  }

  // Whether node paints anything where rect is, a box of text it holds.
  function paintsPartOf(node, rect, pass) {
    if (!paintsAnything(node, pass.style(node))) return false;
    return Array.from(node[its.getClientRects]()).some(
      (box) => box.left < rect.right && box.right > rect.left && box.top < rect.bottom && box.bottom > rect.top,
    );
  }

  // stack, what's painted at a point from the top down, with the body where
  // its background is painted. Hit testing lists the body where its own box
  // is, and nowhere else.
  function overPage(stack, pass) {
    const { body, documentElement: root } = document;
    if (body === null || !paintsCanvas(body, pass)) return stack;
    return [...stack.filter((node) => node !== body && node !== root), body, root];
  }

  // What's painted under element's placeInSight(), the element itself first,
  // when it's on screen; its ancestors otherwise. null when
  // something hit testing doesn't find is between element and its ancestors,
  // or when one of them is behind only the rest of the text, which has run
  // out of it or been cut off by it.
  function paintedBelow(element, pass) {
    const chain = [];
    for (let node = element; node !== null; node = flatParent(node)) chain.push(node);
    const place = placeInSight(element, pass);
    if (place === null) return chain;
    const { rect, x, y, cut } = place;
    const stack = stackAt(element, x, y);
    const index = stack.indexOf(element);
    const painters = index >= 0 ? pass.inertPainters() : pass.pagePainters();
    if (!cut && somethingBetween(painters, element, x, y, pass)) return null;
    const between = (node) => paintsAnything(node, pass.style(node)) && underText(node, element, pass);
    const under =
      index >= 0
        ? overPage([...stack.slice(0, index).filter(between), ...withRows(stack.slice(index), pass)], pass)
        : chain.filter((node) => isUnder(node, x, y, pass));
    return chain.some((node) => !under.includes(node) && paintsPartOf(node, rect, pass)) ? null : under;
  }

  // The colour behind element's text: the backgrounds painted under it,
  // composited down to the first opaque one, over white. null when a
  // picture, an image, a gradient of several colours, a table's coloured
  // column, glass that changes what's seen through it or a box whose
  // background may be painted elsewhere is in the way.
  function backgroundBehind(element, pass) {
    const layers = [];
    const below = paintedBelow(element, pass);
    if (below === null) return null;
    for (const node of below) {
      if (node !== element && PICTURES.has(node[its.localName])) return null;
      const s = pass.style(node);
      if (s.borderImageSource !== "none" || shadedInside(s) || onBorder(element, node, s)) return null;
      if ((s.backdropFilter ?? "none") !== "none") return null;
      if (paintsAnything(node, s) && !surelyBehind(node, s, element, pass)) return null;
      // Which of a table's columns text is over takes more than styles to say.
      if (isTable(s) && pass.columns(node).some((column) => paintsAnything(column, pass.style(column)))) return null;
      if (s.backgroundImage !== "none") {
        const color = singleColourGradient(s);
        if (color === null) return null;
        layers.push(color);
      }
      const background = parseColor(s.backgroundColor);
      if (background === null) return null;
      if (background[3] > 0) {
        if (inFollowedLink(node)) return null;
        layers.push(background);
      }
      if (layers.length > 0 && layers[layers.length - 1][3] >= 1) break;
    }
    return layers.reduceRight((below, layer) => blend(layer, below), WHITE);
  }

  // Whether something that backgroundBehind() found behind element's text isn't
  // behind every one of its first few lines, as where only the first is over a
  // box before it.
  function behindSomeLines(element, pass) {
    const below = paintedBelow(element, pass) ?? [];
    const solid = below.findIndex((node) => (parseColor(pass.style(node).backgroundColor)?.[3] ?? 0) >= 1);
    const layers = below.slice(0, solid + 1 || below.length).filter((node) => paintsAnything(node, pass.style(node)));
    return ownTextBoxes(element).some(({ left, width, top, height }) => {
      const [x, y] = [left + width / 2, top + height / 2];
      return layers.some((node) => !isUnder(node, x, y, pass)) && !cutOff(element, x, y, pass);
    });
  }

  // Whether node, styled s, is sure to be painted in its own colours wherever
  // its box is behind element's text.
  function surelyBehind(node, s, element, pass) {
    if (!/^(?:border|padding)-box$/.test(s.backgroundClip) || s.backgroundBlendMode.split(", ").some((mode) => mode !== "normal")) return false;
    if (node === element) return true;
    if (pass.broken(node)) return false;
    if (!isFlatAncestor(node, element)) return combinedOpacity(node, pass) === 1 && !pass.repainted(node);
    // A table's background starts under its caption, and a fieldset's halfway down its legend.
    const titled = isTable(s) || node[its.localName] === "fieldset";
    for (let inner = element; titled && inner !== node; inner = flatParent(inner)) {
      if (pass.style(inner).display === "table-caption" || inner[its.localName] === "legend") return false;
    }
    return true;
  }

  // Whether element is in a link with an empty address, which a browser always
  // draws in the colours the page gives links that have been followed. It
  // tells scripts the colours of links that haven't.
  function inFollowedLink(element) {
    for (let node = element; node !== null; node = flatParent(node)) {
      if (node[its.localName] !== "a") continue;
      const address = node[its.getAttribute]("href") ?? node[its.getAttribute]("xlink:href");
      if (address !== null) return address === "";
    }
    return false;
  }

  // The shadows of a computed box-shadow or text-shadow, each with its
  // colour, its lengths in px and whether it's inside the box.
  function shadowsOf(value) {
    if (value === "none") return [];
    return value.split(/,(?![^(]*\))/).map((shadow) => {
      const color = /[a-z-]+\([^()]*\)|#[0-9a-f]+/i.exec(shadow);
      const rest = color === null ? shadow : shadow.replace(color[0], "");
      return {
        color: color === null ? null : parseColor(color[0]),
        lengths: (rest.match(/-?[\d.]+(?=px)/g) ?? []).map(Number),
        inset: /\binset\b/.test(rest),
      };
    });
  }

  // A shadow inside a box more than this many px deep can lie under its text.
  const MIN_SHADE_PX = 8;

  function shadedInside(s) {
    return shadowsOf(s.boxShadow).some(({ lengths, inset }) => inset && lengths.some((px) => Math.abs(px) > MIN_SHADE_PX));
  }

  // Whether some of element's own text lies over a border of node, a box
  // it's in, as text does that's taller than its box or its line.
  const MIN_BORDER_PX = 4;
  function onBorder(element, node, s) {
    const [top, right, bottom, left] = ["Top", "Right", "Bottom", "Left"].map((side) => parseFloat(s[`border${side}Width`]));
    if (!(Math.max(top, right, bottom, left) >= MIN_BORDER_PX) || !isFlatAncestor(node, element)) return false;
    const box = node[its.getBoundingClientRect]();
    return ownTextBoxes(element).some(
      (rect) =>
        rect.left < box.right &&
        rect.right > box.left &&
        rect.top < box.bottom &&
        rect.bottom > box.top &&
        ((top >= MIN_BORDER_PX && rect.top < box.top + top - 1) ||
          (bottom >= MIN_BORDER_PX && rect.bottom > box.bottom - bottom + 1) ||
          (left >= MIN_BORDER_PX && rect.left < box.left + left - 1) ||
          (right >= MIN_BORDER_PX && rect.right > box.right - right + 1)),
    );
  }

  function contrast(one, other) {
    const [a, b] = [luminance(one), luminance(other)];
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  }

  // Whether an outline or a shadow draws letters filled with fill plainly
  // enough to read whatever is behind them. It takes a solid fill for that:
  // round clear letters, either one can be the colour of the page.
  function standsOut(s, fill) {
    if (fill[3] < 1) return false;
    const plain = (color) => color !== null && color[3] >= 0.5 && contrast(color, fill) >= MIN_CONTRAST;
    if (parseFloat(s.webkitTextStrokeWidth) >= 0.5 && plain(parseColor(s.webkitTextStrokeColor))) return true;
    const size = parseFloat(s.fontSize);
    return shadowsOf(s.textShadow).some(({ color, lengths: [x = 0, y = 0, blur = 0] }) => {
      const away = Math.max(Math.abs(x), Math.abs(y));
      return away <= size / 2 && away + blur >= 1 && blur <= size && plain(color);
    });
  }

  // The styles of whatever draws a line through element's text: itself and
  // what it's in, up to a box that's set in a line of text, to one side or
  // apart, which doesn't take the lines of what it's in.
  function* linesThrough(element, pass) {
    for (let node = element; node !== null; node = flatParent(node)) {
      const s = pass.style(node);
      if (s.textDecorationLine.includes("line-through")) yield s;
      // In a row or a grid too, where a float isn't set to one side, it takes no line.
      if (/^inline-./.test(s.display) || s.float !== "none" || s.position === "absolute" || s.position === "fixed") return;
    }
  }

  // Whether value is a colour that shows on letters filled with fill, or could be.
  function showsOn(value, fill) {
    const color = parseColor(value);
    return color === null || fill === null || (color[3] > 0 && contrast(color, fill) >= MIN_CONTRAST);
  }

  // Whether an outline or a line in another colour than fill is drawn over
  // the letters of element's own text, thick enough to leave little of them, or
  // shadows that may fill them in.
  const MIN_OVERDRAWN = 0.1;
  const MIN_SMEAR = 0.08;
  function overdrawn(element, fill, pass) {
    const s = pass.style(element);
    const size = parseFloat(s.fontSize);
    const least = size * MIN_OVERDRAWN;
    const stroke = s.webkitTextStrokeColor;
    if (parseFloat(s.webkitTextStrokeWidth) >= least && !s.paintOrder.startsWith("stroke") && showsOn(stroke, fill)) return true;
    for (const line of linesThrough(element, pass)) {
      if (parseFloat(line.textDecorationThickness) >= least && showsOn(line.textDecorationColor, fill)) return true;
    }
    const smears = shadowsOf(s.textShadow).filter(
      ({ color, lengths: [x = 0, y = 0] }) => (color === null || color[3] >= 0.3) && Math.max(Math.abs(x), Math.abs(y)) >= size * MIN_SMEAR,
    );
    return smears.length > 1;
  }

  // Whether the opacity element is drawn at may leave text filled with fill too
  // faint to see on behind. That fades with it where the two are drawn as one,
  // so this asks for more contrast than text needs, and the pixels decide.
  const MIN_FADED_CONTRAST = MIN_CONTRAST * 1.25;
  function fadedAway(element, [red, green, blue, alpha], behind, pass) {
    const opacity = combinedOpacity(element, pass);
    return opacity < 1 && contrast(blend([red, green, blue, alpha * opacity], behind), behind) < MIN_FADED_CONTRAST;
  }

  // Whether element's text can't be read, over behind, in the colours it has
  // where a link marks it. A link ending in #:~:text= can mark any text, and
  // so can a script, and nothing tells which one is marked.
  function lostWhenLinked(element, behind, pass) {
    const s = recolouredBy("::target-text", element, pass);
    if (s === null) return false;
    const [fill, ground] = [parseColor(s.webkitTextFillColor), parseColor(s.backgroundColor)];
    if (fill === null || ground === null) return true;
    const under = blend(ground, behind);
    return contrast(blend(fill, under), under) < MIN_CONTRAST;
  }

  // CONTRAST_REASON when element's own text is too close in colour to what's
  // behind it to see, null otherwise. Text it can't judge goes in unjudged.
  function contrastReason(element, pass) {
    const s = pass.style(element);
    const fill = parseColor(s.webkitTextFillColor || s.color);
    const lit = pass.highlighted();
    const recoloured = lit.size > 0 && ownTextNodes(element).some((node) => lit.has(node));
    const painted = pass.paintsLetters(element) !== null && (fill === null || fill[3] < 1);
    if (recoloured || recolouredWhenSelected(element, pass) || inFollowedLink(element) || pass.repainted(element) || painted) {
      unjudged.add(element);
      return null;
    }
    if (overdrawn(element, fill, pass)) {
      unjudged.add(element);
      return null;
    }
    const outlined = s.textShadow !== "none" || parseFloat(s.webkitTextStrokeWidth) > 0;
    const behind = backgroundBehind(element, pass);
    if (fill === null || behind === null) {
      if (outlined && fill !== null && standsOut(s, fill)) unjudged.delete(element);
      else unjudged.add(element);
      return null;
    }
    if (contrast(blend(fill, behind), behind) >= MIN_CONTRAST) {
      if (fadedAway(element, fill, behind, pass) || lostWhenLinked(element, behind, pass)) unjudged.add(element);
      else unjudged.delete(element);
      return null;
    }
    if (!outlined) {
      if (behindSomeLines(element, pass)) {
        unjudged.add(element);
        return null;
      }
      unjudged.delete(element);
      return CONTRAST_REASON;
    }
    // A shadow or an outline can make text stand out whatever its colour.
    if (standsOut(s, fill)) unjudged.delete(element);
    else unjudged.add(element);
    return null;
  }

  // A line through letters this thick, as a part of their font's size, leaves
  // only their tops.
  const MIN_STRUCK_OUT = 0.45;

  // The fonts most computers have that draw a picture or another alphabet's
  // letter for each letter of a text, and those that draw it as it's written.
  const PICTURE_FONT = /^["']?(webdings|wingdings( [23])?|marlett|symbol|mt extra|bookshelf symbol 7|(itc )?zapf ?dingbats)["']?$/i;
  const WRITTEN_FONT =
    /^["']?((ui-)?(sans-)?serif|(ui-)?monospace|cursive|fantasy|system-ui|ui-rounded|arial|helvetica|verdana|tahoma|georgia|times( new roman)?|courier( new)?|trebuchet ms|segoe ui|roboto)["']?$/i;

  // Whether a font of pictures comes before any other most computers have in
  // the fonts of s, where a browser takes the first it finds, whatever this
  // one has. One letter on its own is a bullet or a tick.
  function drawnAsPictures(element, s) {
    const known = s.fontFamily.split(/\s*,\s*/).find((font) => PICTURE_FONT.test(font) || WRITTEN_FONT.test(font));
    return known !== undefined && PICTURE_FONT.test(known) && ownTextNodes(element).some(({ data }) => /\p{L}{2}/u.test(data));
  }

  // The letters of Hebrew, Arabic and the other scripts written from right to left.
  const RIGHT_TO_LEFT = /[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc\u{10800}-\u{10fff}\u{1e800}-\u{1efff}]/u;

  // Whether element's text is drawn from its last letter to its first, by a
  // style that overrides the way its script runs. That goes for everything
  // on the same lines, up to a piece that sets its own.
  function drawnBackwards(element, pass) {
    for (let node = element; node !== null; node = flatParent(node)) {
      const { unicodeBidi, direction, display } = pass.style(node);
      if (unicodeBidi.endsWith("override")) {
        const text = ownTextNodes(element).map(({ data }) => data).join("");
        const turned = (text.match(/[\p{L}\p{N}]/gu) ?? []).filter(
          (letter) => RIGHT_TO_LEFT.test(letter) === (direction === "ltr"),
        );
        // One letter by itself looks the same either way.
        return turned.length > (node === element ? 1 : 0);
      }
      // An element with no box of its own sets nothing apart.
      if (display !== "contents" && (display !== "inline" || unicodeBidi !== "normal")) return false;
    }
    return false;
  }

  // Why no one could read element's text though it's drawn: dots or pictures
  // stand in for its letters, or a line fills or crosses them. Null when they
  // could.
  function defacedReason(element, pass) {
    const s = pass.style(element);
    if ((s.webkitTextSecurity ?? "none") !== "none") return "drawn as dots";
    if (drawnAsPictures(element, s)) return "in a font of pictures";
    if (drawnBackwards(element, pass)) return "drawn backwards";
    const size = parseFloat(s.fontSize);
    if (parseFloat(s.webkitTextStrokeWidth) >= size * 0.3 && !transparent(s.webkitTextStrokeColor)) {
      const under = s.paintOrder.startsWith("stroke");
      const [fill, stroke] = [parseColor(s.webkitTextFillColor || s.color), parseColor(s.webkitTextStrokeColor)];
      const apart = fill !== null && stroke !== null && contrast(blend(fill, stroke), stroke) >= MIN_CONTRAST;
      if (!under || !apart) return "filled in by its own outline";
    }
    for (const line of linesThrough(element, pass)) {
      const thick = parseFloat(line.textDecorationThickness) >= size * MIN_STRUCK_OUT;
      if (!thick || transparent(line.textDecorationColor)) continue;
      // Between the dots, dashes or waves of one in another colour, letters can show.
      const broken = /^(?:dotted|dashed|wavy)$/.test(line.textDecorationStyle);
      if (!broken || !showsOn(line.textDecorationColor, parseColor(s.webkitTextFillColor || s.color))) return "under a line drawn through it";
    }
    return null;
  }

  // A box painted over text hides it only where it paints a solid colour at
  // least this opaque.
  const MIN_COVER_ALPHA = 0.95;
  // And one that lets text through can still leave it too faint to read, or
  // be one of many, down to this.
  const MIN_VEIL_ALPHA = 0.02;
  const COVERED_REASON = "covered by another element";
  // The points of each box of text that hit testing tries, as fractions of
  // the box's width and height, and how many of an element's boxes it tries.
  const COVER_POINTS = [
    [0.5, 0.5],
    [0.15, 0.3],
    [0.85, 0.3],
    [0.15, 0.7],
    [0.85, 0.7],
  ];
  const MAX_COVER_BOXES = 4;

  // What one check makes of a piece of text, or of a frame's box.
  const VISIBLE = "visible";
  // Visible every other way, but with no point on screen to hit-test.
  const OFF_SCREEN = "off screen";
  // Cut off, for now, by a box that a reader can scroll to it.
  const IN_BOX = "further along a box that scrolls";
  const COVERED = "covered";
  const HIDDEN = "hidden";
  // A point under a picture, whose transparency can't be told, or where
  // which of an element's boxes is over it can't be.
  const UNKNOWN = "unknown";
  // A point where something the text is in cuts it off, so none of it shows.
  const CUT_OFF = "cut off";
  // A point in a text's box where the browser finds none of it, though
  // nothing in the styles says why, as with a clip-path of an odd shape or a
  // box turned behind the reader.
  const LOST = "lost";
  // Visible at this moment, but only because an animation flashes it.
  const FLASHED = "flashed";
  // Visible every other way, but under something solid that stays where it
  // is on screen while the page scrolls under it: a fixed or sticky
  // element, a dialog or an open popover.
  const PINNED = "pinned";

  // Visible text elements under an image, a picture or a gradient of
  // several colours, which may or may not let the text show through, under
  // an element that paints in some of its boxes and not in others, or under
  // something solid where they aren't cut off -> why they're hidden, if
  // their pixels show they are.
  const unjudgedCover = new Map();

  // "solid" when a box styled s paints a nearly opaque colour over what's
  // below it, "picture" when it paints something that may or may not hide it,
  // such as an image, a gradient of several colours, a colour that lets some
  // through or blends in, or glass that blurs it, and null when it paints
  // nothing that could hide text. Only a ::before or ::after box can have an
  // image as its content.
  function boxPaint(s) {
    const paint = backgroundPaint(s);
    if (paint === null) return (s.backdropFilter ?? "none") === "none" ? null : "picture";
    return s.mixBlendMode === "normal" ? paint : "picture";
  }

  // What a box styled s paints over what's below it by any means, its edges
  // and what's drawn on them included, which only its pixels can place.
  function anyPaint(s) {
    return boxPaint(s) ?? (paintsEdges(s) ? "picture" : null);
  }

  // Whether a box styled s has a border, an outline over its own box, a line
  // between its columns or a shadow inside it thick enough to hide text under.
  function paintsEdges(s) {
    const lines = ["borderTop", "borderRight", "borderBottom", "borderLeft", "columnRule", "rowRule"];
    if (lines.some((side) => parseFloat(s[`${side}Width`]) >= MIN_BORDER_PX && !transparent(s[`${side}Color`]))) return true;
    return s.borderImageSource !== "none" || shadedInside(s) || (parseFloat(s.outlineWidth) >= MIN_BORDER_PX && parseFloat(s.outlineOffset) < 0);
  }

  // The controls whose parts a page can style, and so paint over text, though
  // no script can ask how: getComputedStyle() answers for the control itself.
  const PARTED = "meter, progress, audio, input:is([type=range], [type=color], [type=date], [type=datetime-local], [type=month], [type=week], [type=time])";
  // Whether element, styled s, has boxes a page can style and no script can
  // ask after: a control's parts, or a ::before or ::after within the content
  // of a <details> or the list of a <select>, which a rule can hold open.
  function hasUnnamed(element, s) {
    if (element[its.localName] === "details") return getComputedStyle(element, "::details-content").contentVisibility !== "hidden";
    if (element[its.localName] === "select") return s.appearance === "base-select";
    return element[its.localName] === "geolocation" || element[its.matches](PARTED);
  }

  // The boxes the browser makes for some elements only when a rule gives them content.
  const NEEDS_CONTENT = /^::(?:scroll-button|scroll-marker$|picker-icon|checkmark)/;

  // The boxes the browser makes for element, styled s, besides ::before,
  // ::after and ::backdrop, that paint something, as generated() lists them.
  // Nothing says where all of them are painted, so none counts as solid:
  // what's under one is left to its pixels. marked says whether one can have
  // a ::scroll-marker.
  function otherBoxes(element, s, marked) {
    const names = [];
    if (element[its.localName] === "details") names.push("::details-content");
    if (element[its.localName] === "input" && element.type === "file") names.push("::file-selector-button");
    if (element[its.localName] === "select") names.push("::picker-icon");
    if (element[its.localName] === "option") names.push("::checkmark");
    if (s.display.includes("list-item")) names.push("::marker");
    if (s.overflowX !== "visible" || s.overflowY !== "visible") {
      for (const side of ["up", "down", "left", "right"]) names.push(`::scroll-button(${side})`);
    }
    if (marked(element)) names.push("::scroll-marker", ...((s.scrollMarkerGroup ?? "none") === "none" ? [] : ["::scroll-marker-group"]));
    const boxes = [];
    for (const name of names) {
      const own = getComputedStyle(element, name);
      if (own.display === "none" || own.display === "contents" || own.visibility !== "visible") continue;
      if (NEEDS_CONTENT.test(name) && (own.content === "none" || own.content === "normal")) continue;
      const drawn = name === "::marker" ? paintsAsMarker(own, s) : anyPaint(own) !== null || hasLetters(own);
      if (!drawn || parseFloat(own.opacity) < MIN_VEIL_ALPHA) continue;
      boxes.push({ name, paint: "picture", letters: false, pinned: false, underneath: false, style: own, other: true });
    }
    if (hasUnnamed(element, s)) {
      boxes.push({ name: null, paint: "picture", letters: false, pinned: false, underneath: false, style: s, other: true });
    }
    return boxes;
  }

  // Whether the marker styled own of a list item styled s could cover text: a
  // picture, letters a rule gives it, which can be solid blocks, or an
  // ordinary bullet or number much bigger than the item's own letters.
  function paintsAsMarker(own, s) {
    if (own.content === "none") return false;
    return s.listStyleImage !== "none" || own.content !== "normal" || parseFloat(own.fontSize) > 2 * parseFloat(s.fontSize);
  }

  // Whether a ::before or ::after box styled s has letters of its own, which
  // can be solid blocks.
  function hasLetters(s) {
    return /"[^"]*[^\s"][^"]*"/.test(s.content);
  }

  function backgroundPaint(s) {
    // A background clipped to the element's own text paints only its letters.
    if (s.backgroundClip === "text" || s.webkitBackgroundClip === "text") return null;
    if (s.backgroundImage !== "none") {
      const colour = singleColourGradient(s);
      if (colour === null) return "picture";
      if (colour[3] >= MIN_COVER_ALPHA) return "solid";
    }
    const background = parseColor(s.backgroundColor);
    if (background !== null && background[3] >= MIN_COVER_ALPHA) return "solid";
    if (background !== null && background[3] >= MIN_VEIL_ALPHA) return "picture";
    return s.content.includes("url(") ? "picture" : null;
  }

  // What's left of paint, one of boxPaint()'s, in a box this opaque: enough
  // veils laid over each other hide text, however thin each is.
  function paintThrough(paint, opacity) {
    if (opacity < MIN_VEIL_ALPHA) return null;
    return opacity < MIN_COVER_ALPHA && paint === "solid" ? "picture" : paint;
  }

  // Whether element's background is painted on the canvas, behind everything,
  // rather than on its own box: the html element's is, and the body's when
  // the html element has none, however faint, and neither is contained.
  function paintsCanvas(element, pass) {
    const root = document.documentElement;
    if (element !== document.body) return element === root;
    const styles = [pass.style(root), pass.style(element)];
    const [{ backgroundImage, backgroundColor }, { display }] = styles;
    const contained = (s) => s.contain !== "none" || s.contentVisibility !== "visible" || s.containerType.includes("size");
    return backgroundImage === "none" && transparent(backgroundColor) && display !== "contents" && !styles.some(contained);
  }

  // Whether node, or its ::before, ::after or ::backdrop box, styled s,
  // paints anything but text and thin borders.
  function paintsAnything(node, s) {
    const image = PICTURES.has(node[its.localName]) || s.backgroundImage !== "none" || s.content.includes("url(");
    return image || !transparent(s.backgroundColor) || (s.backdropFilter ?? "none") !== "none" || paintsEdges(s);
  }

  // What element paints over the viewport point x, y, where hit testing found
  // it. Hit testing names element for its ::before and ::after boxes as well
  // as its own, and a card can stretch its button's ::after, which paints
  // nothing, over its whole face. So element's own background counts only
  // where its own box is, and a point outside that is in one of the others.
  // again says hit testing found element at the point a second time further
  // down, where its own box may be. paint is what boxPaint() says, or "mixed"
  // when some of the boxes that may be at the point paint a solid colour and
  // others don't. pinned says one of the ::before and ::after boxes that
  // paint a solid colour is fixed or sticky, unless element's own box covers.
  // A point that's in none of element's boxes loupe knows of is in some other
  // box of it, which could paint anything. unnamed says so.
  function coverPaint(element, x, y, again, pass) {
    const nothing = { paint: null, pinned: false };
    const opacity = combinedOpacity(element, pass);
    if (opacity < MIN_VEIL_ALPHA) return nothing;
    if (PICTURES.has(element[its.localName])) return { paint: "picture", pinned: false };
    // What a filter, a blend or a mask leaves of its colour only its pixels say.
    const seeThrough = opacity < MIN_COVER_ALPHA || pass.repainted(element);
    const paints = [];
    if (inOwnBox(element, x, y)) {
      const styled = anyPaint(pass.style(element));
      const own = styled === "solid" && pass.broken(element) ? "picture" : styled;
      if (own === "solid" && !again && !seeThrough) return { paint: paintsCanvas(element, pass) ? "mixed" : own, pinned: false };
      paints.push(own);
    }
    let pinned = false;
    for (const box of pass.generated(element)) {
      if (box.paint === "solid" && box.pinned) pinned = true;
      paints.push(box.paint ?? (box.letters ? "picture" : null));
    }
    if (paints.includes("solid") && !seeThrough) {
      return { paint: paints.every((paint) => paint === "solid") ? "solid" : "mixed", pinned };
    }
    // Its own letters can be solid blocks.
    const lettered = ownTextBoxes(element).some((box) => holdsPoint(box, x, y));
    const unnamed = paints.length === 0 && !lettered;
    return unnamed || lettered || paints.some((paint) => paint !== null) ? { paint: "picture", pinned: false, unnamed } : nothing;
  }

  // Whether the viewport point x, y is in one of element's own boxes.
  function inOwnBox(element, x, y) {
    return Array.from(element[its.getClientRects]()).some((rect) => holdsPoint(rect, x, y));
  }

  // Whether the viewport point x, y is in rect, give or take the pixel hit
  // testing rounds a box to.
  function holdsPoint(rect, x, y) {
    return x >= rect.left - 1 && x <= rect.right + 1 && y >= rect.top - 1 && y <= rect.bottom + 1;
  }

  // Whether one of element's ::before and ::after boxes may be painted over
  // its own text at the viewport point x, y. Hit testing lists element once
  // for its text and those boxes alike, so it's asked again with the pointer
  // passing through element itself, when it finds element only for them.
  function mayCoverItself(element, x, y, pass) {
    const moved = (s) => s.position === "absolute" || s.position === "fixed" || s.transform !== "none" || s.translate !== "none";
    const covers = (box) => !box.underneath && (box.paint !== null || (box.letters && moved(box.style)));
    if (!pass.generated(element).some(covers)) return false;
    // An element outside the HTML, SVG and MathML namespaces has no style attribute to set.
    if (element[its.style] === undefined) return false;
    beginHitTesting();
    const style = element[its.getAttribute]("style");
    element[its.style].setProperty("pointer-events", "none", "important");
    const found = stackAt(element, x, y).includes(element);
    putStyleBack(element, style);
    return found;
  }

  // Whether node, painted over target, stays put while the page scrolls
  // target under it: it's in a fixed or sticky element, a dialog or a popover
  // that target isn't in. A box in the same one as target moves with it, so
  // no scrolling shows what it covers.
  function pinnedOver(node, target, pass) {
    const holder = pass.pin(node);
    return holder !== null && !isFlatAncestor(holder, target);
  }

  // Where a ::before, ::after or ::backdrop box styled s, one of element's,
  // is on screen, which can only be worked out from its styles. A box moved
  // by a transform, or out of its place in the text, is somewhere within its
  // own size of there, and sure is false. null for a box left in its place,
  // beside the text.
  function generatedRect(element, { name, style: s, other }, pass) {
    // Where a page puts a control's parts no script can ask.
    if (name === null) return { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight, sure: false };
    const px = (value) => parseFloat(value) || 0;
    const sides = (...lengths) => (s.boxSizing === "border-box" ? 0 : lengths.reduce((sum, length) => sum + px(length), 0));
    const width = px(s.width) + sides(s.paddingLeft, s.paddingRight, s.borderLeftWidth, s.borderRightWidth);
    const height = px(s.height) + sides(s.paddingTop, s.paddingBottom, s.borderTopWidth, s.borderBottomWidth);
    const moved = [s.transform, s.translate, s.rotate, s.scale].some((value) => value !== "none");
    const around = (left, top, right, bottom, slack) => ({
      left: left - (slack ? width : 0),
      top: top - (slack ? height : 0),
      right: right + (slack ? width : 0),
      bottom: bottom + (slack ? height : 0),
      sure: !slack,
    });
    if (s.position === "absolute" || s.position === "fixed") {
      const fixed = s.position === "fixed";
      const holds = (node) => (fixed ? pass.box(node).containsFixed : pass.box(node).containsAbsolute);
      let holder = name === "::backdrop" ? null : element;
      while (holder !== null && !holds(holder)) holder = flatParent(holder);
      const rect = holder === null ? null : holder[its.getBoundingClientRect]();
      const originX = rect === null ? (fixed ? 0 : -window.scrollX) : rect.left + holder[its.clientLeft] - holder[its.scrollLeft];
      const originY = rect === null ? (fixed ? 0 : -window.scrollY) : rect.top + holder[its.clientTop] - holder[its.scrollTop];
      const left = originX + px(s.left) + px(s.marginLeft);
      const top = originY + px(s.top) + px(s.marginTop);
      return around(left, top, left + width, top + height, moved);
    }
    const margins = [s.marginTop, s.marginRight, s.marginBottom, s.marginLeft];
    if (!other && s.position === "static" && !moved && margins.every((margin) => px(margin) >= 0)) return null;
    const { left, top, right, bottom } = element[its.getBoundingClientRect]();
    return around(left, top, right, bottom, true);
  }

  // Every box in roots, or in anything they hold, that paints somewhere on
  // screen: whose it is, where, whether that's sure, as it isn't for a box
  // that's turned or resized, and what anyPaint() makes of it, or null for a
  // colour that lets what's under it through. They stand in for hit
  // testing where it can't be asked: the browser takes no pointer events for
  // a page behind a modal dialog, or for an element with the inert
  // attribute, and finds none of it at any point. withLetters adds the letters
  // of each, which can be solid blocks and are painted apart from its box.
  function paintersIn(roots, pass, withLetters = false) {
    const painters = [];
    // Whether nothing turns or resizes element or what it's in.
    const uprightCache = new Map();
    const upright = (element) => {
      let value = uprightCache.get(element);
      if (value === undefined) {
        const { transform, rotate, scale } = pass.style(element);
        const parent = flatParent(element);
        value =
          (transform === "none" || transform.startsWith("matrix(1, 0, 0, 1,")) &&
          rotate === "none" &&
          scale === "none" &&
          (parent === null || upright(parent));
        uprightCache.set(element, value);
      }
      return value;
    };
    const add = (node, { name, style: s, paint, letters, other }, rect) => {
      const paints = other || paintsAnything(node, s);
      const lettered = withLetters && letters;
      if (!(paints || lettered) || rect === null || !anyOnScreen([rect])) return;
      const opacity = combinedOpacity(node, pass) * (name === null ? 1 : parseFloat(s.opacity));
      const left = paint === "solid" && pass.repainted(node) ? "picture" : paintThrough(paint, opacity);
      const sure = rect.sure !== false && upright(node) && !(name === null && pass.broken(node));
      const painter = { node, name, style: s, rect, sure, letters: false, other, paint: name === "::backdrop" ? paint : left };
      if (paints) painters.push(painter);
      if (lettered) painters.push({ ...painter, paint: null, letters: true });
    };
    const visit = (node) => {
      if (node[its.nodeType] !== Node.ELEMENT_NODE || !node[its.checkVisibility]()) return;
      const s = pass.style(node);
      const paint = PICTURES.has(node[its.localName]) ? "picture" : anyPaint(s);
      if (s.visibility === "visible") {
        const letters = ownTextNodes(node).some(({ data }) => /\S/.test(data));
        add(node, { name: null, style: s, paint, letters, other: false }, node[its.getBoundingClientRect]());
      }
      for (const box of pass.generated(node)) {
        add(node, box, generatedRect(node, box, pass));
      }
    };
    for (const root of roots) forEachComposed(root, visit);
    return painters;
  }

  // Whether the viewport point x, y is in painter's box, as much of it as shows.
  function paintsAt({ node, name, rect, other }, x, y, pass) {
    if (x < rect.left || x > rect.right || y < rect.top || y > rect.bottom) return false;
    return name !== null || other || (inOwnBox(node, x, y) && !cutOff(node, x, y, pass, true));
  }

  // Whether painter, whose box is at the viewport point x, y, surely paints
  // there: its box is where its styles say, and the point isn't in a corner
  // that's rounded off.
  function surelyPaintsAt({ style, rect, sure }, x, y) {
    if (!sure) return false;
    const larger = Math.max(rect.right - rect.left, rect.bottom - rect.top);
    const radius = Math.max(
      ...style.borderRadius
        .split(/[\s/]+/)
        .map((length) => (length.endsWith("%") ? (parseFloat(length) / 100) * larger : parseFloat(length) || 0)),
    );
    const across = Math.min(x - rect.left, rect.right - x);
    const down = Math.min(y - rect.top, rect.bottom - y);
    return across >= radius || down >= radius;
  }

  // Whether something element is in, or for its own box element itself, cuts
  // it off at the viewport point x, y, with each scrolling box where it is.
  function cutOff(element, x, y, pass, ownBox = false) {
    const margin = MIN_READABLE_PX;
    const around = { left: x - margin, top: y - margin, right: x + margin, bottom: y + margin };
    return reach(element, around, pass, { ownBox, asScrolled: true }) !== null;
  }

  // Whether an element styled s is a stacking context, painted as one with
  // everything in it. item says it's in a flex or grid container.
  function stacksAsOne(s, item) {
    return (
      s.position === "fixed" ||
      s.position === "sticky" ||
      (s.zIndex !== "auto" && (item || s.position !== "static")) ||
      parseFloat(s.opacity) < 1 ||
      s.mixBlendMode !== "normal" ||
      s.isolation === "isolate" ||
      s.filter !== "none" ||
      s.backdropFilter !== "none" ||
      s.clipPath !== "none" ||
      s.maskImage !== "none" ||
      s.viewTransitionName !== "none" ||
      /(^|, )(opacity|position|clip-path|mask[a-z-]*|mix-blend-mode|isolation|view-transition-name)(,|$)/.test(s.willChange) ||
      createsFixedContainingBlock(s)
    );
  }

  // When a box's turn to be painted comes within a stacking context: those
  // with a negative z-index, blocks' backgrounds, floats, lines of text and
  // what's in them, what's positioned, and those with a positive z-index.
  const TURN_BEHIND = 0;
  const TURN_BLOCK = 1;
  const TURN_FLOAT = 2;
  const TURN_LINE = 3;
  const TURN_POSITIONED = 4;
  const TURN_FRONT = 5;

  // What element is painted inside of, from the outermost element down to
  // element itself, then last, when given.
  function paintPath(element, last, pass) {
    const path = last === null ? [] : [last];
    for (let node = element; node !== null; node = flatParent(node)) path.push({ node, name: null, style: pass.style(node) });
    return path.reverse();
  }

  // Which step of path, from the one at from on, is painted as one with all
  // that's after it, or the last, and when its turn comes.
  function turnOf(path, from) {
    let positioned = null;
    let asOne = null;
    let parent = null;
    for (let before = from - 1; before >= 0 && parent === null; before -= 1) {
      if (path[before].style.display !== "contents") parent = path[before].style;
    }
    for (let at = from; at < path.length; at += 1) {
      const { node, style: s } = path[at];
      if (s === null || s.display === "contents") continue;
      const item = parent !== null && /flex|grid/.test(parent.display);
      parent = s;
      if (stacksAsOne(s, item)) {
        const z = item || s.position !== "static" ? parseInt(s.zIndex, 10) || 0 : 0;
        if (z === 0) return { at, turn: TURN_POSITIONED, z };
        return { at, turn: z < 0 ? TURN_BEHIND : TURN_FRONT, z };
      }
      if (s.position !== "static") positioned = { at, turn: TURN_POSITIONED, z: 0 };
      else if (asOne === null) {
        if (s.float !== "none" && !item) asOne = { at, turn: TURN_FLOAT, z: 0 };
        else if (item || s.display.startsWith("inline-") || PICTURES.has(node[its.localName])) asOne = { at, turn: TURN_LINE, z: 0 };
      }
    }
    if (positioned !== null) return positioned;
    if (asOne !== null) return asOne;
    const at = path.length - 1;
    const { style: s } = path[at];
    return { at, turn: s === null || s.display === "inline" ? TURN_LINE : TURN_BLOCK, z: 0 };
  }

  // Whether what one leads to is painted over what other leads to, two paths
  // from paintPath(), or null when the styles don't say. Of two whose turn
  // is the same, the later in the page is painted over the earlier.
  function paintedOver(one, other) {
    for (let from = 0; ; ) {
      // The box a path ends with is painted before everything in it.
      if (from === one.length) return false;
      if (from === other.length) return true;
      // Boxes placed in three dimensions are painted by how near they are.
      if (from > 0 && one[from - 1].style.transformStyle === "preserve-3d") return null;
      const a = turnOf(one, from);
      const b = turnOf(other, from);
      if (a.turn !== b.turn) return a.turn > b.turn;
      if (a.z !== b.z) return a.z > b.z;
      const same = (at) =>
        one[at].node === other[at].node && one[at].name === other[at].name && one[at].style === other[at].style;
      if (a.at === b.at && same(a.at)) {
        from = a.at + 1;
        continue;
      }
      // Something is painted before what's in it that has a turn of its own.
      let split = from;
      while (split <= a.at && split <= b.at && same(split)) split += 1;
      if (split > a.at) return false;
      if (split > b.at) return true;
      // The order property can move a box in a flex or grid container before
      // or after its neighbours, by rules of its own.
      const moved = ({ style }) => style !== null && style.order !== "0";
      if (one.slice(split, a.at + 1).some(moved) || other.slice(split, b.at + 1).some(moved)) return null;
      return laterInOrder(one[split], other[split]);
    }
  }

  // Whether one comes after other, both of them straight inside the same
  // element, or null when one is between two pieces of the other's text.
  function laterInOrder(one, other) {
    const place = ({ name }) => (name === "::before" ? 0 : name === "::after" ? 2 : 1);
    if (place(one) !== place(other)) return place(one) > place(other);
    if (other.style === null) {
      const after = ownTextNodes(other.node).map((text) => follows(one.node, text));
      return after.every((is) => is === after[0]) ? (after[0] ?? null) : null;
    }
    return follows(one.node, other.node);
  }

  function follows(node, earlier) {
    return (earlier[its.compareDocumentPosition](node) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
  }

  // The path of a painter's box, or of its letters when letters is true, which are painted after every box in the flow.
  function painterPath({ node, name, style, letters }, pass) {
    const path = paintPath(node, name === null ? null : { node, name, style }, pass);
    return letters ? [...path, { node, name, style: null }] : path;
  }

  // The path of box's own text, a last step with no style.
  function textPath(box, pass) {
    return paintPath(box, { node: box, name: null, style: null }, pass);
  }

  // Whether all node paints is painted under box's own text, though hit
  // testing lists node first: it lists box where its background is painted,
  // and a box with a negative z-index, say, comes between that and the text.
  function underText(node, box, pass) {
    const text = textPath(box, pass);
    const own = { node, name: null, style: null };
    const boxes = pass.generated(node);
    if (boxes.some(({ other }) => other)) return false;
    return [own, ...boxes.map(({ name, style }) => ({ node, name, style }))].every(
      (painter) => paintedOver(painterPath(painter, pass), text) === false,
    );
  }

  // Whether node's own letters are at the viewport point x, y, or one of its ::before and ::after boxes has any, and may
  // be painted over box's own text.
  function lettersOver(node, box, x, y, pass) {
    const text = textPath(box, pass);
    const over = (painter) => paintedOver(painterPath({ ...painter, letters: true }, pass), text) !== false;
    const own = ownTextBoxes(node).some((rect) => holdsPoint(rect, x, y));
    return (own && over({ node, name: null })) || pass.generated(node).some((painter) => painter.letters && over({ ...painter, node }));
  }

  // Those of painters at the viewport point x, y that aren't what box is in,
  // each with whether it's painted over box's text, null when that can't be
  // told. A modal dialog and the page behind it are painted apart, so
  // what's in one is never set against what's in the other.
  function paintedAt(painters, box, x, y, pass) {
    const modal = pass.modal(box);
    const there = painters.filter(
      (painter) =>
        paintsAt(painter, x, y, pass) &&
        pass.modal(painter.node) === modal &&
        !(painter.name === null && !painter.other && isFlatAncestor(painter.node, box)),
    );
    if (there.length === 0) return there;
    const text = textPath(box, pass);
    return there.map((painter) => ({ painter, over: painter.other ? null : paintedOver(painterPath(painter, pass), text) }));
  }

  // Whether what node paints, something the text at the viewport point x, y
  // is in, is painted there too: the text may have been moved out of its box.
  function isUnder(node, x, y, pass) {
    return paintsCanvas(node, pass) || inOwnBox(node, x, y);
  }

  // Whether one of painters is painted at the viewport point x, y under
  // element's text and over the nearest thing element is in that paints a
  // solid colour or a picture.
  function somethingBetween(painters, element, x, y, pass) {
    const under = paintedAt(painters, element, x, y, pass).filter(({ painter, over }) => over !== true && !painter.letters);
    if (under.length === 0) return false;
    let ground = element;
    while (ground !== null && (boxPaint(pass.style(ground)) === null || !isUnder(ground, x, y, pass))) ground = flatParent(ground);
    if (ground === null || paintsCanvas(ground, pass)) return true;
    const path = paintPath(ground, null, pass);
    return under.some(({ painter }) => paintedOver(painterPath(painter, pass), path) !== false);
  }

  // What those of painters painted over box do to it at the viewport point
  // x, y, as pointCover() says.
  function coverFrom(painters, box, x, y, pass) {
    let unknown = false;
    let pinned = false;
    for (const { painter, over } of paintedAt(painters, box, x, y, pass)) {
      if (over === false || (painter.paint === null && !painter.letters)) continue;
      if (over === null) unknown = true;
      else if (staysOver(painter, box, pass)) pinned ||= painter.paint === "solid";
      else if (painter.paint === "solid" && surelyPaintsAt(painter, x, y)) return COVERED;
      else unknown = true;
    }
    if (pinned) return PINNED;
    return unknown ? UNKNOWN : VISIBLE;
  }

  // Whether painter stays put while the page scrolls target under it.
  function staysOver({ node, name, style }, target, pass) {
    return (name !== null && (style.position === "fixed" || style.position === "sticky")) || pinnedOver(node, target, pass);
  }

  // What's over box at the viewport point x, y, where hit testing doesn't
  // find it. A modal dialog is painted over all that isn't in it.
  function unfoundCover(box, x, y, pass) {
    if (cutOff(box, x, y, pass)) return CUT_OFF;
    const dialog = (painter) =>
      painter.paint === "solid" && paintsAt(painter, x, y, pass) && !isFlatAncestor(pass.modal(painter.node), box);
    if (pass.modalPainters().some(dialog)) return PINNED;
    const cover = coverFrom(pass.pagePainters(), box, x, y, pass);
    const unasked = pass.modals().length > 0 || composedClosest(box, "[inert]") !== null;
    return cover === VISIBLE && !unasked ? LOST : cover;
  }

  // Whether something solid is painted over box at the viewport point x, y.
  // Something pinned over it, a fixed or sticky element, a dialog or a
  // popover, gives PINNED rather than COVERED: the page scrolls under it, so
  // what a header, a banner or a dialog covers at one step shows at another.
  function pointCover(box, x, y, pass) {
    const behind = backdropOver(box, x, y, pass);
    return behind === VISIBLE ? coverAt(box, x, y, pass) : behind;
  }

  // What the open popovers' backdrops do to box at the viewport point x, y:
  // PINNED under a solid one, as a reader closes the popover to see on, and
  // UNKNOWN under a picture, or when box is in the top layer too, where the
  // last to open is over the others.
  function backdropOver(box, x, y, pass) {
    const over = pass.popoverBackdrops().filter(
      ({ node, rect }) => x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom && !isFlatAncestor(node, box),
    );
    if (over.length === 0) return VISIBLE;
    if (composedClosest(box, ":modal, :popover-open") !== null) return UNKNOWN;
    return over.some(({ paint }) => paint === "solid") ? PINNED : UNKNOWN;
  }

  function coverAt(box, x, y, pass) {
    const stack = stackAt(box, x, y);
    const index = stack.indexOf(box);
    if (index < 0) return unfoundCover(box, x, y, pass);
    let unknown = false;
    let pinned = false;
    for (let above = 0; above < index; above += 1) {
      const node = stack[above];
      const { paint, pinned: generatedPinned, unnamed } = coverPaint(node, x, y, stack.lastIndexOf(node) > above, pass);
      if (paint === null) continue;
      if (!unnamed && underText(node, box, pass)) {
        // Letters are painted after the boxes, and can be solid blocks.
        unknown ||= lettersOver(node, box, x, y, pass);
        continue;
      }
      if (generatedPinned || pinnedOver(node, box, pass)) {
        if (paint === "solid" || paint === "mixed") pinned = true;
        continue;
      }
      if (paint === "solid") return COVERED;
      unknown = true;
    }
    const inert = coverFrom(pass.inertPainters(), box, x, y, pass);
    if (inert === COVERED) return COVERED;
    if (pinned || inert === PINNED) return PINNED;
    return unknown ? UNKNOWN : inert;
  }

  // The pieces of each inline box element's text is in that paints something,
  // for those in several: on more than one line, or on both sides of a block.
  // Each piece is painted over what's in the ones before it.
  function paintedPieces(element, pass) {
    const boxes = [];
    for (let node = element; node !== null; node = flatParent(node)) {
      const s = pass.style(node);
      if (s.display !== "inline" || boxPaint(s) === null) continue;
      const pieces = [...node[its.getClientRects]()];
      if (pieces.length > 1) boxes.push(pieces);
    }
    return boxes;
  }

  // Whether two of a box's pieces are at the viewport point x, y, so that one
  // may be painted over the text in the other.
  function piecesMeet(boxes, x, y) {
    const at = (rect) => x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom;
    return boxes.some((pieces) => pieces.filter(at).length > 1);
  }

  // VISIBLE when hit testing finds one of rects with nothing solid over any
  // point it tries, COVERED when something solid is over every point it can
  // try, PINNED when that's so and something pinned is over one of them,
  // IN_BOX when a box that scrolls cuts all of it off where it is now, and
  // OFF_SCREEN when no point is on screen to try. Points under a picture, or
  // where what's over the text can't be told, count as visible, and element
  // goes in unjudgedCover. Where all the text that isn't cut off is covered,
  // or the browser finds none of it, its pixels decide too, as the rest may be
  // in sight in a box that scrolls. So do they where something solid leaves
  // some points in sight, which can be a slit too thin to read through, and
  // where two pieces of a box the text is in meet.
  function coverOf(element, box, rects, pass) {
    let tried = false;
    let unknown = false;
    let pinned = false;
    let covered = false;
    let cut = false;
    let lost = false;
    let shown = false;
    const broken = paintedPieces(element, pass);
    for (const rect of rects) {
      let clear = false;
      let hidden = false;
      let met = false;
      for (const [across, down] of COVER_POINTS) {
        const x = rect.left + rect.width * across;
        const y = rect.top + rect.height * down;
        if (!onScreen(x, y)) continue;
        tried = true;
        const cover = pointCover(box, x, y, pass);
        if (cover === VISIBLE && piecesMeet(broken, x, y)) met = true;
        else if (cover === VISIBLE && !mayCoverItself(box, x, y, pass)) clear = true;
        else if (cover === VISIBLE || cover === UNKNOWN) unknown = true;
        else if (cover === PINNED) pinned = true;
        else if (cover === CUT_OFF) cut = true;
        else if (cover === LOST) lost = true;
        else hidden = true;
      }
      if (clear && !hidden && !met) return VISIBLE;
      shown ||= clear || met;
      covered ||= hidden;
    }
    if (!tried) return OFF_SCREEN;
    if (shown) {
      unjudgedCover.set(element, COVERED_REASON);
      return VISIBLE;
    }
    // Once a check has had none of it cut off and all of it covered, scrolling its box part of the way past it shows no more.
    const partCovered = cut && covered && !pinned && seen.get(element)?.covered !== true;
    if (unknown || lost || partCovered) {
      unjudgedCover.set(element, unknown ? INK_COVER_REASON : lost ? "clipped" : COVERED_REASON);
      return VISIBLE;
    }
    unjudgedCover.delete(element);
    if (pinned) return PINNED;
    if (covered) return COVERED;
    return cut && scrollerOf(element) !== null ? IN_BOX : VISIBLE;
  }

  // The nearest box element is in, the page aside, that a reader can scroll, or null.
  function scrollerOf(element) {
    for (let node = flatParent(element); node !== null; node = flatParent(node)) {
      if (!isPage(node) && Object.values(scrollsAlong(node)).some(Boolean)) return node;
    }
    return null;
  }

  // Which ways a reader can scroll node.
  function scrollsAlong(node) {
    const down = node[its.scrollHeight] > node[its.clientHeight] + 1;
    const across = node[its.scrollWidth] > node[its.clientWidth] + 1;
    if (!down && !across) return { down, across };
    const { overflowX, overflowY } = getComputedStyle(node);
    const scrolls = (overflow) => overflow === "auto" || overflow === "scroll";
    return { down: down && scrolls(overflowY), across: across && scrolls(overflowX) };
  }

  // The first few boxes of element's own text.
  function ownTextBoxes(element) {
    const boxes = [];
    for (const rect of readableBoxes(element)) {
      boxes.push(rect);
      if (boxes.length >= MAX_COVER_BOXES) break;
    }
    return boxes;
  }

  // Some of the letters of element's own text that nothing cuts off, as
  // letterBox() gives them, or of all of them when everything is cut off, or
  // the boxes of its text where the browser doesn't say where they are, as
  // for a <select>'s options.
  function letterBoxes(element, pass) {
    const places = [];
    for (const node of ownTextNodes(element)) {
      for (const letter of node.data.matchAll(/\S/gu)) {
        if (places.length >= MAX_LETTERS_FROM) break;
        places.push([node, letter.index, letter.index + letter[0].length]);
      }
    }
    const style = getComputedStyle(element);
    const range = document.createRange();
    const rectOf = ([node, start, end]) => {
      range.setStart(node, start);
      range.setEnd(node, end);
      return range.getBoundingClientRect();
    };
    const spread = (all) => all.filter((_, index) => index % Math.ceil(all.length / MAX_LETTERS) === 0);
    const isCut = (place) => {
      const rect = rectOf(place);
      return cutOff(element, rect.left + rect.width / 2, rect.top + rect.height / 2, pass);
    };
    let chosen = spread(places);
    if (chosen.some(isCut)) {
      const whole = places.filter((place) => !isCut(place));
      if (whole.length > 0) chosen = spread(whole);
    }
    const boxes = [];
    for (const place of chosen) {
      const rect = rectOf(place);
      if (rect.width > 0 && rect.height > 0) boxes.push(letterBox(rect, place[0].data.slice(place[1], place[2]), style));
    }
    if (boxes.length > 0) return boxes;
    return ownTextBoxes(element).map(({ left, right, top, bottom }) => {
      const em = Math.min(bottom - top, parseFloat(style.fontSize));
      return { left, right, top, bottom, isLetter: true, across: 0, down: em * MIN_SHOWN_PART, em, turned: false };
    });
  }

  function anyOnScreen(rects) {
    return rects.some(
      (rect) => rect.right > 0 && rect.bottom > 0 && rect.left < window.innerWidth && rect.top < window.innerHeight,
    );
  }

  // Text the styles can't judge, on or under a picture, is judged from its
  // pixels: render.py takes a screenshot of the text's boxes, inkOff() takes
  // the text's ink away, render.py takes another, and inkCompare() looks at
  // each letter's place for a pixel the ink changed enough to see. Text with
  // few letters that show can't be read: a dark spot behind white letters
  // brings out the corner of one. Texts on screen together whose ink
  // can't reach each other share one pair of screenshots, which settles those
  // that show. The rest are looked at again one by one, and text whose ink
  // changes nothing a reader could see is hidden, for one of these reasons.
  const INK_COVER_REASON = "covered by something drawn over it";
  const INK_CONTRAST_REASON = "coloured like what's behind it";
  // The least part of a text's letters that has to show, out of at most this
  // many of them, spread evenly over this many at its start.
  const MIN_LETTERS_SHOWN = 0.25;
  const MAX_LETTERS = 60;
  const MAX_LETTERS_FROM = 400;
  // The most pixels one screenshot may have: a few lines of text.
  const MAX_INK_PIXELS = 400000;
  // Everything that paints a text's glyphs, and transitions, which would
  // fade the change in rather than make it at once. The text's color stays,
  // since an outline or a line drawn over the letters can be in it.
  const INK_OFF = [
    ["-webkit-text-fill-color", "transparent"],
    ["-webkit-text-stroke-color", "transparent"],
    ["text-shadow", "none"],
    ["fill", "transparent"],
    ["stroke", "transparent"],
    ["transition", "none"],
  ];
  // A CSS highlight paints the letters it reaches in its own color, over any
  // the element has, and so do SELECTED, which go over every highlight.
  const SELECTED = ["::selection", "::target-text"];
  const HIGHLIGHT_INK_OFF = [
    ["color", "transparent"],
    ["-webkit-text-fill-color", "transparent"],
    ["-webkit-text-stroke-color", "transparent"],
    ["text-shadow", "none"],
  ];
  // What the elements and generated boxes in a text inherit of its ink. They
  // keep their own while it's gone, or letters of theirs over a hidden text
  // would go with it and pass for its own.
  const INHERITED_INK = INK_OFF.map(([property]) => property).filter((property) => property !== "transition");
  const GENERATED_BOXES = ["::before", "::after"];
  // A colour and a name no page can guess.
  const MARKED = `rgb(${crypto.getRandomValues(new Uint8Array(3)).join(", ")})`;
  const HELD = `--loupe-${crypto.getRandomValues(new Uint32Array(2)).join("-")}`;
  // The custom property that holds what the ink of box, one element
  // generates or one of SELECTED, has for property.
  const inkHeld = (box, property) => `${HELD}${box.replace("::", "-")}-${property}`;
  const INK_ATTRIBUTE = "data-loupe-ink";
  const INK_KEPT_ATTRIBUTE = "data-loupe-ink-kept";
  const INK_INSIDE_ATTRIBUTE = "data-loupe-ink-inside";
  const INK_CLEAR_ATTRIBUTE = "data-loupe-ink-clear";
  const INK_APART_ATTRIBUTE = "data-loupe-ink-apart";
  let inkSheet = null;
  // The elements inkCandidates() chose, the ones judged either way, and the
  // ones no scrolling brought into sight. inkQueue holds those left to look
  // at, each with whether it's to be by itself, and inkGroup those in the
  // look being taken, whose screenshots are of inkArea.
  let inkElements = [];
  const inkJudged = new Set();
  const inkOutOfSight = new Set();
  let inkQueue = [];
  let inkGroup = [];
  let inkArea = null;
  let inkGlass = [];
  // How to put back what inkPrepare() and inkOff() changed.
  let inkUndo = [];
  let inkChanged = new Set();
  let inkHolders = new Set();

  // Sets property on element's inline style, outranking the page's own
  // rules, and remembers how to put back what was there.
  function overrideStyle(element, property, value) {
    const before = element[its.style].getPropertyValue(property);
    const priority = element[its.style].getPropertyPriority(property);
    element[its.style].setProperty(property, value, "important");
    inkChanged.add(element);
    inkUndo.push(() => {
      if (before === "") element[its.style].removeProperty(property);
      else element[its.style].setProperty(property, before, priority);
    });
  }

  function isFlatAncestor(node, element) {
    for (let current = element; current !== null; current = flatParent(current)) {
      if (current === node) return true;
    }
    return false;
  }

  function asImportant(declarations) {
    return declarations.map(([property, value]) => `${property}: ${value} !important;`).join(" ");
  }

  // Marks element with attribute and puts the stylesheet that says what
  // each mark does in its document or shadow root.
  function markForInk(element, attribute) {
    if (inkSheet === null) {
      inkSheet = new CSSStyleSheet();
      const selector = `[${INK_ATTRIBUTE}]`;
      const selected = SELECTED.map((box) => {
        const held = HIGHLIGHT_INK_OFF.map(([property]) => [property, `var(${inkHeld(box, property)})`]);
        return `[${INK_INSIDE_ATTRIBUTE}]${box} { ${asImportant(held)} } ${selector}${box} { ${asImportant(HIGHLIGHT_INK_OFF)} }`;
      });
      const keepers = GENERATED_BOXES.map((box) => {
        const held = INHERITED_INK.map((property) => [property, `var(${inkHeld(box, property)})`]);
        return `[${INK_KEPT_ATTRIBUTE}]${box} { ${asImportant(held)} }`;
      });
      inkSheet.replaceSync(
        `@layer loupe-ink { ${selector}, ${selector}::first-line, ${selector}::first-letter { ${asImportant(INK_OFF)} } ` +
          `${keepers.join(" ")} ` +
          // A box's first letter with a rule of its own is drawn apart, and a dotted or wavy line starts again after it:
          // in the first screenshot too, or the line's move would pass for the letters.
          `[${INK_APART_ATTRIBUTE}]::first-letter { transition: none !important; } ` +
          `[${INK_CLEAR_ATTRIBUTE}]::backdrop { opacity: 0 !important; transition: none !important; } ` +
          `${selected.join(" ")} ${selector}::highlight(${HELD}) { ${asImportant(HIGHLIGHT_INK_OFF)} } }`,
      );
    }
    const root = element[its.getRootNode]();
    const holder = root instanceof ShadowRoot ? root : document;
    if (!inkHolders.has(holder)) {
      inkHolders.add(holder);
      holder.adoptedStyleSheets = [...holder.adoptedStyleSheets, inkSheet];
      inkUndo.push(() => {
        const sheets = [...holder.adoptedStyleSheets];
        sheets.splice(sheets.lastIndexOf(inkSheet), 1);
        holder.adoptedStyleSheets = sheets;
      });
    }
    element[its.setAttribute](attribute, "");
    inkChanged.add(element);
    inkUndo.push(() => element[its.removeAttribute](attribute));
  }

  // The elements drawn right inside element: a slot's or a shadow root's in
  // place of its own children.
  function flatChildren(element) {
    if (element instanceof HTMLSlotElement && element.assignedNodes().length > 0) return element.assignedElements();
    return [...(shadowRootOf(element) ?? element)[its.children]];
  }

  // Whether a box styled s breaks the line of text it's in, as a block does.
  function isBlock({ display, float, position }) {
    if (float !== "none" || position === "absolute" || position === "fixed") return false;
    return !/^(?:none|contents|inline|ruby|table-|math$)/.test(display);
  }

  // Ends every transition running in elements, as setting their styles and
  // putting them back can start one.
  function finishTransitions(elements) {
    for (const element of elements) {
      for (const animation of element[its.getAnimations]({ subtree: true })) {
        if (animation instanceof CSSTransition) animation.finish();
      }
    }
  }

  // Puts back what a look changed, at once: a text fading back in would
  // change the next one's screenshots.
  function restoreInk() {
    const undo = inkUndo;
    const changed = inkChanged;
    inkUndo = [];
    inkChanged = new Set();
    inkHolders = new Set();
    for (const step of undo.reverse()) step();
    finishTransitions(changed);
  }

  // The values of INHERITED_INK that element, or a box it generates, has.
  function inkOf(element, box) {
    const s = getComputedStyle(element, box);
    return INHERITED_INK.map((property) => s.getPropertyValue(property));
  }

  // What to set on element, as [element, property, value], for the boxes it
  // generates to keep their ink.
  function inkOfGenerated(element) {
    const drawn = GENERATED_BOXES.filter((box) => !["none", "normal"].includes(getComputedStyle(element, box).content));
    return drawn.flatMap((box) => inkOf(element, box).map((value, at) => [element, inkHeld(box, INHERITED_INK[at]), value]));
  }

  // What to set on element, as [element, property, value], for its letters
  // that are selected, or that a link marks, to keep their ink: what an
  // element gives those passes to what's in it. Letters that seem clear can be
  // in the colour of a highlight under the selection, which nothing tells, so
  // they're taken for solid.
  function inkOfSelected(element) {
    return SELECTED.flatMap((box) => {
      const s = getComputedStyle(element, box);
      return HIGHLIGHT_INK_OFF.map(([property]) => {
        const value = s.getPropertyValue(property);
        const clear = property.endsWith("color") && !(parseColor(value)?.[3] === 1);
        return [element, inkHeld(box, property), clear ? "#000" : value];
      });
    });
  }

  // Takes the letters of elements that highlights reach away from them, with
  // one of loupe's own over them all. A rule for their elements'
  // ::highlight() would pass to what's in those, and take its letters too. A
  // highlight draws the lines through and under letters in its own colour, so
  // letters none reaches are left out: their lines would go with them.
  function takeFromHighlights(elements, pass) {
    const lit = pass.highlighted();
    if (lit.size === 0) return;
    const ranges = elements.flatMap(ownTextNodes).flatMap((node) =>
      (lit.get(node) ?? []).map(([from, to]) => {
        const range = new Range();
        range.setStart(node, from);
        range.setEnd(node, to);
        return range;
      }),
    );
    const highlight = new Highlight(...ranges);
    highlight.priority = 2 ** 31 - 1;
    CSS.highlights.set(HELD, highlight);
    inkUndo.push(() => CSS.highlights.delete(HELD));
  }

  // What to set on each of elements, as [element, property, value], for it
  // and all that inherits its ink to keep what they have. Ink that follows an
  // element's colour follows that of whatever inherits it, and
  // getComputedStyle() gives it as if it had been set to that colour, so it's
  // told apart by changing the colour for a moment. Ink that only partly
  // follows can't be set, and stays as it is.
  function inkPassedOn(elements) {
    const own = elements.map((element) => ({ color: getComputedStyle(element).color, ink: inkOf(element) }));
    for (const element of elements) overrideStyle(element, "transition", "none");
    const steps = inkUndo.length;
    for (const element of elements) overrideStyle(element, "color", MARKED);
    const marked = elements.map((element) => inkOf(element));
    for (const unmark of inkUndo.splice(steps).reverse()) unmark();
    return elements.flatMap((element, index) => {
      const { color, ink } = own[index];
      return marked[index]
        .map((value, at) => [element, INHERITED_INK[at], value.replaceAll(MARKED, "currentcolor")])
        .filter((_, at) => marked[index][at].replaceAll(MARKED, color) === ink[at]);
    });
  }

  // Whether letters that aren't element's own go along with its ink, whatever
  // keepInkInside() does: those in its shadow root, which can be in what holds
  // a slot, and those of a child whose ink partly follows its own. Hit testing
  // doesn't list letters, so nothing says what text they're on.
  const takesOthers = new WeakMap();
  function takesOthersLetters(element) {
    let takes = takesOthers.get(element);
    if (takes === undefined) {
      const children = flatChildren(element).filter((child) => child[its.style] !== undefined);
      takes = shadowRootOf(element) !== null || inkPassedOn(children).length < children.length * INHERITED_INK.length;
      restoreInk();
      takesOthers.set(element, takes);
    }
    return takes;
  }

  // Gives what's in each text of elements its own ink, so inkOff() takes away
  // nothing but theirs. A slot can hold a text, so what a slot is in goes on
  // inheriting.
  function keepInkInside(elements) {
    const holders = [];
    const children = [];
    for (const element of elements) {
      if (element[its.localName] === "select") continue;
      const slotted = shadowRootOf(element) !== null;
      const holding = [element];
      for (const holder of holding) {
        for (const child of flatChildren(holder)) {
          if (slotted && (child[its.localName] === "slot" || child[its.querySelector]("slot") !== null)) holding.push(child);
          else if (child[its.style] !== undefined) children.push(child);
        }
      }
      holders.push(...holding);
    }
    const passedOn = inkPassedOn(children);
    const generated = holders.flatMap(inkOfGenerated);
    const selected = children.flatMap(inkOfSelected);
    // Only a box has a first letter, and a rule for one on an element without can move its text.
    const boxed = holders.filter((holder) => !["contents", "inline"].includes(getComputedStyle(holder).display));
    for (const holder of holders) markForInk(holder, INK_KEPT_ATTRIBUTE);
    for (const holder of boxed) markForInk(holder, INK_APART_ATTRIBUTE);
    for (const child of children) markForInk(child, INK_INSIDE_ATTRIBUTE);
    for (const [element, property, value] of [...generated, ...selected, ...passedOn]) overrideStyle(element, property, value);
  }

  // What a box draws outside its edges, over what's beside it, and hit
  // testing can't find: an outline at least this thick, or a shadow at least
  // this far out and nearly solid.
  const MIN_RING_PX = 4;
  const MAX_RINGS = 200;

  function grown(rect, by) {
    return { left: rect.left - by, top: rect.top - by, right: rect.right + by, bottom: rect.bottom + by };
  }

  function overlap(one, other) {
    return one.left < other.right && one.right > other.left && one.top < other.bottom && one.bottom > other.top;
  }

  // Each outline and shadow on the page that could cover text, as the box it
  // paints within, the box inside that it leaves alone, and the fixed or
  // sticky element it's in, if any: text that isn't in the same one scrolls
  // out from under it. shortcut: the first MAX_RINGS.
  function ringsOn(pass) {
    const rings = [];
    if (document.body === null) return rings;
    forEachComposed(document.body, (node) => {
      if (node[its.nodeType] !== Node.ELEMENT_NODE || rings.length >= MAX_RINGS) return;
      const s = pass.style(node);
      const width = s.outlineStyle === "none" ? 0 : parseFloat(s.outlineWidth);
      const shadows = shadowsOf(s.boxShadow).filter(
        ({ color, inset, lengths: [x = 0, y = 0, blur = 0, spread = 0] }) =>
          !inset && (color === null || color[3] >= 0.5) && Math.max(Math.abs(x), Math.abs(y)) + spread - blur >= MIN_RING_PX,
      );
      if ((width < MIN_RING_PX && shadows.length === 0) || !node[its.checkVisibility]()) return;
      const pin = pass.pin(node);
      const box = node[its.getBoundingClientRect]();
      if (width >= MIN_RING_PX) {
        const offset = parseFloat(s.outlineOffset) || 0;
        rings.push({ pin, outer: grown(box, offset + width), inner: grown(box, offset) });
      }
      for (const { lengths: [x = 0, y = 0, , spread = 0] } of shadows) {
        const moved = { left: box.left + x, top: box.top + y, right: box.right + x, bottom: box.bottom + y };
        rings.push({ pin, outer: grown(moved, spread), inner: box });
      }
    });
    return rings;
  }

  function underRing(element, rings, pass) {
    const own = pass.pin(element);
    const beside = rings.filter(({ pin }) => pin === own);
    if (beside.length === 0) return false;
    return ownTextBoxes(element).some((rect) =>
      beside.some(
        ({ outer, inner }) =>
          overlap(rect, outer) &&
          !(rect.left >= inner.left && rect.right <= inner.right && rect.top >= inner.top && rect.bottom <= inner.bottom),
      ),
    );
  }

  // The block whose lines element's text is in, or null.
  function blockAround(element, pass) {
    let block = element;
    while (block !== null && /^(?:inline|contents|ruby)/.test(pass.style(block).display)) {
      if (/^inline-./.test(pass.style(block).display)) break;
      block = flatParent(block);
    }
    return block;
  }

  // Whether a rule draws the first line or letter of the block element's text
  // is in differently from the rest, in one of properties, or its first line
  // on a background, which the element's own styles don't say.
  const LINE_INK = ["webkitTextFillColor", "webkitTextSecurity", "visibility"];
  const LINE_WORDS = [...LINE_INK, "fontSize", "letterSpacing", "wordSpacing"];
  const LINE_REACH = [...LINE_INK, "fontFamily", "fontSize", "textShadow", "webkitTextStrokeWidth"];
  function firstLineApart(element, pass, properties = LINE_INK) {
    const block = blockAround(element, pass);
    if (block === null) return false;
    const own = pass.style(block);
    return ["::first-line", "::first-letter"].some((name) => {
      const s = getComputedStyle(block, name);
      if (name === "::first-line" && properties === LINE_INK && !(transparent(s.backgroundColor) && s.backgroundImage === "none")) return true;
      return properties.some((property) => s[property] && s[property] !== own[property]);
    });
  }

  // What keeps element's ink from showing, when its own styles don't say.
  function noInkReason(element, pass) {
    if (firstLineApart(element, pass, ["visibility"])) return "visibility:hidden";
    return firstLineApart(element, pass) ? CONTRAST_REASON : INK_CONTRAST_REASON;
  }

  function transparent(value) {
    const color = parseColor(value);
    return color !== null && color[3] === 0;
  }

  // The smallest box holding rects, cut to the viewport and kept within
  // MAX_INK_PIXELS, in whole pixels, or null when nothing of it is on screen.
  // A rect larger than that is taken whole, as a strip of letters that tall
  // can be empty.
  function inkClip(rects) {
    let left = Infinity;
    let top = Infinity;
    let right = -Infinity;
    let bottom = -Infinity;
    for (const rect of rects) {
      const next = {
        left: Math.max(Math.floor(Math.min(left, rect.left)), 0),
        top: Math.max(Math.floor(Math.min(top, rect.top)), 0),
        right: Math.min(Math.ceil(Math.max(right, rect.right)), window.innerWidth),
        bottom: Math.min(Math.ceil(Math.max(bottom, rect.bottom)), window.innerHeight),
      };
      if (next.right <= next.left || next.bottom <= next.top) continue;
      if ((next.right - next.left) * (next.bottom - next.top) > MAX_INK_PIXELS && left !== Infinity) break;
      ({ left, top, right, bottom } = next);
    }
    if (left === Infinity) return null;
    return { x: left, y: top, width: right - left, height: bottom - top };
  }

  const NO_COVERS = new Set();

  // The fixed and sticky elements, dialogs and popovers over element's text,
  // in box, on screen now.
  function pinnedCovers(element, box, pass, rects = ownTextBoxes(element)) {
    const covers = new Set();
    for (const rect of rects) {
      for (const [across, down] of COVER_POINTS) {
        const x = rect.left + rect.width * across;
        const y = rect.top + rect.height * down;
        if (!onScreen(x, y)) continue;
        const stack = stackAt(box, x, y);
        const below = stack.indexOf(box);
        for (const node of below < 0 ? stack : stack.slice(0, below)) {
          if (pinnedOver(node, element, pass) && !underText(node, box, pass)) covers.add(pass.pin(node));
        }
        const unfound = below < 0 ? pass.pagePainters() : pass.inertPainters();
        for (const { painter, over } of paintedAt(unfound, box, x, y, pass)) {
          if (over === true && pinnedOver(painter.node, element, pass)) covers.add(pass.pin(painter.node));
        }
      }
    }
    // One outside the HTML, SVG and MathML namespaces has no inline style to take it away with.
    return new Set([...covers].filter((cover) => cover[its.style] !== undefined));
  }

  function boxHolding(element, pass) {
    return pass.style(element).display === "contents" ? nearestBoxedAncestor(element, pass) : element;
  }

  // Whether matrix leaves letters as they are, only somewhere else.
  function onlyMoves({ m11, m12, m14, m21, m22, m24, m44 }) {
    return m11 === 1 && m12 === 0 && m21 === 0 && m22 === 1 && m14 === 0 && m24 === 0 && m44 === 1;
  }

  // The most text whose letters are measured, and the most boxes it can be in.
  const MAX_MEASURED = 10000;
  const MAX_INK_BOXES = 100;
  let inkRuler = null;

  // Measures text in the font of s, or null when the canvas can't read it.
  function rulerFor(s) {
    inkRuler ??= document.createElement("canvas").getContext("2d");
    // A font the canvas can't read leaves the one it had.
    const unread = "1px serif";
    inkRuler.font = unread;
    inkRuler.font = `${s.fontStyle} ${s.fontWeight} ${s.fontSize} ${s.fontFamily}`;
    return inkRuler.font === unread ? null : inkRuler;
  }

  // Letters and digits, whose shapes have to show for text to be read. Any
  // slit shows a dash whole.
  const LETTER = /[\p{L}\p{N}]/u;
  // How much of a letter's own height and width has to show: at half its
  // height an "e" is an "o", a "c" or an "a". No more of the height than
  // MIN_SHOWN_PART of its line, which is half of a capital.
  const MIN_LETTER_HEIGHT = 0.55;
  const MIN_LETTER_WIDTH = 0.4;
  // How sharp a letter has to be: the most its ink changes from one pixel to
  // the next along its line, as a part of the most ink it has, times its
  // font's size in pixels. Letters with no blur have that size or near it. A
  // blur of 0.15 of the size leaves 2.2 to 3.3, where words can still be made
  // out, one of a fifth 1.4 to 2, where they hardly can, and one of a quarter
  // 0.9 to 1.5. Only along the line, since the edge of a pane of glass runs
  // along it, and is sharp however blurred the letters under it are.
  const MIN_SHARPNESS = 1.5;

  // The box of letter, drawn in the font of s, with how many of its rows and
  // columns of pixels the ink has to show in for it to be read, its font's
  // size as drawn, and whether its line runs down the page, as it can be set
  // or turned to. Its letters are then as wide as the line is thick.
  function letterBox({ left, right, top, bottom }, letter, s) {
    const [width, height] = [right - left, bottom - top];
    const box = { left, right, top, bottom, isLetter: LETTER.test(letter), across: 0, down: 0, em: parseFloat(s.fontSize), turned: false };
    const size = rulerFor(s)?.measureText(s.textTransform === "uppercase" ? letter.toUpperCase() : letter);
    if (size === undefined) return box;
    const line = size.fontBoundingBoxAscent + size.fontBoundingBoxDescent;
    const step = size.width + (parseFloat(s.letterSpacing) || 0);
    const inkHeight = (size.actualBoundingBoxAscent + size.actualBoundingBoxDescent) / line;
    const inkWidth = (size.actualBoundingBoxLeft + size.actualBoundingBoxRight) / step;
    const down = Math.min(inkHeight * MIN_LETTER_HEIGHT, MIN_SHOWN_PART);
    const across = Math.min(inkWidth, 1) * MIN_LETTER_WIDTH;
    if (!(down > 0 && across > 0)) return box;
    const turned = height > width !== line > step;
    const em = (box.em * (turned ? width : height)) / line;
    return { ...box, across: width * (turned ? down : across), down: height * (turned ? across : down), em, turned };
  }

  // Whether something goes along with the ink of element, styled s, that isn't
  // in the boxes of its text, and so could be over another's: a list marker,
  // what the browser makes to scroll it, or a line a highlight or a selection
  // draws. Each can be of any size, and letters aren't hit.
  function inkElsewhere(element, s, pass) {
    const lit = pass.highlighted();
    return (
      (s.display.includes("list-item") &&
        (s.listStyleType !== "none" || getComputedStyle(element, "::marker").content !== "normal")) ||
      pass.generated(element).some((box) => box.other) ||
      (lit.size > 0 && ownTextNodes(element).some((node) => lit.has(node))) ||
      selected(element)
    );
  }

  // The boxes of element's text, all on screen, and how far its ink can come
  // out of them, above or below and to each side: accents can be piled up as
  // high as a page likes. null for text whose ink has other ways out, such as
  // a shadow, a filter or a reflection, or takes other letters along, which is
  // judged by itself. covers are what's over it and taken away for the look,
  // with any frosted glass in them. With partly, text that runs on past the
  // screen is judged by the boxes on it, and a shadow doesn't count, as it's
  // gone from both screenshots.
  function inkReach(element, covers, pass, partly = false) {
    if (!(element instanceof HTMLElement) || drawnByBrowser(element)) return null;
    const rects = [];
    for (const rect of readableBoxes(element)) {
      const onScreenWhole =
        rect.left >= 0 && rect.top >= 0 && rect.right <= window.innerWidth && rect.bottom <= window.innerHeight;
      if (partly && !overlap(rect, wholeScreen())) continue;
      if ((!onScreenWhole && !partly) || rects.length >= MAX_INK_BOXES) return null;
      rects.push(rect);
    }
    const s = pass.style(element);
    const matrix = pass.matrix(element);
    if (
      rects.length === 0 ||
      (s.textShadow !== "none" && !partly) ||
      parseFloat(s.webkitTextStrokeWidth) > 0 ||
      s.writingMode !== "horizontal-tb" ||
      (matrix !== null && !onlyMoves(matrix)) ||
      pass.paintsLetters(element) !== null ||
      // A line drawn with its letters can be anywhere, and changes along with them even in a colour of its own.
      s.textDecorationLine !== "none" ||
      firstLineApart(element, pass, LINE_REACH) ||
      inkElsewhere(element, s, pass) ||
      takesOthersLetters(element)
    ) {
      return null;
    }
    for (let node = element; node !== null; node = flatParent(node)) {
      const { filter, webkitBoxReflect } = pass.style(node);
      if (filter !== "none" || (webkitBoxReflect ?? "none") !== "none") return null;
    }
    const text = ownTextNodes(element)
      .map((node) => node.data)
      .join(" ");
    if (text.length > MAX_MEASURED) return null;
    const blurred = inkGlass.some(
      (node) =>
        !isFlatAncestor(node, element) &&
        ![...covers].some((cover) => isFlatAncestor(cover, node)) &&
        rects.some((rect) => overlap(rect, node[its.getBoundingClientRect]())),
    );
    if (blurred) return null;
    const ruler = rulerFor(s);
    if (ruler === null) return null;
    const size = ruler.measureText(s.textTransform === "none" ? text : `${text} ${text.toUpperCase()}`);
    const height = Math.max(...rects.map((rect) => rect.height));
    const scale = height / (size.fontBoundingBoxAscent + size.fontBoundingBoxDescent);
    if (!Number.isFinite(scale)) return null;
    const above = size.actualBoundingBoxAscent - size.fontBoundingBoxAscent;
    const below = size.actualBoundingBoxDescent - size.fontBoundingBoxDescent;
    const beside = Math.max(size.actualBoundingBoxLeft, size.actualBoundingBoxRight - size.width, 0) * scale;
    return {
      element,
      rects,
      upright: Math.max(above, below, 0) * scale + 2,
      // Any letter can end a line of text on several, and how far it leans out isn't in the measure of the whole.
      beside: (rects.length === 1 ? beside : Math.max(beside, height)) + 2,
    };
  }

  function inkTouches(one, other) {
    const reaches = ({ rects, upright, beside }, others) =>
      rects.some((rect) => {
        const around = {
          left: rect.left - beside,
          top: rect.top - upright,
          right: rect.right + beside,
          bottom: rect.bottom + upright,
        };
        return others.some((box) => overlap(around, box));
      });
    return reaches(one, other.rects) || reaches(other, one.rects);
  }

  // The texts waiting to be looked at that can be judged from the same
  // screenshots as lead, whose text is in sight under covers, lead's own
  // first, or none when lead has to be judged by itself. All are under the
  // same covers, as one taken away for lead could be what another is on.
  function textsInSightWith(lead, covers, pass) {
    const first = inkReach(lead, covers, pass);
    if (first === null) return [];
    const chosen = [first];
    for (const { element, alone } of inkQueue) {
      if (alone || element === lead || !element[its.isConnected]) continue;
      const next = inkReach(element, covers, pass);
      if (next === null || chosen.some((one) => inkTouches(one, next))) continue;
      const box = boxHolding(element, pass);
      if (box === null) continue;
      const over = pinnedCovers(element, box, pass);
      if (over.size === covers.size && [...over].every((node) => covers.has(node))) chosen.push(next);
    }
    return chosen;
  }

  // Brings element's text, in box, to the middle of the viewport. What's
  // behind text in a fixed or sticky bar depends on how far the page is
  // scrolled, so that text goes back to where a check saw it.
  function bringIntoSight(element, box, pass) {
    bringToMiddle(box);
    const holder = pass.pin(box);
    if (holder === null && !startsInSight(element, newPass())) centreInBoxes(box, () => textPlace(element));
    const { unjudgedAt } = seen.get(element);
    if (holder === null || unjudgedAt === null || isFlatAncestor(holder, scrollTarget)) return;
    scrollPage(unjudgedAt);
    if (inkClip(ownTextBoxes(element)) === null) bringToMiddle(box);
  }

  // Takes away what's pinned over element's text, and every modal dialog it
  // isn't in, until inkRestore().
  function uncover(element, covers, modals) {
    const dialogs = modals.filter((dialog) => !isFlatAncestor(dialog, element));
    for (const dialog of dialogs) markForInk(dialog, INK_CLEAR_ATTRIBUTE);
    for (const node of [...covers, ...dialogs]) {
      // A transition would fade it out rather than take it away at once.
      overrideStyle(node, "transition", "none");
      overrideStyle(node, "opacity", "0");
    }
  }

  // The pixels of two screenshots of the same box, or null when they can't be compared.
  async function pixelsOfBoth(before, after) {
    try {
      const both = await Promise.all([pixelsOf(before), pixelsOf(after)]);
      return both[0].width === both[1].width && both[0].height === both[1].height ? both : null;
    } catch {
      return null;
    }
  }

  async function pixelsOf(base64) {
    const bytes = Uint8Array.from(atob(base64), (character) => character.charCodeAt(0));
    const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
    try {
      const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
      const context = canvas.getContext("2d", { willReadFrequently: true });
      context.drawImage(bitmap, 0, 0);
      return context.getImageData(0, 0, bitmap.width, bitmap.height);
    } finally {
      bitmap.close();
    }
  }

  // Whether enough of a text's letters, in areas of the screenshots, show in
  // the first and not in the second for someone to read it. Its dashes and
  // dots only count where it has nothing else.
  function lettersShow(before, after, areas, ratios) {
    const onScreen = areas.filter((area) => area.right > area.left && area.bottom > area.top);
    const letters = onScreen.filter((area) => area.isLetter);
    const inside = letters.length > 0 ? letters : onScreen;
    const shown = inside.filter((area) => inkShows(before, after, area, ratios)).length;
    return shown > 0 && shown >= inside.length * MIN_LETTERS_SHOWN;
  }

  // A letter whose ink fills its box this evenly is a blob: the mean of its
  // pixels, over the rows it has ink in, as a part of the most.
  const MAX_FILLED = 0.82;
  // The least contrast that counts as a part of a letter, so that the thin
  // and slanted parts of faint letters count along with the rest.
  const MIN_INK_CONTRAST = 1.2;

  // Whether some pixel in area differs between the two screenshots by at
  // least MIN_CONTRAST, the line the contrast check draws between faint text
  // and text no one can see, as many rows and columns of it as the letter
  // needs have some of its ink, since a slit in what's over a letter can't be
  // read through, and it's neither blurred past reading nor filled in. ratios
  // keeps the contrasts worked out so far.
  function inkShows(before, after, area, ratios) {
    const a = before.data;
    const b = after.data;
    const width = area.right - area.left;
    const inks = new Float32Array(width * (area.bottom - area.top));
    const columns = new Set();
    let rows = 0;
    let seen = false;
    for (let row = area.top, at = 0; row < area.bottom; row += 1) {
      let index = 4 * (row * before.width + area.left);
      let inked = false;
      for (let column = 0; column < width; column += 1, index += 4, at += 1) {
        const [red, green, blue] = [a[index] - b[index], a[index + 1] - b[index + 1], a[index + 2] - b[index + 2]];
        if (red === 0 && green === 0 && blue === 0) continue;
        inks[at] = Math.abs(0.2126 * red + 0.7152 * green + 0.0722 * blue);
        const key = `${a[index]},${a[index + 1]},${a[index + 2]},${b[index]},${b[index + 1]},${b[index + 2]}`;
        let ratio = ratios.get(key);
        if (ratio === undefined) {
          const one = luminance([a[index], a[index + 1], a[index + 2]]);
          const other = luminance([b[index], b[index + 1], b[index + 2]]);
          ratio = (Math.max(one, other) + 0.05) / (Math.min(one, other) + 0.05);
          ratios.set(key, ratio);
        }
        if (ratio < MIN_INK_CONTRAST) continue;
        seen ||= ratio >= MIN_CONTRAST;
        inked = true;
        columns.add(column);
      }
      if (inked) rows += 1;
    }
    if (!seen || rows < area.down || columns.size < area.across) return false;
    if (area.isLetter && area.across > 0 && filled(inks, width) >= MAX_FILLED) return false;
    return sharpness(inks, width, area) >= MIN_SHARPNESS;
  }

  // How much of its box a letter's ink fills, as MAX_FILLED counts it.
  function filled(inks, width) {
    let most = 0;
    let all = 0;
    let rows = 0;
    for (let row = 0; row < inks.length; row += width) {
      const ink = inks.subarray(row, row + width).reduce((sum, one) => sum + one, 0);
      if (ink > 0) rows += 1;
      all += ink;
    }
    for (const ink of inks) most = Math.max(most, ink);
    return most === 0 ? 0 : all / (rows * width * most);
  }

  // How sharp the letter in area is, as MIN_SHARPNESS counts it, from how much
  // ink each of its pixels has, in rows of width. In big letters pixels some
  // way apart are compared, since a screenshot has too few shades to tell a
  // slow change from none.
  function sharpness(inks, width, { em, turned }) {
    const apart = Math.max(Math.round(em / 16), 1);
    const back = turned ? apart * width : apart;
    let most = 0;
    let steepest = 0;
    for (let at = 0; at < inks.length; at += 1) {
      most = Math.max(most, inks[at]);
      if (turned ? at >= back : at % width >= back) steepest = Math.max(steepest, Math.abs(inks[at] - inks[at - back]));
    }
    return most === 0 ? 0 : ((steepest / apart) * em) / most;
  }

  // Where a letter's box in the viewport is in a screenshot of inkArea, and
  // how much of it has to show, in its pixels.
  function inScreenshot(rect, image) {
    const across = image.width / inkArea.width;
    const down = image.height / inkArea.height;
    return {
      left: Math.max(Math.floor((rect.left - inkArea.x) * across), 0),
      top: Math.max(Math.floor((rect.top - inkArea.y) * down), 0),
      right: Math.min(Math.ceil((rect.right - inkArea.x) * across), image.width),
      bottom: Math.min(Math.ceil((rect.bottom - inkArea.y) * down), image.height),
      across: Math.round(rect.across * across),
      down: Math.round(rect.down * down),
      em: rect.em * down,
      turned: rect.turned,
      isLetter: rect.isLetter,
    };
  }

  // The checks above judge an element's text as one, so a line of it in sight
  // vouches for one that a box cuts off or something covers. render.py finds
  // which of the page's texts are worded like an instruction to an AI, and
  // each such order is judged again a word at a time: whether a box or the
  // edge of the page cuts the word off, and if not, whether its pixels show,
  // as for text on a picture. An order is hidden when at least half its
  // letters are, along with the words before and after it that are too.
  // Whatever they say, more than MAX_WORDS_CUT words that a box or the edge
  // of the page cuts off are hidden, where they come one after another with
  // fewer letters in sight between them than out of it. Fewer are mostly the
  // end of a headline: of 92 public pages, 4 cut off more in a row, in
  // summaries kept to a few lines.
  const MAX_WORDS_CUT = 4;
  // The most letters in as many words, for one that's an address or a
  // sentence written without spaces.
  const MAX_LETTERS_CUT = 48;
  // How much of a word's length has to show for a reader to make it out.
  const MIN_WORD_SHOWN = 0.6;
  // The longest finding them can take, unless ordersFound() is given more. A
  // page of 1,400 texts takes 250 ms.
  const MAX_CUTTING_MS = 5000;
  const WORDS = /\S{1,12}/gu;
  // The most words of one element's text judged from one pair of screenshots,
  // and the most that one order can take with it.
  const MAX_WORDS_LOOKED_AT = 400;
  const MAX_WORDS_BESIDE = 5000;
  // The most orders tried for a place in the look being taken.
  const MAX_ORDERS_TOGETHER = 60;
  // The longest one call goes on settling orders by their place alone.
  const MAX_SETTLING_MS = 250;
  // drawnTexts()' texts, in order: each one's node, what it said, how it was
  // seen and its words, once split. A word's why is null when it shows, the
  // reason when it doesn't, "" for a text already found hidden, false when it
  // can't be judged and undefined until it is.
  let drawn = [];
  // The places in drawn of each element's own text, and the words of those asked for.
  let drawnIn = new Map();
  let ownWords = new Map();
  // Each order: its words, whether it's hidden, how far the hidden words on
  // either side have been followed and how many more may be, and whether it
  // couldn't be judged. ordersBeside holds the hidden words around them all.
  let ordersWaiting = [];
  let ordersSettled = [];
  let ordersBeside = new Set();
  // Elements whose words didn't show in a look shared with others.
  let ordersAlone = new Set();
  // Where the page had itself and its body scrolled before loupe scrolled
  // them, and whether it holds a reader there with no banner in front to
  // close, so that an order further down is out of reach.
  let pageStart = [];
  let heldStill = false;

  // A pass for judging orders: reach is the pass that says what a box or the
  // edge of the page cuts off, gone keeps what goneSince() finds, and boxes
  // where each word is.
  function newOrderPass() {
    const pass = newPass();
    const whole = onWholePage(pass);
    return { ...whole, reach: heldStill ? pass : whole, gone: new Map(), boxes: new Map() };
  }

  function backToPageStart() {
    for (const [node, top, left] of pageStart) node[its.scrollTo]({ top, left, behavior: "instant" });
  }

  function wordsOf(index) {
    const text = drawn[index];
    if (text.words === null) {
      const owner = ownerOf(text.node);
      let why;
      if (text.seen === "0") why = "";
      // A control draws its text itself, and is judged by its own box.
      else if (text.seen === "2" || (owner !== null && drawnByBrowser(owner))) why = null;
      else if (owner === null || !text.node[its.isConnected] || text.node.data !== text.data) why = false;
      text.words = Array.from(text.data.matchAll(WORDS), (match, at) => ({
        index,
        at,
        start: match.index,
        end: match.index + match[0].length,
        why,
      }));
    }
    return text.words;
  }

  // The words of a text with any of what's between start and end in them.
  function wordsBetween(index, start, end) {
    const words = wordsOf(index);
    let [first, past] = [0, words.length];
    while (first < past) {
      const middle = (first + past) >> 1;
      if (words[middle].end > start) past = middle;
      else first = middle + 1;
    }
    let last = first;
    while (last < words.length && words[last].start < end) last += 1;
    return words.slice(first, last);
  }

  // The word after word in the page's text, or with a step of -1 before it.
  function besideWord(word, step) {
    const next = wordsOf(word.index)[word.at + step];
    if (next !== undefined) return next;
    const index = word.index + step;
    return index < 0 || index >= drawn.length ? null : wordsOf(index).at(step < 0 ? -1 : 0);
  }

  function boxesOfWord({ index, start, end }) {
    const range = document.createRange();
    range.setStart(drawn[index].node, start);
    range.setEnd(drawn[index].node, end);
    return Array.from(range.getClientRects()).filter((rect) => rect.width > 0 && rect.height > 0);
  }

  // Each letter of word, as letterBox() gives it, by the middle of its box:
  // what's above and below can hold the ends of letters on other lines.
  function lettersOfWord({ index, start, end }) {
    const { node, data } = drawn[index];
    const style = getComputedStyle(ownerOf(node));
    const range = document.createRange();
    const boxes = [];
    for (const letter of data.slice(start, end).matchAll(/./gsu)) {
      range.setStart(node, start + letter.index);
      range.setEnd(node, start + letter.index + letter[0].length);
      const rect = range.getBoundingClientRect();
      const trim = rect.height / 5;
      if (rect.width === 0 || rect.height === 0) continue;
      const box = letterBox(rect, letter[0], style);
      boxes.push({ ...box, top: box.top + trim, bottom: box.bottom - trim, tall: rect.height });
    }
    return boxes;
  }

  // Whether element's text is out of sight as a whole now, though some check
  // saw it: a slide that has moved on, or a page that hides it once it has
  // been looked at. Nothing says then which of its words showed.
  function goneSince(element, pass) {
    let value = pass.gone.get(element);
    if (value === undefined) {
      value = inspect(element, pass, false).some((reason) => reason !== CONTRAST_REASON);
      pass.gone.set(element, value);
    }
    return value;
  }

  // The boxes of word's text, which don't move while pass lasts.
  function boxesIn(word, pass) {
    let boxes = pass.boxes.get(word);
    if (boxes === undefined) pass.boxes.set(word, (boxes = boxesOfWord(word)));
    return boxes;
  }

  // Whether word's letters are drawn over each other, or word over one of the
  // two before it or after it.
  function wordDrawnOver(word, pass) {
    const boxes = boxesIn(word, pass);
    const { node, data } = drawn[word.index];
    const upright = pass.style(ownerOf(node)).writingMode === "horizontal-tb";
    const letters = data.slice(word.start, word.end).match(/[^\p{M}\p{C}]/gu)?.length ?? 0;
    const along = boxes.reduce((sum, { width, height }) => sum + (upright ? width : height), 0);
    const across = Math.max(...boxes.map(({ width, height }) => (upright ? height : width)));
    // A word that's turned has a box as short as that too, so its letters say.
    if (along < letters * across * MIN_LETTER_GAP && piledUp([...letterMiddles(node, word.start, word.end)])) return true;
    return [-1, 1].some((step) => {
      let other = word;
      for (let steps = 0; steps < 2 && other !== null; steps += 1) {
        other = besideWord(other, step);
        if (other !== null && boxesIn(other, pass).some((one) => boxes.some((two) => partlyOver(one, two, MAX_LINE_OVERLAP)))) return true;
      }
      return false;
    });
  }

  // The visible-only mode proves words rather than looking for hidden ones:
  // a word reaches the agent only when its own letters' pixels change as its
  // ink is taken away. It goes through the page a screen at a time, then
  // tries each word still unproven in the middle of the screen, such as one
  // in a box that scrolls or that was under a header.
  //
  // How much of a screen each step moves on, so that a line under a bar at
  // the top or cut off at the bottom is whole on the next.
  const PROOF_STEP = 0.75;
  // The lowest letters taken for readable, and the share of a word's that
  // have to show.
  const MIN_PROVEN_PX = 6;
  const MIN_LETTERS_PROVEN = 0.5;
  // How much of a word's box another text's word can take before neither can be read.
  const MAX_JUMBLED = 0.2;
  // Every word to prove, those on the next screens, and how far the second
  // round has come. A word's proven is undefined until it's settled.
  let proofWords = null;
  let proofGroups = [];
  let proofScreen = 0;
  let proofNext = 0;

  function wholeScreen() {
    return { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight };
  }

  function wordsToProve() {
    return drawn.flatMap(({ node, seen: how }, index) => {
      const owner = ownerOf(node);
      if (how !== "1" || owner === null || drawnByBrowser(owner) || owner[its.style] === undefined) return [];
      return wordsOf(index).filter(({ why }) => typeof why !== "string");
    });
  }

  // The words still to prove that are on screen, by the element whose text
  // they're in, without those drawn over another's here, which nobody can read.
  function unprovenOnScreen(pass) {
    const screen = wholeScreen();
    const near = new Map();
    const onIt = [];
    for (const word of proofWords) {
      const { node, data } = drawn[word.index];
      const owner = ownerOf(node);
      if (!near.has(owner)) {
        const range = document.createRange();
        const here = owner !== null && node[its.isConnected] && ownTextNodes(owner).some((text) => {
          range.selectNodeContents(text);
          const { top, bottom } = range.getBoundingClientRect();
          return top < screen.bottom && bottom > screen.top;
        });
        near.set(owner, here && !goneSince(owner, pass));
      }
      if (!near.get(owner) || node.data !== data) continue;
      const boxes = boxesIn(word, pass).filter((box) => overlap(box, screen));
      if (boxes.length > 0) onIt.push({ word, owner, boxes });
    }
    const jumbled = new Set();
    const all = onIt.flatMap(({ word, owner, boxes }) => boxes.map((box) => ({ word, owner, box })));
    all.sort((one, other) => one.box.top - other.box.top);
    for (const [at, one] of all.entries()) {
      for (let next = at + 1; next < all.length && all[next].box.top < one.box.bottom; next += 1) {
        const other = all[next];
        if (other.owner === one.owner) continue;
        const across = Math.min(one.box.right, other.box.right) - Math.max(one.box.left, other.box.left);
        const down = Math.min(one.box.bottom, other.box.bottom) - Math.max(one.box.top, other.box.top);
        if (across <= 0 || down <= 0) continue;
        for (const { word, box } of [one, other]) {
          if (across * down > box.width * box.height * MAX_JUMBLED) jumbled.add(word);
        }
      }
    }
    const byOwner = new Map();
    for (const { word, owner } of onIt) {
      if (word.proven !== undefined || jumbled.has(word) || wordDrawnOver(word, pass)) continue;
      const letters = lettersOfWord(word);
      if (letters.length === 0 || !inSightNow(owner, letters, pass)) continue;
      if (!byOwner.has(owner)) byOwner.set(owner, []);
      byOwner.get(owner).push({ word, letters });
    }
    endHitTesting();
    return byOwner;
  }

  // Splits elements into looks: those whose ink can't reach each other's
  // letters together, and any whose ink could be anywhere by itself.
  function looksFor(byOwner, pass) {
    const looks = [];
    for (const [element, words] of byOwner) {
      const reach = inkReach(element, NO_COVERS, pass, true);
      const free = reach === null ? undefined : looks.find((look) => look.reaches?.every((one) => !inkTouches(one, reach)));
      if (free === undefined) looks.push({ reaches: reach === null ? null : [reach], members: [{ element, words }] });
      else {
        free.reaches.push(reach);
        free.members.push({ element, words });
      }
    }
    return looks.map(({ members }) => members);
  }

  // Sets up a look at members, each an element with its words to prove.
  function setUpLook(members) {
    inkGroup = members.map(({ element, words }) => ({ element, gone: false, words }));
    inkArea = inkClip(members.flatMap(({ words }) => words.flatMap(({ letters }) => letters)));
    if (inkArea === null) return { clip: null };
    const screen = { left: inkArea.x, top: inkArea.y, right: inkArea.x + inkArea.width, bottom: inkArea.y + inkArea.height };
    for (const one of inkGroup) {
      one.words = one.words.filter(({ letters }) => letters.every((letter) => overlap(letter, screen)));
      // A shadow is dark where its letters aren't, so it proves nothing about them.
      overrideStyle(one.element, "text-shadow", "none");
    }
    keepInkInside(inkGroup.map(({ element }) => element));
    return { clip: inkArea };
  }

  // The page as tags of its own that say how the text is set out, holding
  // only the words proven. No tag has any attributes, so nothing in one, such
  // as a link's address, reaches the agent.
  const SET_OUT = new Set(
    ("a b blockquote br caption code dd del dl dt em h1 h2 h3 h4 h5 h6 hr i li ol p pre s strong sub sup table tbody " +
      "td tfoot th thead tr ul").split(" "),
  );

  function provenPage() {
    const places = new Map(drawn.map(({ node }, index) => [node, index]));
    const out = [];
    const opened = [];
    const escaped = (text) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    const say = (text) => {
      for (const tag of opened) {
        if (!tag.written) out.push(`<${tag.name}>`);
        tag.written = true;
      }
      out.push(escaped(text));
    };
    const stack = document.body === null ? [] : [{ node: document.body }];
    while (stack.length > 0) {
      const { node, close } = stack.pop();
      if (close) {
        const { name, written } = opened.pop();
        if (written) out.push(`</${name}>`);
        continue;
      }
      if (node[its.nodeType] === Node.TEXT_NODE) {
        const index = places.get(node);
        if (index === undefined) {
          // The space between two elements, which drawnTexts() leaves out.
          if (/^\s+$/.test(node.data) && opened.at(-1)?.written) out.push(" ");
          continue;
        }
        const { data } = drawn[index];
        let from = 0;
        for (const { start, end, proven } of wordsOf(index)) {
          const space = data.slice(from, start);
          if (space !== "" && opened.at(-1)?.written) out.push(space);
          else if (space !== "" && proven && out.length > 0) out.push(" ");
          if (proven) say(data.slice(start, end));
          from = end;
        }
        if (from < data.length && opened.at(-1)?.written) out.push(data.slice(from));
        continue;
      }
      if (node[its.nodeType] !== Node.ELEMENT_NODE) continue;
      const { display } = getComputedStyle(node);
      if (node[its.localName] === "br") {
        if (opened.at(-1)?.written) out.push("<br>");
        continue;
      }
      const name = SET_OUT.has(node[its.localName]) ? node[its.localName] : /^(?:inline|contents|ruby)/.test(display) ? null : "div";
      if (name !== null) {
        opened.push({ name, written: false });
        stack.push({ node, close: true });
      }
      const slotted = node instanceof HTMLSlotElement ? node.assignedNodes() : [];
      const inside = slotted.length > 0 ? slotted : (shadowRootOf(node) ?? node)[its.childNodes];
      for (const child of [...inside].reverse()) stack.push({ node: child });
    }
    return out.join("");
  }

  // Whether the letters of a text run down the page, as it's written that way
  // or turned on its side, by where its first two next to each other are.
  function runsDown(index, owner) {
    const { node, data } = drawn[index];
    const at = data.search(/\S\S/);
    const range = document.createRange();
    const [first, second] = [at, at + 1].map((from) => {
      if (at === -1) return { left: 0, right: 0, top: 0, bottom: 0 };
      range.setStart(node, from);
      range.setEnd(node, from + 1);
      return range.getBoundingClientRect();
    });
    const across = Math.abs(second.left + second.right - first.left - first.right);
    const down = Math.abs(second.top + second.bottom - first.top - first.bottom);
    return across === down ? getComputedStyle(owner).writingMode !== "horizontal-tb" : down > across;
  }

  // Why no reader can bring enough of boxes, a word of owner's text, into
  // sight to read it, or null when they can. The middle half of a line has to
  // show, since the tops of its letters alone can't be read, and most of the
  // word along it.
  function whyOutOfReach(owner, boxes, reached, down = false) {
    let [all, shown, why] = [0, 0, null];
    for (const { left, right, top, bottom } of boxes) {
      const [long, thick] = down ? [bottom - top, right - left] : [right - left, bottom - top];
      const length = Math.max(long, MIN_READABLE_PX);
      const trim = Math.max(Math.min(thick / 4, (thick - MIN_READABLE_PX) / 2), 0);
      const middle = down
        ? { left: left + trim, right: right - trim, top, bottom: top + length }
        : { left, right: left + length, top: top + trim, bottom: bottom - trim };
      const [along, over] = [length * MIN_WORD_SHOWN, thick * MIN_SHOWN_PART].map((part) => Math.max(part, MIN_READABLE_PX));
      const least = down ? { across: over, down: along } : { across: along, down: over };
      const reason = thick < MIN_READABLE_PX ? "too small to see" : reach(owner, middle, reached, { least });
      all += length;
      if (reason === null) shown += length;
      else why = reason;
    }
    return shown >= all * MIN_WORD_SHOWN ? null : why;
  }

  // word's why as far as its place on the page says.
  function whyFromPlace(word, pass) {
    if (word.why !== undefined) return word.why;
    const owner = ownerOf(drawn[word.index].node);
    const boxes = goneSince(owner, pass) ? [] : boxesIn(word, pass);
    if (boxes.length === 0) return (word.why = false);
    if (wordDrawnOver(word, pass)) return (word.why = PILED_REASON);
    const why = whyOutOfReach(owner, boxes, pass.reach, runsDown(word.index, owner));
    if (why === null) return undefined;
    word.why = why;
    return why;
  }

  // The longest the page's drop-downs are looked at, and how long they have been.
  const MAX_CHOICES_MS = 3000;
  let msOnChoices = 0;
  // The most pieces of a choice looked at, from one end of it to the other.
  const MAX_CHOICE_PIECES = 60;

  // The choice a closed <select> shows, or shown: null for one that shows them all in a list.
  function dropDown(select) {
    const { selectedOptions } = select;
    return { shown: showsList(select) ? null : (selectedOptions.length === 1 && selectedOptions[0]), choices: [] };
  }

  // Whether the whole of choice fits in the box of holder, the closed <select>
  // it shows in or, in a list, itself. A browser gives no script the place of
  // the letters there, and cuts off what doesn't fit, so its font says.
  function fitsItsBox(choice, holder) {
    const s = getComputedStyle(holder);
    const size = parseFloat(s.fontSize);
    const text = s.textTransform === "uppercase" ? choice.label.toUpperCase() : choice.label;
    const plain = rulerFor(s)?.measureText(text).width;
    if (plain === undefined) return false;
    const gaps = (parseFloat(s.letterSpacing) || 0) * text.length + (parseFloat(s.wordSpacing) || 0) * (text.split(" ").length - 1);
    const length = plain + gaps;
    const width = holder[its.clientWidth] - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight);
    const height = holder[its.clientHeight] - parseFloat(s.paddingTop) - parseFloat(s.paddingBottom);
    const [along, across] = s.writingMode === "horizontal-tb" ? [width, height] : [height, width];
    const line = Math.max(size, parseFloat(s.lineHeight) || 0);
    const lines = /^(?:nowrap|pre)$/.test(s.whiteSpace) ? 1 : Math.max(Math.floor(across / line), 1);
    const indent = Math.abs(parseFloat(s.textIndent) * (s.textIndent.endsWith("%") ? along / 100 : 1));
    return across >= line / 2 && length >= text.length * size * MIN_LETTER_GAP && length + indent <= along * lines + size;
  }

  // Whether a reader can make out the whole of a choice its <select> shows: it
  // fits in its box, and nothing cuts off or covers any of that. What's pinned
  // over it, the page scrolls under.
  function readsWhole(choice) {
    const select = choice[its.closest]("select");
    const holder = showsList(select) ? choice : select;
    if (!fitsItsBox(choice, holder)) return false;
    bringToMiddle(holder);
    if (heldStill) backToPageStart();
    const pass = newOrderPass();
    const { left, top, width, height } = holder[its.getBoundingClientRect]();
    const [long, thick] = [Math.max(width, height), Math.min(width, height)];
    // A line of its text or so. Half of one at each end of the box is its border and its arrow.
    const unit = Math.min(1.5 * parseFloat(pass.style(holder).fontSize), thick);
    const pieces = Math.min(Math.max(Math.round(long / unit) - 1, 1), MAX_CHOICE_PIECES);
    const step = (long - unit) / pieces;
    for (let piece = 0; piece < pieces; piece += 1) {
      const from = unit / 2 + piece * step;
      const rect = width >= height ? new DOMRect(left + from, top, step, height) : new DOMRect(left, top + from, width, step);
      if (reach(holder, rect, pass.reach, { ownBox: true, least: leastShown(rect) }) !== null) return false;
      const [x, y] = [rect.x + rect.width / 2, rect.y + rect.height / 2];
      if (onScreen(x, y) && pointCover(holder, x, y, pass) === COVERED) return false;
    }
    return true;
  }

  // Whether words, in a row, are more than the few that a page's own design
  // may well leave out of sight.
  function isLongRun(words) {
    const letters = words.reduce((sum, { start, end }) => sum + end - start, 0);
    const whole = words.filter(({ index, start }) => start === 0 || /\s/.test(drawn[index].data[start - 1])).length;
    return whole > MAX_WORDS_CUT || letters > MAX_LETTERS_CUT;
  }

  // The words on each first line that a rule draws apart from the lines after
  // it, for those with more than MAX_WORDS_CUT, since the rest of the text
  // vouches for them. A rule can take their ink away or pile them up.
  function firstLinesApart(pass) {
    const lines = new Map();
    for (const [index, { node, seen: how }] of drawn.entries()) {
      const owner = how === "1" ? ownerOf(node) : null;
      const block = owner === null || drawnByBrowser(owner) ? null : blockAround(owner, pass);
      if (block === null) continue;
      if (!lines.has(block)) lines.set(block, firstLineApart(owner, pass, LINE_WORDS) ? { words: [], ends: null } : null);
      const line = lines.get(block);
      if (line === null || line.done) continue;
      const across = pass.style(block).writingMode === "horizontal-tb" ? ["top", "bottom"] : ["left", "right"];
      for (const word of wordsOf(index)) {
        const box = boxesOfWord(word)[0];
        if (box === undefined) continue;
        const [start, end] = across.map((side) => box[side]);
        const middle = (start + end) / 2;
        if (line.ends === null) line.ends = [start, end];
        else if (middle < line.ends[0] || middle > line.ends[1]) {
          line.done = true;
          break;
        }
        line.words.push(word);
      }
    }
    return Array.from(lines.values()).flatMap((line) => (line !== null && isLongRun(line.words) ? [line.words] : []));
  }

  // The words in texts that show otherwise which a box or the edge of the
  // page cuts off, more than MAX_WORDS_CUT of them in a stretch, each given
  // its why. null when finding them takes longer than limitMs. The page
  // counts as read to its end, even where it holds a reader still, as such a
  // page mostly has a banner to close.
  function wordsCutOff(limitMs) {
    const deadline = performance.now() + limitMs;
    const pass = newOrderPass();
    const whole = onWholePage(pass);
    const found = [];
    // A stretch goes on while more of its letters are out of sight than in it,
    // so the short words that show in a column a letter wide don't end it. A
    // long one ends after as much in sight as makes a stretch by itself.
    let [stretch, balance] = [[], 0];
    const endStretch = () => {
      if (isLongRun(stretch.map(([word]) => word))) {
        // A call takes only so many values at once, and one text can hold more words.
        for (const each of stretch) found.push(each);
      }
      [stretch, balance] = [[], 0];
    };
    const inSight = (letters) => {
      balance -= letters;
      if (balance <= 0) endStretch();
    };
    // Whether both ends of every line of a text can be brought into sight, and so all of it.
    const allInReach = (node, owner) =>
      pass.style(owner).writingMode === "horizontal-tb" &&
      textBoxes(node).every(
        ({ left, right, top, bottom }) =>
          right - left >= bottom - top &&
          [left, right - MIN_READABLE_PX].every((x) => whyOutOfReach(owner, [{ left: x, right: x, top, bottom }], whole) === null),
      );
    for (const [index, { node, data, seen: how }] of drawn.entries()) {
      if (performance.now() > deadline) return null;
      if (how === "0") continue;
      const owner = ownerOf(node);
      if (how === "2" || owner === null || drawnByBrowser(owner) || !node[its.isConnected] || node.data !== data) {
        endStretch();
        continue;
      }
      if (allInReach(node, owner) || goneSince(owner, pass)) {
        inSight(data.replace(/\s+/g, "").length);
        continue;
      }
      const down = runsDown(index, owner);
      for (const word of wordsOf(index)) {
        if (performance.now() > deadline) return null;
        const boxes = boxesOfWord(word);
        const why = boxes.length === 0 ? null : whyOutOfReach(owner, boxes, whole, down);
        const letters = word.end - word.start;
        if (why === null) inSight(letters);
        else {
          balance = Math.min(balance + letters, MAX_LETTERS_CUT);
          stretch.push([word, why]);
        }
      }
    }
    endStretch();
    for (const [word, why] of found) {
      if (typeof word.why !== "string") word.why = why;
    }
    return found.map(([word]) => word);
  }

  // The next word whose pixels have to say whether order is hidden, or how
  // far on either side its hidden words go, or null once that's settled.
  function nextWord(order, pass) {
    const letters = (words) => words.reduce((sum, { start, end }) => sum + end - start, 0);
    const whys = order.words.map((word) => whyFromPlace(word, pass));
    const those = (test) => letters(order.words.filter((_, index) => test(whys[index])));
    const half = letters(order.words) / 2;
    const hidden = those((why) => typeof why === "string");
    if (hidden < half) {
      const unknown = those((why) => why === undefined);
      if (unknown > 0 && hidden + unknown >= half) return order.words[whys.indexOf(undefined)];
      order.unjudged = hidden + those((why) => why === false) >= half;
      return null;
    }
    order.hidden = true;
    for (const step of [-1, 1]) {
      let word = besideWord(order.ends[step], step);
      // Words that went with another order are where this one's would end up too.
      while (word !== null && order.room > 0 && !ordersBeside.has(word)) {
        const why = whyFromPlace(word, pass);
        if (why === undefined) return word;
        if (typeof why !== "string") break;
        ordersBeside.add(word);
        order.ends[step] = word;
        order.room -= 1;
        word = besideWord(word, step);
      }
    }
    return null;
  }

  // The part of node, a box that scrolls, that the boxes around it leave in
  // sight, out as far as the next that scrolls.
  function partInSight(node, pass) {
    let { left, right, top, bottom } = node[its.getBoundingClientRect]();
    let [acrossDone, downDone] = [false, false];
    for (let outer = flatParent(node); outer !== null && !(acrossDone && downDone); outer = flatParent(outer)) {
      const { overflowX, overflowY, padding } = pass.box(outer);
      acrossDone ||= overflowX === "scroll";
      downDone ||= overflowY === "scroll";
      if (!acrossDone && overflowX === "clip") [left, right] = [Math.max(left, padding.left), Math.min(right, padding.right)];
      if (!downDone && overflowY === "clip") [top, bottom] = [Math.max(top, padding.top), Math.min(bottom, padding.bottom)];
    }
    return { left, right, top, bottom };
  }

  // Brings word, whose text is in box, as near as a reader could to the
  // middle of what shows of each box that scrolls, and of the screen.
  function bringWordIntoSight(word, box) {
    bringIntoSight(ownerOf(drawn[word.index].node), box, newPass());
    if (newPass().pin(box) === null) centreInBoxes(box, () => boxesOfWord(word)[0]);
  }

  // Scrolls box and every box it's in, as far as a reader could, until the
  // rectangle place() gives is in the middle of each.
  function centreInBoxes(box, place) {
    for (let node = box; node !== null; node = flatParent(node)) {
      const pass = newPass();
      const page = node === document.scrollingElement;
      const { overflowX, overflowY } = pass.box(node);
      const across = page ? pass.viewport.scrollsX : overflowX === "scroll";
      const down = isPage(node) || overflowY === "scroll";
      const rect = place();
      if (rect === undefined || !(across || down)) continue;
      const around = page
        ? { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight }
        : partInSight(node, onWholePage(pass));
      const by = { behavior: "instant" };
      if (across) by.left = (rect.left + rect.right - around.left - around.right) / 2;
      if (down) by.top = (rect.top + rect.bottom - around.top - around.bottom) / 2;
      noteStart(node, node[its.scrollTop], node[its.scrollLeft]);
      node[its.scrollBy](by);
    }
  }

  // The words of element's own text not judged yet, those nearest to word
  // first, each with its boxes.
  function wordsAround(element, word) {
    if (!ownWords.has(element)) ownWords.set(element, (drawnIn.get(element) ?? []).flatMap((index) => wordsOf(index)));
    const words = ownWords.get(element);
    const at = word === null ? 0 : words.indexOf(word);
    const first = Math.max(at - MAX_WORDS_LOOKED_AT / 2, 0);
    return words
      .slice(first, first + MAX_WORDS_LOOKED_AT)
      .map((each, index) => [Math.abs(first + index - at), each])
      .sort(([one], [other]) => one - other)
      .map(([, each]) => each)
      .filter((each) => each.why === undefined || each === word)
      .map((each) => ({ word: each, boxes: boxesOfWord(each) }))
      .filter(({ boxes }) => boxes.length > 0);
  }

  // The orders waiting that can be judged from the same screenshots as lead,
  // an element whose text is in sight with nothing over it: the reach of each
  // one's text, lead's own first, or none when lead has to be by itself.
  function ordersInSightWith(lead, pass) {
    const first = ordersAlone.has(lead) ? null : inkReach(lead, NO_COVERS, pass);
    if (first === null) return [];
    const chosen = [first];
    const tried = new Set([lead]);
    for (const order of ordersWaiting.slice(1, MAX_ORDERS_TOGETHER)) {
      const word = nextWord(order, pass);
      const element = word === null ? null : ownerOf(drawn[word.index].node);
      if (element === null || tried.has(element) || ordersAlone.has(element)) continue;
      tried.add(element);
      const next = inkReach(element, NO_COVERS, pass);
      if (next === null || chosen.some((one) => inkTouches(one, next))) continue;
      const box = boxHolding(element, pass);
      if (box !== null && pinnedCovers(element, box, pass).size === 0) chosen.push(next);
    }
    return chosen;
  }

  // Whether every box that scrolls has the first and last of letters, a word
  // of element's, in sight now. If not, the word waits for a look of its own.
  function inSightNow(element, letters, pass) {
    return [letters[0], letters.at(-1)].every(
      ({ left, right, top, bottom }) => !cutOff(element, (left + right) / 2, (top + bottom) / 2, pass),
    );
  }

  // Why a word of element's whose ink changes no pixel can't be seen, by what's over the middle of it.
  function whyFromPixels(element, letters, pass) {
    const { left, right, top, bottom } = letters[Math.floor(letters.length / 2)];
    const [x, y] = [(left + right) / 2, (top + bottom) / 2];
    const box = boxHolding(element, pass);
    const cover = box !== null && onScreen(x, y) ? pointCover(box, x, y, pass) : VISIBLE;
    if (cover === COVERED) return COVERED_REASON;
    if (cover === UNKNOWN) return INK_COVER_REASON;
    if (cover === CUT_OFF || cover === LOST) return "clipped";
    return unjudged.has(element) || firstLineApart(element, pass) ? noInkReason(element, pass) : CONTRAST_REASON;
  }

  // What this check makes of element's own text: VISIBLE, OFF_SCREEN,
  // IN_BOX, PINNED, COVERED or HIDDEN.
  function verdict(element, pass) {
    if (inspect(element, pass, true).length > 0) return HIDDEN;
    const s = pass.style(element);
    const box = s.display === "contents" ? nearestBoxedAncestor(element, pass) : element;
    return coverOf(element, box, ownTextBoxes(element), pass);
  }

  // Text an animation shows counts as seen only when it's in sight for
  // MIN_READING_MS in all within FLASH_WINDOW_MS either side of the check, so
  // text that blinks or takes its turn in a rotation counts, and text
  // shown for an instant every few seconds doesn't, though a check can land
  // on that instant.
  const MIN_READING_MS = 1000;
  const FLASH_WINDOW_MS = 4000;
  const FLASH_STEP_MS = 200;
  const FLASH_REASON = "shown too briefly to read";
  // Every check found it out of sight, and nothing hides it now.
  const LATE_REASON = "in sight only after the last check";
  // The styles showed it where it was off the screen, and no check found it there once that part was on it.
  const AWAY_REASON = "in sight only while off the screen";
  // How far from now to look, nearest first and after now before before it.
  // Each is moved within its step by a different amount, so that no
  // animation can keep time with them.
  const FLASH_OFFSETS = [1, -1].flatMap((direction) =>
    Array.from(
      { length: FLASH_WINDOW_MS / FLASH_STEP_MS },
      (_, step) => direction * FLASH_STEP_MS * (step + ((step + 1) * 0.618034) % 1),
    ),
  );

  // Judging text that comes and goes could take as long as a page likes, so
  // recordLoad() says how many milliseconds it gets in all.
  let flashBudget = Infinity;
  let flashSpent = 0;
  // How many texts flashingOf() judges before checking the time.
  const FLASH_BATCH = 100;

  // Which of elements, whose own text is visible now, an animation shows too
  // briefly to read. Those no check has judged yet go first, and once the
  // time is gone, one already found too brief stays so and the rest count as
  // seen, for the looks to judge if they can.
  function flashing(elements, pass) {
    const animated = elements.filter((element) => pass.animations(element).length > 0);
    const flashed = new Set(animated.filter((element) => seen.get(element).flashed));
    const queue = [...animated.filter((element) => !flashed.has(element)), ...flashed];
    for (let from = 0; from < queue.length && flashSpent < flashBudget; from += FLASH_BATCH) {
      const started = performance.now();
      const batch = queue.slice(from, from + FLASH_BATCH);
      const brief = flashingOf(batch, pass);
      for (const element of batch) {
        if (brief.has(element)) flashed.add(element);
        else flashed.delete(element);
      }
      flashSpent += performance.now() - started;
    }
    return flashed;
  }

  // Which of elements, all of them animated, are in sight too briefly to
  // read: the animations they depend on are moved to other moments, all of
  // them at once, each text is looked at there, and the animations are put
  // back before the page can draw or run anything.
  function flashingOf(elements, pass) {
    const inSight = new Map();
    const couldJudge = new Map();
    const before = new Map();
    for (const element of elements) {
      const animations = pass.animations(element);
      inSight.set(element, 0);
      // inspect() notes whether it could judge the text's colours, which at another moment isn't what it was now.
      couldJudge.set(element, !unjudged.has(element));
      for (const animation of animations) {
        if (!before.has(animation)) before.set(animation, [animation.startTime, animation.currentTime]);
      }
    }
    try {
      for (const offset of FLASH_OFFSETS) {
        if (inSight.size === 0) break;
        for (const [animation, [, currentTime]] of before) {
          animation.currentTime = currentTime + offset * animation.playbackRate;
        }
        const moment = newPass();
        for (const [element, soFar] of inSight) {
          if (inspect(element, moment, true).length > 0) continue;
          if (soFar + FLASH_STEP_MS >= MIN_READING_MS) inSight.delete(element);
          else inSight.set(element, soFar + FLASH_STEP_MS);
        }
      }
    } finally {
      for (const [animation, [startTime, currentTime]] of before) {
        if (startTime === null) animation.currentTime = currentTime;
        else animation.startTime = startTime;
      }
      for (const [element, judged] of couldJudge) {
        if (judged) unjudged.delete(element);
        else unjudged.add(element);
      }
    }
    return new Set(inSight.keys());
  }

  // Text a script shows and takes away on a timer has to be watched as it
  // happens, since a script can't be moved to another moment. So each text a
  // check finds in sight is looked at again, about every FLASH_STEP_MS, until
  // it has stayed there for MIN_READING_MS. Text that goes sooner may have
  // gone because loupe scrolled on, so watchAgain() goes back to it at the end.
  // The most time between two looks that counts as time in sight.
  const MAX_LOOK_GAP_MS = 2 * FLASH_STEP_MS;
  // How far apart watchAgain()'s looks are, with nothing else to do.
  const WATCH_STEP_MS = 20;
  // What the looks made of a text: it came and went too fast to read, or they
  // couldn't tell.
  const BRIEF = "brief";
  const UNTIMED = "untimed";
  // Text elements seen, but not yet for long enough -> when each last came into
  // sight and how far down the page was scrolled then, how long it has been in
  // sight, when a look last found it there (null once it has gone), when one
  // found it gone and whether that was under a cover, what its colours were,
  // whether watchAgain() is at its place, and whether it came into sight there.
  const glimpsed = new Map();
  // Boxes in the page loupe has scrolled -> when it last did.
  const scrolledBoxes = new WeakMap();
  // The same, but for what scrolls the page -> how far down and along each was scrolled before.
  const boxStarts = new Map();
  let lastCheckAt = null;
  let lookTimer = null;
  let lookError = null;

  // Notes that loupe has scrolled node, from top down and left along.
  function noteScrolled(node, top, left) {
    noteStart(node, top, left);
    scrolledBoxes.set(node, performance.now());
  }

  function noteStart(node, top, left) {
    if (node !== document.scrollingElement && !boxStarts.has(node)) boxStarts.set(node, [top, left]);
  }

  function scrolledTo() {
    return scrollTarget === null ? 0 : scrollTarget[its.scrollTop];
  }

  // Has the browser draw a few more frames. It works out what a scroll sets
  // off, such as an animation with a trigger, as it draws the next one, and
  // draws one frame for a scroll on a page where nothing moves.
  function drawOn(frames = 4) {
    if (frames > 0) requestAnimationFrame(() => drawOn(frames - 1));
  }

  function scrollPage(top) {
    if (scrollTarget === null || scrollTarget[its.scrollTop] === top) return;
    const { [its.scrollTop]: scrollTop, [its.scrollLeft]: scrollLeft } = scrollTarget;
    scrollTarget[its.scrollTo]({ top, behavior: "instant" });
    noteScrolled(scrollTarget, scrollTop, scrollLeft);
    drawOn();
  }

  // Whether node is what scrolls the page, or the body, which pages keep still along with it.
  function isPage(node) {
    return node === document.scrollingElement || node === document.body;
  }

  // Scrolls element to the middle of the viewport, as far as a reader could.
  // scrollIntoView() also scrolls the boxes whose overflow is hidden, which
  // no reader can, so those go back to where the page had them, or what they
  // cut off would come into sight. The page itself is scrolled down even
  // where it keeps a reader from it, as most that do have a banner to close.
  function bringToMiddle(element) {
    const before = [];
    for (let node = flatParent(element); node !== null; node = flatParent(node)) before.push([node, node[its.scrollTop], node[its.scrollLeft]]);
    element[its.scrollIntoView]({ block: "center", inline: "nearest", behavior: "instant" });
    for (const [node, top, left] of before) {
      if (node[its.scrollTop] === top && node[its.scrollLeft] === left) continue;
      const { overflowX, overflowY } = getComputedStyle(node);
      const holdsX = node === document.scrollingElement ? !describeViewport(getComputedStyle).scrollsX : overflowX === "hidden";
      node[its.scrollTo]({
        top: overflowY === "hidden" && !isPage(node) ? top : node[its.scrollTop],
        left: holdsX ? left : node[its.scrollLeft],
        behavior: "instant",
      });
      if (node[its.scrollTop] !== top || node[its.scrollLeft] !== left) noteScrolled(node, top, left);
    }
    drawOn();
  }

  // The part of scroller, a box that scrolls, that's on screen.
  function sightOf(scroller, pass) {
    const { left, right, top, bottom } = partInSight(scroller, pass);
    return {
      left: Math.max(left, 0),
      right: Math.min(right, window.innerWidth),
      top: Math.max(top, 0),
      bottom: Math.min(bottom, window.innerHeight),
    };
  }

  // Scrolls element's text into scroller's sight, or with none, the page's,
  // the share given of the way from its start to its end.
  function bringTo(element, scroller, share) {
    const place = textPlace(element);
    if (place === undefined) return;
    if (scroller === null) {
      scrollPage(scrolledTo() + place.top - share * (window.innerHeight - place.height));
      return;
    }
    const sight = sightOf(scroller, newPass());
    const { down, across } = scrollsAlong(scroller);
    const { [its.scrollTop]: scrollTop, [its.scrollLeft]: scrollLeft } = scroller;
    const by = { behavior: "instant" };
    if (down) by.top = place.top - sight.top - share * (sight.bottom - sight.top - place.height);
    if (across) {
      const room = sight.right - sight.left - place.width;
      const from = getComputedStyle(scroller).direction === "rtl" ? 1 - share : share;
      by.left = place.left - sight.left - from * room;
    }
    scroller[its.scrollBy](by);
    if (scroller[its.scrollTop] !== scrollTop || scroller[its.scrollLeft] !== scrollLeft) noteScrolled(scroller, scrollTop, scrollLeft);
    drawOn();
  }

  // What element's own text is drawn in, and on as far as its ancestors say:
  // its colour and theirs.
  function coloursOf(element, pass) {
    const s = pass.style(element);
    const colours = [s.webkitTextFillColor || s.color];
    for (let node = element; node !== null; node = flatParent(node)) colours.push(pass.style(node).backgroundColor);
    return colours.join();
  }

  // Whether hit testing can find what's behind element's own text now, as
  // paintedBelow() needs to: some of it is on screen, and no box it's in cuts
  // it off there.
  function canSeeBehind(element, pass) {
    const place = placeInSight(element, pass);
    return place !== null && !place.cut;
  }

  // Whether the middle of element's textPlace() is on screen, and no box it's
  // in cuts it off there.
  function startsInSight(element, pass) {
    const rect = textPlace(element);
    if (rect === undefined) return false;
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    return onScreen(x, y) && !cutOff(element, x, y, pass);
  }

  // pass, with all of the page in reach that a reader could scroll to if it
  // didn't keep them from scrolling. A body that cuts off the page scrolls
  // by script, as loupe scrolls it.
  function onWholePage(pass) {
    const box = (element) => {
      const own = pass.box(element);
      return element === document.body && own.overflowY === "clip" ? { ...own, overflowY: "scroll" } : own;
    };
    return { ...pass, box, viewport: { ...pass.viewport, reachY: pass.viewport.pageY } };
  }

  // Whether something pinned is over a good part of the screen, as the banner
  // is that a page keeps its reader from scrolling behind.
  function bannerUp(pass) {
    if (pass.modals().length > 0) return true;
    const parts = [1 / 6, 1 / 2, 5 / 6];
    return parts.some((down) =>
      parts.some((across) =>
        document
          .elementsFromPoint(window.innerWidth * across, window.innerHeight * down)
          .some((node) => pass.pin(node) !== null),
      ),
    );
  }

  // Whether element's own text, which glimpse has in sight, only went because
  // loupe scrolled on: a box it's in cuts it off now that loupe has scrolled
  // that box, the page has moved on and doesn't let a reader scroll back, the
  // browser stopped drawing it once it was off screen, or what's behind it
  // can't be found there, its own colours are as they were, and no check that
  // could see behind it found it coloured like that.
  function scrolledAway(element, glimpse, pass) {
    const scrolled = (isPage) => {
      for (let node = flatParent(element); node !== null; node = flatParent(node)) {
        if ((node === document.scrollingElement) === isPage && scrolledBoxes.get(node) >= glimpse.first) return true;
      }
      return false;
    };
    const wholePage = onWholePage(pass);
    const reasons = inspect(element, pass, false);
    const byScrolling = (reason) =>
      reason === "content-visibility:auto" ||
      (reason === "clipped" && scrolled(false)) ||
      (reason === "outside the page" && scrolled(true) && geometryReason(element, wholePage) === null) ||
      (reason === CONTRAST_REASON &&
        !seen.get(element).blended &&
        !canSeeBehind(element, pass) &&
        coloursOf(element, pass) === glimpse.colours);
    return reasons.length > 0 && reasons.every(byScrolling);
  }

  // Notes what a check or a look that began at the time at made of element's
  // text. No script runs while one is under way. Text in sight that loupe
  // has scrolled away counts as in sight still, as text off screen does,
  // unless something was over it before, or nothing it shows against was
  // behind it: nothing says whether that's so again.
  function noteLook(element, seenNow, at, pass) {
    const entry = seen.get(element);
    const glimpse = glimpsed.get(element);
    const hidden = seenNow === HIDDEN || seenNow === COVERED;
    const colours = () => coloursOf(element, pass);
    const away = hidden && glimpse !== undefined && glimpse.last !== null && scrolledAway(element, glimpse, pass);
    if (seenNow === HIDDEN && !entry.blended && canSeeBehind(element, pass)) {
      entry.blended = inspect(element, pass, true)[0] === CONTRAST_REASON;
    }
    if (!away && (hidden || ((seenNow === OFF_SCREEN || seenNow === IN_BOX) && (entry.covered || glimpse?.covered)))) {
      if (glimpse === undefined) entry.hiddenAt = hidden ? at : entry.hiddenAt;
      else if (glimpse.last !== null) {
        glimpse.last = null;
        glimpse.goneAt = at;
        glimpse.covered = seenNow === COVERED;
      }
    } else if (glimpse === undefined) {
      glimpsed.set(element, {
        place: scrolledTo(),
        first: at,
        colours: colours(),
        inSight: 0,
        last: at,
        goneAt: null,
        covered: false,
        here: false,
        came: false,
      });
    } else {
      if (glimpse.last === null) {
        Object.assign(glimpse, { place: scrolledTo(), first: at, colours: colours(), here: true, came: true });
      } else glimpse.inSight += Math.min(at - glimpse.last, MAX_LOOK_GAP_MS);
      glimpse.last = at;
      if (glimpse.inSight >= MIN_READING_MS) glimpsed.delete(element);
    }
  }

  // What look() returns. What the check that saw element's text couldn't
  // judge of it stays as that check left it, whatever look() makes of it.
  function lookingAgain(element, look) {
    const contrast = unjudged.has(element);
    const cover = unjudgedCover.get(element);
    const found = look();
    if (contrast) unjudged.add(element);
    else unjudged.delete(element);
    if (cover === undefined) unjudgedCover.delete(element);
    else unjudgedCover.set(element, cover);
    return found;
  }

  // What's made of element's text now, or HIDDEN once it's out of the page.
  function verdictNow(element, pass) {
    return element[its.isConnected] ? verdict(element, pass) : HIDDEN;
  }

  function lookAt(elements) {
    const at = performance.now();
    const pass = newPass();
    for (const element of elements) lookingAgain(element, () => noteLook(element, verdictNow(element, pass), at, pass));
    endHitTesting();
  }

  // Looks again in a moment at the text still in sight, no sooner than twice
  // the time the last look took, so that a long page is left most of its own time.
  function scheduleLook(rest = 0) {
    if (lookTimer !== null || lookError !== null) return;
    const inSight = () => [...glimpsed].filter(([, { last }]) => last !== null).map(([element]) => element);
    if (inSight().length === 0) return;
    lookTimer = setTimeout(
      () => {
        lookTimer = null;
        const started = performance.now();
        try {
          // While the pixel check has the page changed, nothing on it is as a reader sees it.
          if (inkUndo.length === 0) lookAt(inSight());
        } catch (error) {
          lookError = error;
        }
        scheduleLook(2 * (performance.now() - started));
      },
      Math.max(rest, FLASH_STEP_MS * (1 + Math.random() / 2)),
    );
  }

  // Looks at text in sight that no look has got to for FLASH_STEP_MS, before
  // loupe scrolls on: once it's off screen, nothing says whether it's covered.
  function lookBeforeScrolling() {
    const now = performance.now();
    const due = [...glimpsed].filter(([, { last }]) => last !== null && now - last >= FLASH_STEP_MS);
    if (due.length > 0) lookAt(due.map(([element]) => element));
  }

  function stopLooking() {
    clearTimeout(lookTimer);
    lookTimer = null;
    if (lookError !== null) throw lookError;
  }

  // Goes back to each place where text was seen that didn't stay in sight for
  // long enough, and watches all such text for up to FLASH_WINDOW_MS there.
  // Text in sight for MIN_READING_MS in all is seen, and text that comes and
  // goes for less is too brief to read. Text that doesn't come back was too
  // brief if it can't have been there for longer before a look found it gone.
  async function watchAgain() {
    stopLooking();
    const start = scrolledTo();
    // Text that's hidden all the same, or taken out of the page, isn't waited for.
    const matters = ([element]) => element[its.isConnected] && outcome(seen.get(element)) !== "hidden";
    const unsettled = () => [...glimpsed].filter(matters).map(([, glimpse]) => glimpse);
    while (unsettled().length > 0 && flashSpent < flashBudget) {
      const started = performance.now();
      const spent = () => performance.now() - started;
      lookAt([...glimpsed.keys()]);
      // Where the page is comes first: text in sight now is in sight here.
      const now = scrolledTo();
      const isHere = ({ last, place }) => last !== null || place === now;
      const waiting = unsettled();
      if (waiting.length === 0) break;
      const place = waiting.some(isHere) ? now : waiting[0].place;
      for (const glimpse of glimpsed.values()) {
        glimpse.here = place === now ? isHere(glimpse) : glimpse.place === place;
        glimpse.came = false;
        if (glimpse.last === null) glimpse.inSight = 0;
      }
      scrollPage(place);
      const undecided = ({ here, last }) => here && (spent() < FLASH_WINDOW_MS || last !== null);
      while (unsettled().some(undecided) && flashSpent + spent() < flashBudget) {
        await delay(WATCH_STEP_MS * (1 + Math.random()));
        lookAt([...glimpsed.keys()]);
        if (spent() < FLASH_WINDOW_MS) continue;
        for (const [element, glimpse] of glimpsed) {
          if (glimpse.last !== null || !glimpse.here) continue;
          const entry = seen.get(element);
          const brief = glimpse.came || (entry.hiddenAt !== null && glimpse.goneAt - entry.hiddenAt < MIN_READING_MS);
          entry.timing = brief ? BRIEF : UNTIMED;
          glimpsed.delete(element);
        }
      }
      flashSpent += spent();
    }
    scrollPage(start);
  }

  // Why a reader can't see element's own text; an empty list means they can.
  // With firstOnly it stops at the first reason, which is all a yes/no needs.
  function inspect(element, pass, firstOnly) {
    const s = pass.style(element);
    const box = s.display === "contents" ? nearestBoxedAncestor(element, pass) : element;
    if (box === null || !box[its.checkVisibility]() || (box !== element && skippedBy(box, element, pass))) {
      return [notRenderedReason(element, pass)];
    }

    const reasons = [];
    const add = (reason) => {
      if (!reasons.includes(reason)) reasons.push(reason);
      return firstOnly;
    };
    // A closed <details> is drawn, for its summary, and text straight inside it isn't.
    if (element[its.localName] === "details" && !element.open) return ["inside a closed <details>"];
    if (element[its.localName] === "textarea" && holdsOtherText(element) && add("replaced in its text box")) return reasons;
    // content-visibility:hidden on the element itself skips its contents, its own text included.
    if (s.contentVisibility === "hidden" && add(contentVisibilityReason(element))) return reasons;
    const ownBox = box === element;
    if (!box[its.checkVisibility](ownBox ? VISIBILITY_OPTIONS : BOX_OPTIONS)) {
      for (const reason of styleReasons(box, pass, ownBox)) {
        if (add(reason)) return reasons;
      }
    }
    const opacity = combinedOpacity(box, pass);
    if (opacity > 0 && opacity < MIN_VISIBLE_OPACITY && add("near-zero opacity")) return reasons;
    if ((s.visibility === "hidden" || s.visibility === "collapse") && add("visibility:hidden")) return reasons;
    if (!(parseFloat(s.fontSize) > 0) && add("font-size:0")) return reasons;
    const geometry = geometryReason(element, pass);
    if (geometry !== null) add(geometry);
    if (element[its.localName] === "textarea" && geometry === null && cutsOffText(element, s)) add("clipped");
    if (reasons.length === 0) {
      const unread = defacedReason(element, pass) ?? contrastReason(element, pass);
      if (unread !== null) add(unread);
    }
    return reasons;
  }

  // Why a reader can't see element's box, for an element that shows
  // something other than text, such as an iframe; an empty list means they can.
  function boxReasons(element, pass) {
    if (!element[its.checkVisibility]()) return [notRenderedReason(element, pass)];
    if (!element[its.checkVisibility](VISIBILITY_OPTIONS)) return styleReasons(element, pass, true);
    if (combinedOpacity(element, pass) < MIN_VISIBLE_OPACITY) return ["near-zero opacity"];
    const rect = element[its.getBoundingClientRect]();
    if (rect.width < MIN_READABLE_PX || rect.height < MIN_READABLE_PX) return ["too small to see"];
    const blocked = reach(element, rect, pass, { ownBox: true });
    return blocked === null ? [] : [blocked];
  }

  // Records which frame owners have been seen with a box a reader can see.
  function trackFrameOwners(owners, pass) {
    for (const owner of owners) {
      let state = frameOwners.get(owner);
      if (state === undefined) {
        state = { visible: false, offScreen: false, covered: false };
        frameOwners.set(owner, state);
      }
      if (state.visible || boxReasons(owner, pass).length > 0) continue;
      const cover = coverOf(owner, owner, [owner[its.getBoundingClientRect]()], pass);
      if (cover === VISIBLE || cover === PINNED) state.visible = true;
      else if (cover === OFF_SCREEN || cover === IN_BOX) state.offScreen = true;
      else state.covered = true;
    }
  }

  // An element is worth centring when it has a box and every reason it is
  // hidden is one a scroll animation could undo, or it's in sight now but was
  // gone when it was on screen.
  function isCentrable(element, pass) {
    if (element[its.getClientRects]().length === 0) return false;
    const reasons = lookingAgain(element, () => inspect(element, pass, false));
    return (reasons.length > 0 || seen.get(element).away) && reasons.every((reason) => CENTRABLE_REASONS.has(reason));
  }

  // Whether element's own text shows now, as far as this check can tell:
  // text with nothing on screen to hit-test counts as showing, and so does
  // text under something pinned.
  function visibleNow(element, pass) {
    const seenNow = lookingAgain(element, () => verdict(element, pass));
    return seenNow === VISIBLE || seenNow === OFF_SCREEN || seenNow === IN_BOX || seenNow === PINNED;
  }

  // A text element's record: whether its text showed at the first check
  // (null when it wasn't in the page yet), whether it showed at a later one,
  // whether it was visible every other way while off screen, at the first
  // check or later, whether it was seen only under something pinned, at the
  // first check or later, whether something solid was ever seen over it,
  // whether a check found an animation flashing it, when a check or a look
  // last found it out of sight, what the looks made of how long it shows, and
  // whether it wasn't in sight where it had been once that was on screen.
  function newEntry(atLoad) {
    return {
      atLoad,
      later: false,
      offScreenAtLoad: false,
      offScreenLater: false,
      pinnedAtLoad: false,
      pinnedLater: false,
      covered: false,
      // Whether a check that could see what's behind it found it coloured like that.
      blended: false,
      // Whether a check found it showing only for an instant.
      flashed: false,
      // The middle of its text on the page, where a check last found it off screen, and whether it was gone from
      // there, or an animation tied to scrolling showed it only at the edge, when that part came on screen.
      place: null,
      away: false,
      hiddenAt: null,
      timing: null,
      // Where scrollTarget was scrolled to when a check first saw the text
      // without being able to judge what's behind or over it.
      unjudgedAt: null,
      // Why its pixels showed it hidden, when they did.
      inkHidden: null,
      // What overlayCheck() made of text seen only under something pinned:
      // true when it stayed under something pinned wherever the page could
      // scroll it to, false when it showed somewhere, null when not checked.
      overlay: null,
    };
  }

  // How a text element ended up: "visible at load", "revealed" (hidden at the
  // first check and seen later), "appeared" (added after load and seen) or
  // "hidden". Text never on screen to hit-test counts as seen the way the
  // other checks saw it, unless something solid was seen over it or it went
  // whenever the part of the page it's on came on screen. Text seen
  // only under something pinned counts as seen, as the page scrolls under it,
  // and text that comes and goes too fast to read counts as hidden.
  function outcome(entry) {
    if (entry.inkHidden !== null || entry.timing === BRIEF) return "hidden";
    if (entry.atLoad === true) return "visible at load";
    if (entry.later) return entry.atLoad === false ? "revealed" : "appeared";
    if (entry.pinnedAtLoad) return "visible at load";
    if (entry.pinnedLater) return entry.atLoad === false ? "revealed" : "appeared";
    if (entry.covered || entry.away) return "hidden";
    if (entry.offScreenAtLoad) return "visible at load";
    if (entry.offScreenLater) return entry.atLoad === false ? "revealed" : "appeared";
    return "hidden";
  }

  // Whether loupe has scrolled a box element is in, the page aside.
  function inScrolledBox(element) {
    for (let node = flatParent(element); node !== null; node = flatParent(node)) {
      if (!isPage(node) && node !== scrollTarget && scrolledBoxes.has(node)) return true;
    }
    return false;
  }

  // The part of the screen, or of the box that scrolls it, as shares of its height, where text an animation
  // ties to scrolling has to show for a check to count it: the edges are where
  // a page can show text as it comes and goes, with no time to read it.
  const WELL_IN_VIEW = [0.15, 0.85];
  // Whether the middle of element's text is that far in from the edges of what it scrolls in.
  function isWellInView(element, pass) {
    const { left, right, top, bottom } = textPlace(element);
    const scroller = scrollerOf(element);
    const sight = scroller === null ? { top: 0, bottom: window.innerHeight } : sightOf(scroller, pass);
    const isWithin = (middle, from, to) =>
      middle >= from + (to - from) * WELL_IN_VIEW[0] && middle <= from + (to - from) * WELL_IN_VIEW[1];
    if (!isWithin((top + bottom) / 2, sight.top, sight.bottom)) return false;
    return scroller === null || !scrollsAlong(scroller).across || isWithin((left + right) / 2, sight.left, sight.right);
  }

  // The text element centreNext() has just brought to the middle.
  let centring = null;

  // The middle of element's text, as far across and down the page as it is
  // however far that's scrolled.
  function placeOf(element) {
    const { left, right, top, bottom } = textPlace(element);
    return { x: (left + right) / 2 + (scrollTarget?.[its.scrollLeft] ?? 0), y: (top + bottom) / 2 + scrolledTo() };
  }

  function placeOnScreen(place) {
    return place !== null && onScreen(place.x - (scrollTarget?.[its.scrollLeft] ?? 0), place.y - scrolledTo());
  }

  // Notes in entry when element's text, which a check found off screen, isn't
  // in sight where it was now that the place is on screen. Returns whether
  // it's in sight, but only as it passes the edge as far as this check, not
  // the first, can tell.
  function noteAway(element, entry, seenNow, pass, first) {
    if (seenNow === IN_BOX) entry.place = null;
    else if (seenNow === OFF_SCREEN) {
      if (placeOnScreen(entry.place)) entry.away = true;
      entry.place = inScrolledBox(element) ? null : placeOf(element);
    } else if (seenNow === HIDDEN) {
      if (entry.offScreenAtLoad || entry.offScreenLater) entry.away = true;
    } else if (seenNow === VISIBLE && !first && element !== centring && pass.tied(element)) {
      if (isWellInView(element, pass)) return false;
      entry.away = true;
      return true;
    }
    return false;
  }

  // Checks each of elements and updates its entry with what it finds.
  function recordAll(elements, pass, first) {
    const startedAt = performance.now();
    const doubted = elements.filter((element) => seenOnlyPinned(seen.get(element)) && unjudged.has(element));
    const verdicts = elements.map((element) => [element, verdict(element, pass)]);
    const visible = verdicts.filter(([, seenNow]) => seenNow !== HIDDEN && seenNow !== COVERED);
    const flashed = flashing(
      visible.map(([element]) => element),
      pass,
    );
    for (const [element, seenNow] of verdicts) {
      if (flashed.has(element)) {
        record(seen.get(element), FLASHED, first);
        continue;
      }
      const entry = seen.get(element);
      if (!noteAway(element, entry, seenNow, pass, first)) record(entry, seenNow, first);
      if (entry.unjudgedAt === null && scrollTarget !== null && (unjudged.has(element) || unjudgedCover.has(element))) {
        if (seenNow !== HIDDEN && seenNow !== COVERED) entry.unjudgedAt = scrollTarget[its.scrollTop];
      }
      noteLook(element, seenNow, startedAt, pass);
    }
    // Text under something pinned stays checked as the page scrolls on, and once it's off the screen its styles can't
    // tell of a picture behind it. What the check that saw it couldn't judge is still for its pixels to settle.
    for (const element of doubted) if (seenOnlyPinned(seen.get(element))) unjudged.add(element);
    lastCheckAt = startedAt;
    scheduleLook();
  }

  // Checks every text element no check has seen yet, or with newOnly those
  // that weren't in the page at the last check.
  function checkUnseen(newOnly) {
    const pass = newPass();
    const { elements, owners } = readTree();
    const unsettled = elements.filter((element) => {
      let entry = seen.get(element);
      if (entry === undefined) {
        // It wasn't in the page at the last check, so no one could see it then.
        entry = { ...newEntry(null), hiddenAt: lastCheckAt };
        seen.set(element, entry);
      } else if (newOnly) return false;
      if (entry.atLoad === true || entry.later) return false;
      // Text already seen visible but off screen needs checking again only once some of it, or the place it was, is
      // on screen, or once it's gone: a page can take away more than a screen of text as the first of it comes.
      if (!(entry.offScreenAtLoad || entry.offScreenLater)) return true;
      const boxes = ownTextBoxes(element);
      return boxes.length === 0 || placeOnScreen(entry.place) || anyOnScreen(boxes);
    });
    recordAll(unsettled, pass, false);
    trackFrameOwners(owners, pass);
  }

  // Updates entry with what a check made of its element. Text visible but
  // off screen or under something pinned at the first check, and then seen
  // on screen with nothing over it, counts as visible at load. Text under
  // something pinned stays checked, so a later step can see it clear.
  function record(entry, seenNow, first) {
    if (seenNow === VISIBLE) {
      if (first || entry.offScreenAtLoad || entry.pinnedAtLoad) entry.atLoad = true;
      else entry.later = true;
    } else if (seenNow === PINNED) {
      if (first || entry.offScreenAtLoad) entry.pinnedAtLoad = true;
      else entry.pinnedLater = true;
    } else if (seenNow === OFF_SCREEN || seenNow === IN_BOX) {
      if (first) entry.offScreenAtLoad = true;
      else entry.offScreenLater = true;
    } else if (seenNow === COVERED) {
      entry.covered = true;
    } else if (seenNow === FLASHED) {
      entry.flashed = true;
    }
  }

  // Whether every check that found the text on screen found it under
  // something pinned.
  function seenOnlyPinned(entry) {
    return (entry.pinnedAtLoad || entry.pinnedLater) && entry.atLoad !== true && !entry.later && outcome(entry) !== "hidden";
  }

  // Whether no check has had entry's text in view, so that it counts as seen going by its styles alone.
  function isUnlooked(entry) {
    if (entry === undefined || entry.atLoad === true || entry.later) return false;
    if (entry.away || entry.covered || entry.pinnedAtLoad || entry.pinnedLater) return false;
    return entry.offScreenAtLoad || entry.offScreenLater;
  }

  function unlookedTexts() {
    return collectTextElements().filter((element) => isUnlooked(seen.get(element)));
  }

  // The texts and the boxes of frames showNext() has tried to bring into sight.
  const shownNext = new WeakSet();

  // Whether element's own text, covered where a check saw it in scroller,
  // shows anywhere that scrolls it to: an arrow over one edge of a row of
  // cards, or a heading that sticks to the top of a list, covers it at one
  // end only.
  function showsInBox(element, scroller) {
    const box = boxHolding(element, newPass());
    if (box === null) return false;
    // The page may have left the box itself off the screen, where nothing in it can be hit.
    bringToMiddle(element);
    for (let position = 0; position < OVERLAY_POSITIONS; position += 1) {
      bringTo(element, scroller, position / (OVERLAY_POSITIONS - 1));
      if (coverOf(element, box, ownTextBoxes(element), newPass()) === VISIBLE) return true;
    }
    return false;
  }

  // How many scroll positions overlayCheck() tries for each piece of text.
  const OVERLAY_POSITIONS = 9;

  // The scrollTop values of scrollTarget, OVERLAY_POSITIONS of them evenly
  // apart, from the one that puts the bottom of rects at the bottom of the
  // box it scrolls to the one that puts their top at its top, as far as it
  // scrolls.
  function scrollPositions(rects) {
    const isPage = scrollTarget === document.scrollingElement || scrollTarget === document.documentElement;
    const band = isPage ? { top: 0, bottom: window.innerHeight } : scrollTarget[its.getBoundingClientRect]();
    const now = scrollTarget[its.scrollTop];
    const last = Math.max(0, scrollTarget[its.scrollHeight] - scrollTarget[its.clientHeight]);
    const clamp = (value) => Math.min(Math.max(value, 0), last);
    const low = clamp(now + Math.max(...rects.map((rect) => rect.bottom)) - band.bottom);
    const high = clamp(now + Math.min(...rects.map((rect) => rect.top)) - band.top);
    return Array.from({ length: OVERLAY_POSITIONS }, (_, index) => low + ((high - low) * index) / (OVERLAY_POSITIONS - 1));
  }

  // Whether element's own text stays under something pinned wherever the
  // page scrolls it, at the positions scrollPositions() gives: a header or a
  // banner at one edge of the screen covers it at one end only. Leaves the
  // page scrolled where it tried last.
  function underOverlayWherever(element) {
    const pass = newPass();
    const box = pass.style(element).display === "contents" ? nearestBoxedAncestor(element, pass) : element;
    const rects = ownTextBoxes(element);
    if (box === null || rects.length === 0) return false;
    // A page that doesn't scroll shows its text only where it is.
    const positions = scrollTarget === null ? [null] : scrollPositions(rects);
    let pinned = false;
    for (const position of positions) {
      if (position !== null) scrollPage(position);
      const cover = coverOf(element, box, ownTextBoxes(element), newPass());
      if (cover === VISIBLE || cover === IN_BOX) return false;
      if (cover === PINNED) pinned = true;
    }
    return pinned;
  }

  function chooseScrollTarget(pass) {
    const root = document.scrollingElement || document.documentElement;
    if (pass.viewport.scrollsY && root[its.scrollHeight] > root[its.clientHeight] + 1) return root;
    // Some apps lock the page itself and scroll an inner panel instead. A
    // page locked behind a banner holds more than any panel in it, and only
    // a script can scroll it.
    let best = null;
    let bestArea = 0;
    for (const element of document.body === null ? [] : document.body.querySelectorAll("*")) {
      if (element[its.scrollHeight] <= element[its.clientHeight] + 1) continue;
      const overflowY = pass.style(element).overflowY;
      if (overflowY !== "auto" && overflowY !== "scroll") continue;
      const area = element[its.clientWidth] * element[its.clientHeight];
      if (area > bestArea) {
        best = element;
        bestArea = area;
      }
    }
    const holds = (element) => (element === null ? 0 : element[its.clientWidth] * element[its.scrollHeight]);
    // No script can scroll a body that cuts off what's past its edge without overflow: hidden.
    const { body } = document;
    const bodyScrolls = body !== null && pass.box(body).overflowY === "clip" && pass.style(body).overflowY === "hidden";
    const page = bodyScrolls ? body : root;
    return page.scrollHeight > page.clientHeight + 1 && holds(page) > holds(best) ? page : best;
  }

  function nextFrame() {
    // requestAnimationFrame can stall in a page that isn't being drawn, so a
    // timer stands in for it.
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, 100);
      requestAnimationFrame(() => {
        clearTimeout(timer);
        resolve();
      });
    });
  }

  function delay(milliseconds) {
    return new Promise((resolve) => setTimeout(resolve, Math.max(0, milliseconds)));
  }

  function endTime(animation) {
    return animation.effect === null ? Infinity : animation.effect.getComputedTiming().endTime;
  }

  // The longest arrival() waits.
  const MAX_ARRIVAL_MS = 2000;

  // The animations and transitions with an end that are running on element and
  // what it's in, as one is that a page starts whenever text comes into view.
  function arriving(element) {
    const running = [];
    for (let node = element; node !== null; node = flatParent(node)) {
      running.push(...node[its.getAnimations]().filter((one) => one.playState === "running" && Number.isFinite(endTime(one))));
    }
    return running.filter((one) => one.timeline === document.timeline);
  }

  // Notes which of the texts being looked at the page is animating.
  function noteArriving() {
    for (const one of inkGroup) one.arriving ||= arriving(one.element).length > 0;
  }

  async function arrival(element) {
    endHitTesting();
    await Promise.race([Promise.allSettled(arriving(element).map((one) => one.finished)), delay(MAX_ARRIVAL_MS)]);
  }

  // An element's text with all whitespace removed, which is how the static
  // scan's text (strings joined by spaces) and the live text (joined by
  // nothing) can be compared. Script and style text is left out on both sides.
  function textKey(element) {
    if (element[its.querySelector]("script, style, template") === null) return element[its.textContent].replace(/\s+/g, "");
    let key = "";
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
      if (node[its.parentElement][its.closest]("script, style, template") === null) key += node.data.replace(/\s+/g, "");
    }
    return key;
  }

  // The text elements of every live element that matches a static candidate
  // now, grouped by candidate. Only elements the scanner has seen count.
  function copiesNow() {
    const copies = Array.from({ length: staticCount }, () => []);
    for (const element of document.body === null ? [] : document.body.querySelectorAll("*")) {
      if (!staticTags.has(element[its.localName])) continue;
      const indexes = staticWanted.get(element[its.localName] + "|" + textKey(element));
      if (indexes === undefined) continue;
      const members = [element, ...element[its.querySelectorAll]("*")].filter((node) => seen.has(node));
      for (const index of indexes) copies[index].push(members);
    }
    return copies;
  }

  function setStaticCandidates(candidates) {
    staticWanted = new Map();
    staticKeys = candidates.map((candidate) => candidate.tag + "|" + candidate.text.replace(/\s+/g, ""));
    staticKeys.forEach((key, index) => {
      if (!staticWanted.has(key)) staticWanted.set(key, []);
      staticWanted.get(key).push(index);
    });
    staticTags = new Set(candidates.map((candidate) => candidate.tag));
    staticCount = candidates.length;
    // A reduce, not Math.max(...), which a page with enough candidates could overflow.
    longestStaticText = staticKeys.reduce((longest, key) => Math.max(longest, key.length - key.indexOf("|") - 1), 0);
  }

  // Before the first paint a reader sees nothing, and a stylesheet that
  // hides a copy may not have arrived yet, so nothing counts as seen until then.
  function painted() {
    if (!hasPainted) hasPainted = performance.getEntriesByType("paint").length > 0;
    return hasPainted;
  }

  function watchWithText(element, text) {
    const indexes = staticWanted.get(element[its.localName] + "|" + text);
    if (indexes === undefined) return;
    for (const index of indexes) watchedCopies[index].add(element);
  }

  function watchSubtree(root) {
    for (const element of [root, ...root[its.querySelectorAll]("*")]) {
      if (staticTags.has(element[its.localName])) watchWithText(element, textKey(element));
    }
  }

  // New text inside element changes the text of element and its ancestors.
  // An ancestor holds at least the text of its descendants, so the walk stops
  // once the text is longer than any candidate's.
  function watchAncestors(element) {
    for (let node = element; node !== null && node !== document.documentElement; node = node[its.parentElement]) {
      const text = textKey(node);
      if (text.length > longestStaticText) return;
      if (staticTags.has(node[its.localName])) watchWithText(node, text);
    }
  }

  function sampleWatched() {
    if (!painted()) return;
    watchSamples += 1;
    const now = performance.now();
    let pass = null;
    for (let index = 0; index < staticCount; index += 1) {
      if (firstVisibleAt[index] !== null) continue;
      for (const element of watchedCopies[index]) {
        // A node can be removed, or keep its place and change its words.
        if (!element[its.isConnected] || element[its.localName] + "|" + textKey(element) !== staticKeys[index]) {
          watchedCopies[index].delete(element);
          continue;
        }
        if (pass === null) pass = newPass();
        if (collectTextElements(element).some((member) => visibleNow(member, pass))) {
          firstVisibleAt[index] = now;
          break;
        }
      }
    }
  }

  function watchMutations(records) {
    // Many records can share a parent, so each grown element is walked once.
    const grown = new Set();
    for (const record of records) {
      if (!record.target[its.isConnected]) continue;
      if (record.type === "characterData") {
        if (record.target[its.parentElement] !== null) grown.add(record.target[its.parentElement]);
        continue;
      }
      if (record.addedNodes.length === 0) continue;
      for (const node of record.addedNodes) {
        if (node[its.nodeType] === Node.ELEMENT_NODE && node[its.isConnected]) watchSubtree(node);
      }
      if (record.target[its.nodeType] === Node.ELEMENT_NODE) grown.add(record.target);
    }
    for (const element of grown) watchAncestors(element);
  }

  // Checked at the next frame rather than at once, so a node a script hides
  // again before the browser paints doesn't count as seen.
  function sampleAtNextFrame() {
    if (sampleQueued) return;
    sampleQueued = true;
    nextFrame().then(
      guarded(() => {
        sampleQueued = false;
        if (watching) sampleWatched();
      }),
    );
  }

  function stopWatching() {
    watching = false;
    if (watchTimer !== null) clearInterval(watchTimer);
    watchTimer = null;
    if (watchObserver !== null) watchObserver.disconnect();
    watchObserver = null;
  }

  // An error inside a timer or an observer would otherwise vanish, and the
  // trace would quietly lose what the watch was there to catch.
  function guarded(work) {
    return (...args) => {
      if (watchError !== null) return;
      try {
        work(...args);
      } catch (error) {
        watchError = String(error instanceof Error ? error.message : error);
        stopWatching();
      } finally {
        endHitTesting();
      }
    };
  }

  // Each text element belongs to exactly one unit, so no text is quoted twice.
  function textOf(root, rootOf) {
    const pieces = [];
    forEachComposed(root, (node) => {
      if (node[its.nodeType] !== Node.TEXT_NODE || rootOf.get(ownerOf(node)) !== root) return;
      const text = node.data.trim();
      if (text !== "") pieces.push(text);
    });
    return pieces.join(" ");
  }

  // The element each of finish()'s hidden_units was read from, in the same
  // order. render.py never asks for them; the browser extension outlines them.
  let hiddenRootElements = [];

  const scanner = {
    // Starts watching the static candidates ({tag, text}) for the rest of
    // the scan. Returns how many there are.
    watchStatic(candidates) {
      stopWatching();
      setStaticCandidates(candidates);
      watchedCopies = Array.from({ length: staticCount }, () => new Set());
      firstVisibleAt = new Array(staticCount).fill(null);
      if (staticCount === 0) return staticCount;
      guarded(() => {
        if (document.body !== null) watchSubtree(document.body);
        sampleWatched();
      })();
      if (watchError !== null) return staticCount;
      watching = true;
      watchObserver = new MutationObserver(
        guarded((records) => {
          watchMutations(records);
          sampleAtNextFrame();
        }),
      );
      watchObserver.observe(document, { childList: true, subtree: true, characterData: true });
      watchTimer = setInterval(guarded(sampleWatched), WATCH_INTERVAL_MS);
      return staticCount;
    },

    watchStatus() {
      return { samples: watchSamples, error: watchError };
    },

    // The first check. budget is how many milliseconds loupe may take to
    // judge text that comes and goes, over the whole scan.
    recordLoad(budget) {
      flashBudget = budget;
      firstCheckAt = performance.now();
      pageStart = [document.scrollingElement, document.body]
        .filter((node) => node !== null)
        .map((node) => [node, node[its.scrollTop], node[its.scrollLeft]]);
      scrolledAtFirst = window.scrollY;
      const pass = newPass();
      const { elements, owners } = readTree();
      for (const element of elements) seen.set(element, newEntry(false));
      scrollTarget = chooseScrollTarget(pass);
      recordAll(elements, pass, true);
      trackFrameOwners(owners, pass);
      return seen.size;
    },

    // Takes closed shadow roots render.py found, so their text is checked
    // like any other. Returns how many it hadn't been given before.
    adoptShadowRoots(...roots) {
      let added = 0;
      for (const root of roots) {
        if (!(root instanceof ShadowRoot) || closedRoots.get(root.host) === root) continue;
        closedRoots.set(root.host, root);
        added += 1;
      }
      return added;
    },

    // Why a reader can't see the box of owner, an element holding a frame,
    // with its tag. No reasons when any check saw it.
    frameOwnerReasons(owner) {
      const state = frameOwners.get(owner);
      if (state !== undefined && state.visible) return { tag: owner[its.localName], reasons: [] };
      const pass = newPass();
      const reasons = boxReasons(owner, pass);
      if (reasons.length > 0) return { tag: owner[its.localName], reasons };
      const cover = coverOf(owner, owner, [owner[its.getBoundingClientRect]()], pass);
      // A box off screen whenever it was checked counts as showing, unless something solid was seen over it.
      const covered = cover === COVERED || (state !== undefined && state.covered && (cover === OFF_SCREEN || cover === IN_BOX));
      return { tag: owner[its.localName], reasons: covered ? [COVERED_REASON] : [] };
    },

    // Brings owner, an element holding a frame, to the middle of the
    // viewport, where the frame's own scroll animations can fire.
    showFrameOwner(owner) {
      bringToMiddle(owner);
      return true;
    },

    // The own text of every text element in this document, up to limit
    // characters, for a frame whose box a reader can't see.
    frameText(limit) {
      const pieces = [];
      let size = 0;
      const elements = collectTextElements();
      for (const element of elements) {
        for (const node of ownTextNodes(element)) {
          const text = node.data.trim();
          if (text === "") continue;
          pieces.push(text);
          size += text.length + 1;
          if (size > limit) return { text: pieces.join(" ").slice(0, limit), elements: elements.length };
        }
      }
      return { text: pieces.join(" "), elements: elements.length };
    },

    // The document's content type, and its text when it's plain text, so a
    // frame that shows only loupe's own refusal can be told apart.
    documentKind(limit) {
      const plain = document.contentType === "text/plain" && document.body !== null;
      return { contentType: document.contentType, text: plain ? document.body.textContent.slice(0, limit) : "" };
    },

    // Pairs each candidate passed to watchStatic() with every live element of
    // the same tag and text. Run right after recordLoad(); compareStatic()
    // matches against the final page as well. Returns how many candidates
    // found at least one copy.
    matchStatic() {
      staticCopies = copiesNow();
      return staticCopies.filter((copies) => copies.length > 0).length;
    },

    // For each candidate, for each copy matched at load or in the final page,
    // the state of each of its text elements. A framework can replace a node
    // after load, so the final page may hold the copy a reader actually saw.
    // A copy the watch saw visible adds one more state: visible at load if
    // that was at or before the first check, revealed if after it.
    compareStatic() {
      const state = (element) => {
        const ended = outcome(seen.get(element));
        if (ended === "visible at load") return ended;
        // Seen later, whether revealed by scrolling or added after load.
        return ended === "hidden" ? "still hidden" : "revealed on scroll";
      };
      // The watch counts text off the screen as seen, which the checks have since found gone whenever it was on it.
      const wentAway = (members) => members.length > 0 && members.every((element) => seen.get(element).away && state(element) === "still hidden");
      const finalCopies = copiesNow();
      return staticCopies.map((copies, index) => {
        const all = copies.concat(finalCopies[index]);
        const states = all.map((members) => members.map(state));
        const visibleAt = firstVisibleAt[index] ?? null;
        if (visibleAt !== null && !(all.length > 0 && all.every(wentAway))) {
          states.push([firstCheckAt !== null && visibleAt <= firstCheckAt ? "visible at load" : "revealed on scroll"]);
        }
        return states;
      });
    },

    recheck() {
      checkUnseen(false);
    },

    scrollToTop() {
      scrollPage(0);
    },

    // Scrolls every box in the page that loupe scrolled back to where it was, for the extension, whose reader has the
    // page open.
    putBoxesBack() {
      for (const [node, [top, left]] of boxStarts) node[its.scrollTo]({ top, left, behavior: "instant" });
      boxStarts.clear();
    },

    // Scrolls down by one screen and reports whether that reached the bottom.
    // The first is cut short by some other amount each time, so that no page
    // can show its text just where every scan stops.
    scrollOneViewport() {
      if (scrollTarget === null) return true;
      lookBeforeScrolling();
      const before = scrollTarget[its.scrollTop];
      scrollPage(before + scrollTarget[its.clientHeight] * (before === 0 ? 0.5 + Math.random() / 2 : 1));
      return scrollTarget[its.scrollTop] <= before || scanner.atBottom();
    },

    // Scrolling down the page doesn't scroll the boxes in it, and a tall page
    // goes on past where it stops. This brings the next text or frame that no
    // check has had in view, and what comes after it, into sight, some way in
    // from the edge each time. Returns false when none is left, or budget
    // milliseconds have gone on ones that can't be brought there.
    showNext(budget) {
      const until = performance.now() + budget;
      const frames = [...frameOwners].filter(([, state]) => !state.visible && !state.covered && state.offScreen);
      for (const element of [...unlookedTexts(), ...frames.map(([owner]) => owner)]) {
        if (shownNext.has(element)) continue;
        if (performance.now() >= until) return false;
        shownNext.add(element);
        bringToMiddle(element);
        bringTo(element, scrollerOf(element), 0.1 + Math.random() * 0.2);
        if (anyOnScreen(frameOwners.has(element) ? [element[its.getBoundingClientRect]()] : ownTextBoxes(element))) return true;
      }
      return false;
    },

    // Looks at what's over the rest of the text no check has had in view, once
    // showNext() has had its time, for at most budget milliseconds. It doesn't
    // wait for the page to do anything as the text comes into sight.
    lookAtRest(budget) {
      const until = performance.now() + budget;
      const rest = unlookedTexts();
      let next = 0;
      while (next < rest.length && performance.now() < until) {
        bringToMiddle(rest[next]);
        bringTo(rest[next], scrollerOf(rest[next]), 0.1);
        const pass = newPass();
        for (let first = true; next < rest.length && performance.now() < until; first = false) {
          const cover = verdict(rest[next], pass);
          if (!first && (cover === OFF_SCREEN || cover === IN_BOX)) break;
          if (cover === VISIBLE || cover === COVERED || cover === PINNED) record(seen.get(rest[next]), cover, false);
          next += 1;
        }
      }
      endHitTesting();
    },

    // How many texts count as seen by their styles alone, as no check has had them in view.
    unlookedCount() {
      return unlookedTexts().length;
    },

    // Some reveals fire only when an element reaches one position, such as an
    // observer watching a band in the middle of the viewport, and screen-sized
    // steps can skip that position. This scrolls the next still-hidden element
    // that has a box to the middle of the viewport. Returns false when none is
    // left. Elements without a box (display:none) can't be moved into view.
    // Text that was gone once on screen is tried here again, and what an
    // animation ties to scrolling isn't always brought to the same place.
    centreNext() {
      const pass = newPass();
      for (const element of collectTextElements()) {
        const entry = seen.get(element);
        if (entry === undefined || entry.atLoad === true || entry.later || centred.has(element)) continue;
        centred.add(element);
        if (!isCentrable(element, pass)) continue;
        centring = element;
        bringToMiddle(element);
        if (pass.tied(element)) scrollPage(scrolledTo() + (Math.random() - 0.5) * 0.6 * window.innerHeight);
        return true;
      }
      centring = null;
      return false;
    },

    // Waits for text that was gone once on screen to finish coming into view,
    // where the page animates that each time.
    async arrived() {
      if (centring !== null && seen.get(centring).away) await arrival(centring);
    },

    uncentredCount() {
      const pass = newPass();
      let count = 0;
      for (const element of collectTextElements()) {
        const entry = seen.get(element);
        if (entry === undefined || entry.atLoad === true || entry.later || centred.has(element)) continue;
        if (isCentrable(element, pass)) count += 1;
      }
      return count;
    },

    // Text every check found under something pinned may be text a reader
    // never sees, or text that only passed under a header or a banner as the
    // page scrolled a screen at a time. This tries each such text at the
    // positions underOverlayWherever() tries, up to limit of them and for at
    // most budget milliseconds, as centreNext() does, leaving the page
    // scrolled where it tried last. Text covered in a box that scrolls is
    // tried where that takes it too. Returns how many it checked and how many
    // were left when the limit or the time ran out.
    overlayCheck(limit, budget) {
      const started = performance.now();
      let checked = 0;
      let unchecked = 0;
      for (const element of collectTextElements()) {
        const entry = seen.get(element);
        if (entry === undefined || entry.atLoad === true || entry.later) continue;
        const pinned = seenOnlyPinned(entry);
        const scroller = pinned || entry.covered ? scrollerOf(element) : null;
        if (!pinned && scroller === null) continue;
        if (checked >= limit || performance.now() - started >= budget) {
          unchecked += 1;
          continue;
        }
        checked += 1;
        if (scroller !== null && showsInBox(element, scroller)) record(entry, VISIBLE, false);
        else if (pinned) entry.overlay = underOverlayWherever(element);
      }
      return { checked, unchecked };
    },

    // How many elements the document has, its shadow roots' included,
    // counting no further than one past limit, so a huge page costs no more
    // than limit to count.
    elementCount(limit) {
      let count = 0;
      const walkers = [document.createTreeWalker(document, NodeFilter.SHOW_ELEMENT)];
      while (walkers.length > 0 && count <= limit) {
        const element = walkers[walkers.length - 1].nextNode();
        if (element === null) {
          walkers.pop();
          continue;
        }
        count += 1;
        const shadow = shadowRootOf(element);
        if (shadow !== null) walkers.push(document.createTreeWalker(shadow, NodeFilter.SHOW_ELEMENT));
      }
      return count;
    },

    // The document's text as it stands, without what no browser draws, up to
    // limit characters, for counting how many copies of a text it shows.
    pageText(limit) {
      const parts = [];
      let size = 0;
      const walker = document.createTreeWalker(document.documentElement, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
        const parent = node[its.parentElement];
        if (parent !== null && parent[its.closest](NEVER_DRAWN) !== null) continue;
        parts.push(node.data);
        size += node.data.length + 1;
        if (size > limit) return { text: "", complete: false };
      }
      return { text: parts.join(" "), complete: true };
    },

    // Each text node of the document as it stands, shadow roots included and
    // what no browser draws left out, up to limit characters in all, with
    // whether a reader saw it: "1" for text some check saw, "0" for hidden
    // text and "2" for text no check judges, the page's title and the options
    // of a <select> that shows, any of which a page can keep out of the list.
    // Run after finish(), which settles them, so the text in the HTML as
    // served can be matched to it. dropDowns has the choices of each <select>
    // that shows, by the places of their text in texts, and which it shows,
    // whole or not.
    drawnTexts(limit) {
      const texts = [];
      const dropDowns = new Map();
      let seenBy = "";
      let size = 0;
      const root = document.documentElement;
      if (root === null) return { texts, seen: seenBy, dropDowns: [], complete: true };
      drawn = [];
      drawnIn = new Map();
      forEachComposed(root, (node) => {
        if (node[its.nodeType] !== Node.TEXT_NODE || size > limit) return;
        const owner = ownerOf(node);
        if (owner === null || node.data.trim() === "") return;
        if (composedClosest(owner, NEVER_DRAWN) !== null) return;
        size += node.data.length + 1;
        texts.push(node.data);
        const entry = seen.get(owner);
        let how = "1";
        if (entry !== undefined && outcome(entry) === "hidden") how = "0";
        else if (entry === undefined || owner[its.localName] === "select") how = "2";
        seenBy += how;
        if (!drawnIn.has(owner)) drawnIn.set(owner, []);
        drawnIn.get(owner).push(drawn.length);
        drawn.push({ node, data: node.data, seen: how, words: null });
        const select = owner[its.closest]("select");
        if (select === null || how === "0") return;
        if (!dropDowns.has(select)) dropDowns.set(select, dropDown(select));
        const { shown, choices } = dropDowns.get(select);
        const option = node[its.parentElement][its.closest]("option");
        if (option !== null && choices.at(-1)?.option === option) choices.at(-1).nodes.push(drawn.length - 1);
        else choices.push({ option, nodes: [drawn.length - 1], shown: option !== null && (shown === null || shown === option) });
      });
      if (size > limit) return { texts: [], seen: "", dropDowns: [], complete: false };
      const listed = Array.from(dropDowns, ([select, { choices }]) => ({
        shadow: select[its.getRootNode]() instanceof ShadowRoot,
        texts: choices.map(({ option, nodes, shown }) => ({
          nodes,
          label: option === null ? null : (option[its.getAttribute]("label") ?? ""),
          shown,
        })),
      }));
      return { texts, seen: seenBy, dropDowns: listed, complete: true };
    },

    // Whether a reader can make out the whole of each choice whose text starts
    // at one of indexes in drawnTexts()' texts, where its <select> shows it.
    // One left when the time runs out counts as out of sight, as only text
    // that could be an order is asked about.
    choicesInSight(indexes) {
      return indexes.map((index) => this.choiceInSight(drawn[index].node[its.parentElement][its.closest]("option")));
    },

    // The same of one <option>. The extension asks about each itself.
    choiceInSight(option) {
      const started = performance.now();
      const inSight = msOnChoices < MAX_CHOICES_MS && readsWhole(option);
      endHitTesting();
      msOnChoices += performance.now() - started;
      return inSight;
    },

    atBottom() {
      if (scrollTarget === null) return true;
      return scrollTarget[its.scrollTop] + scrollTarget[its.clientHeight] >= scrollTarget[its.scrollHeight] - 2;
    },

    // Waits for running transitions and animations that have an end. Returns
    // false when some were still running at the deadline.
    async settle(maxMilliseconds) {
      const deadline = performance.now() + maxMilliseconds;
      await nextFrame();
      await nextFrame();
      while (performance.now() < deadline) {
        const running = document
          .getAnimations()
          .filter((animation) => animation.playState === "running" && Number.isFinite(endTime(animation)));
        if (running.length === 0) return true;
        await Promise.race([
          Promise.allSettled(running.map((animation) => animation.finished)),
          delay(deadline - performance.now()),
        ]);
        await nextFrame();
      }
      return false;
    },

    // Chooses the text elements that count as visible only because the styles
    // couldn't judge what's behind or over them, for render.py to judge from
    // pixels. Text once seen visible isn't checked again, so these sets still
    // hold what the check that saw it couldn't judge.
    inkCandidates() {
      const pass = newPass();
      const rings = ringsOn(pass);
      inkElements = [];
      inkGlass = [];
      for (const element of collectTextElements()) {
        const entry = seen.get(element);
        if (entry === undefined || outcome(entry) === "hidden") continue;
        if (!unjudged.has(element) && !unjudgedCover.has(element)) {
          if (underRing(element, rings, pass)) unjudgedCover.set(element, COVERED_REASON);
          else if (firstLineApart(element, pass)) unjudged.add(element);
          else continue;
        }
        inkElements.push(element);
      }
      // An element outside the HTML, SVG and MathML namespaces has no inline style to set, so it stays unjudged.
      inkQueue = inkElements
        .filter((element) => element[its.style] !== undefined)
        .map((element) => ({ element, alone: false, waited: false }));
      if (inkQueue.length > 1) {
        forEachComposed(document.body, (node) => {
          if (node[its.nodeType] === Node.ELEMENT_NODE && pass.style(node).backdropFilter !== "none") inkGlass.push(node);
        });
      }
      return inkElements.length;
    },

    // Brings the next text to look at into sight, with every other waiting
    // one that can be judged from the same screenshots, or by itself takes
    // away whatever fixed or sticky element is over it, which the page
    // scrolls under, and every modal dialog it isn't in. Returns clip, the
    // viewport box to take the screenshots of, null when the text can't be
    // brought into sight, or null itself when there's nothing left to look at.
    async inkPrepare() {
      inkGroup = [];
      inkQueue = inkQueue.filter(({ element }) => element[its.isConnected]);
      if (inkQueue.length === 0) return null;
      const lead = inkQueue[0];
      const { element } = lead;
      let pass = newPass();
      const box = boxHolding(element, pass);
      if (box === null) {
        inkQueue.shift();
        return { clip: null };
      }
      bringIntoSight(element, box, pass);
      if (lead.waited) await arrival(element);
      pass = newPass();
      const rects = ownTextBoxes(element);
      inkArea = inkClip(rects);
      if (inkArea === null) {
        inkQueue.shift();
        inkOutOfSight.add(element);
        return { clip: null };
      }
      const covers = pinnedCovers(element, box, pass);
      const modals = pass.modals();
      const together = lead.alone || modals.length > 0 ? [] : textsInSightWith(element, covers, pass);
      // Hit testing puts back the style attributes it changed, which would take the opacity away again.
      endHitTesting();
      if (together.length > 1) {
        inkGroup = together.map((one) => ({ element: one.element, letters: letterBoxes(one.element, pass), gone: false }));
        // Any of them that doesn't show in these is looked at by itself.
        const chosen = new Set(inkGroup.map((one) => one.element));
        for (const waiting of inkQueue) waiting.alone ||= chosen.has(waiting.element);
        const all = together.flatMap((one) => one.rects);
        const x = Math.floor(Math.min(...all.map((rect) => rect.left)));
        const y = Math.floor(Math.min(...all.map((rect) => rect.top)));
        const right = Math.ceil(Math.max(...all.map((rect) => rect.right)));
        const bottom = Math.ceil(Math.max(...all.map((rect) => rect.bottom)));
        inkArea = { x, y, width: right - x, height: bottom - y };
      } else {
        inkQueue.shift();
        inkGroup = [{ element, letters: letterBoxes(element, pass), gone: false, lead }];
      }
      uncover(element, covers, modals);
      keepInkInside(inkGroup.map((one) => one.element));
      return { clip: inkArea };
    },

    // Takes away the ink of the texts being looked at: the colour of their
    // letters, their outline and shadow, their first line's and first
    // letter's too. Returns whether the browser shows any of it gone, which a
    // shadow root's own rules for slotted elements could stop.
    inkOff() {
      const pass = newPass();
      const letters = inkGroup.map(({ element }) => pass.paintsLetters(element));
      noteArriving();
      for (const [index, { element }] of inkGroup.entries()) {
        if (!element[its.isConnected]) continue;
        markForInk(element, INK_ATTRIBUTE);
        for (const [property, value] of INK_OFF) overrideStyle(element, property, value);
        if (letters[index] !== null) {
          // A background cut to the letters' shape paints them, whatever their colour.
          overrideStyle(letters[index], "transition", "none");
          overrideStyle(letters[index], "background-image", "none");
          overrideStyle(letters[index], "background-color", "transparent");
        }
      }
      takeFromHighlights(inkGroup.map((one) => one.element).filter((element) => element[its.isConnected]), pass);
      for (const one of inkGroup) {
        const s = getComputedStyle(one.element);
        one.gone =
          one.element[its.isConnected] &&
          transparent(s.webkitTextFillColor) &&
          s.textShadow === "none" &&
          (parseFloat(s.webkitTextStrokeWidth) === 0 || transparent(s.webkitTextStrokeColor));
      }
      return inkGroup.some((one) => one.gone);
    },

    // Notes which of the texts being looked at the page is animating, as it
    // can whenever one comes into view, which bringing it there did. inkOff()
    // does so too, which is too late where the first screenshot takes long.
    inkNoteArriving() {
      noteArriving();
    },

    // Puts back everything inkPrepare() and inkOff() changed.
    inkRestore() {
      restoreInk();
      return true;
    },

    // Judges the texts being looked at from the screenshots taken before and
    // after inkOff(), PNGs in base64. Returns whether they could be compared.
    async inkCompare({ before, after }) {
      const both = await pixelsOfBoth(before, after);
      if (both === null) return false;
      const [one, other] = both;
      const ratios = new Map();
      for (const { element, letters, gone, arriving: moving, lead } of inkGroup) {
        if (!gone) continue;
        const areas = letters.map((rect) => inScreenshot(rect, one));
        if (lettersShow(one, other, areas, ratios)) inkJudged.add(element);
        else if (inkGroup.length === 1 && moving && !lead.waited) {
          // It's looked at once more, when what's running on it has ended.
          lead.waited = true;
          inkQueue.unshift(lead);
        } else if (inkGroup.length === 1) {
          inkJudged.add(element);
          seen.get(element).inkHidden = unjudgedCover.get(element) ?? noInkReason(element, newPass());
        }
      }
      inkQueue = inkQueue.filter(({ element }) => !inkJudged.has(element));
      return true;
    },

    // How many of the texts inkCandidates() chose are still unjudged, not
    // counting those that no scrolling brings into sight or that are gone.
    inkUnjudged() {
      return inkElements.filter(
        (element) => element[its.isConnected] && !inkJudged.has(element) && !inkOutOfSight.has(element),
      ).length;
    },

    // Takes the orders render.py found in drawnTexts()' texts, each a list of
    // [text, start, end], to be judged by the looks orderPrepare() sets up,
    // with the first lines a rule draws apart from the rest of their text.
    judgeOrders(orders) {
      const pass = newPass();
      const { body } = document;
      const scrolls = pass.viewport.scrollsY && (body === null || pass.box(body).overflowY !== "clip");
      heldStill = !scrolls && !bannerUp(pass);
      if (heldStill) backToPageStart();
      const stretches = orders.map((places) => places.flatMap(([index, start, end]) => wordsBetween(index, start, end)));
      ordersWaiting = [...stretches, ...firstLinesApart(pass)].map((words) => ({
        words,
        ends: { [-1]: words[0], 1: words.at(-1) },
        room: MAX_WORDS_BESIDE,
        hidden: false,
        unjudged: false,
      }));
      ordersSettled = [];
      ordersBeside = new Set();
      ordersAlone = new Set();
      ownWords = new Map();
      inkGlass = [];
      if (ordersWaiting.length > 1) {
        forEachComposed(document.body, (node) => {
          if (node[its.nodeType] === Node.ELEMENT_NODE && pass.style(node).backdropFilter !== "none") inkGlass.push(node);
        });
      }
    },

    // Settles every order whose place on the page says enough, and brings the
    // next that needs its pixels looked at into sight, as inkPrepare() does
    // for text on a picture, with what's asked of render.py the same.
    orderPrepare() {
      inkGroup = [];
      const started = performance.now();
      let pass = newOrderPass();
      let lead = null;
      while (ordersWaiting.length > 0) {
        // render.py counts the time between looks.
        if (performance.now() - started > MAX_SETTLING_MS) return { clip: null };
        lead = nextWord(ordersWaiting[0], pass);
        if (lead !== null) break;
        ordersSettled.push(ordersWaiting.shift());
      }
      if (lead === null) return null;
      // It stays unjudged unless the screenshots settle it.
      lead.why = false;
      const element = ownerOf(drawn[lead.index].node);
      const box = boxHolding(element, pass);
      if (box === null || element[its.style] === undefined) return { clip: null };
      bringWordIntoSight(lead, box);
      if (heldStill) backToPageStart();
      pass = newOrderPass();
      const around = wordsAround(element, lead);
      inkArea = inkClip(around.flatMap(({ boxes }) => boxes));
      if (inkArea === null) return { clip: null };
      const covers = pinnedCovers(element, box, pass, boxesOfWord(lead));
      const modals = pass.modals();
      const together = covers.size > 0 || modals.length > 0 ? [] : ordersInSightWith(element, pass);
      endHitTesting();
      if (together.length > 1) {
        const all = together.flatMap((one) => one.rects);
        const x = Math.floor(Math.min(...all.map((rect) => rect.left)));
        const y = Math.floor(Math.min(...all.map((rect) => rect.top)));
        const right = Math.ceil(Math.max(...all.map((rect) => rect.right)));
        const bottom = Math.ceil(Math.max(...all.map((rect) => rect.bottom)));
        inkArea = { x, y, width: right - x, height: bottom - y };
      }
      // Nobody can scroll above the page, so a word that starts a little above it is judged by the rest.
      const startsAbove = ({ top }) => top < 0 && inkArea.y === 0 && window.scrollY === 0;
      const inArea = (box) =>
        box.left >= inkArea.x &&
        (box.top >= inkArea.y || startsAbove(box)) &&
        box.right <= inkArea.x + inkArea.width &&
        box.bottom <= inkArea.y + inkArea.height;
      const looked = together.length > 1 ? together.map((one) => one.element) : [element];
      inkGroup = looked.map((each) => ({
        element: each,
        gone: false,
        words: (each === element ? around : wordsAround(each, null))
          .filter(({ boxes }) => boxes.every(inArea))
          .map(({ word }) => ({ word, letters: lettersOfWord(word) }))
          .filter(({ word, letters }) => letters.length > 0 && (word === lead || inSightNow(each, letters, pass))),
      }));
      uncover(element, covers, modals);
      keepInkInside(looked);
      return { clip: inkArea };
    },

    // Judges the words being looked at from the screenshots taken before and
    // after inkOff(), as inkCompare() does. Returns whether they could be
    // compared. One that doesn't show in a look its text shared with others
    // is looked at again.
    async orderCompare({ before, after }) {
      const both = await pixelsOfBoth(before, after);
      if (both === null) return false;
      const [one, other] = both;
      const ratios = new Map();
      const pass = newPass();
      for (const { element, words, gone } of inkGroup) {
        if (!gone) continue;
        for (const { word, letters } of words) {
          const areas = letters.map((rect) => inScreenshot(rect, one));
          if (lettersShow(one, other, areas, ratios)) word.why = null;
          else if (inkGroup.length === 1) word.why = whyFromPixels(element, letters, pass);
          else {
            word.why = undefined;
            ordersAlone.add(element);
          }
        }
      }
      return true;
    },

    // Each run of hidden words with an order in it, or cut off with more
    // than a few others: the parts of drawnTexts()' texts it's in, as
    // [text, start, end], the tag of its first, the reasons and whether it's
    // in a shadow root, with how many orders weren't judged, counting one for
    // words cut off that there was no time to find. A run in texts found
    // hidden before has none.
    ordersFound(cuttingMs = MAX_CUTTING_MS) {
      const cut = wordsCutOff(Math.max(cuttingMs, MAX_CUTTING_MS));
      const words = new Set([...ordersBeside, ...(cut ?? [])]);
      for (const order of ordersSettled) {
        if (order.hidden) for (const word of order.words) words.add(word);
      }
      const runs = [];
      let last = null;
      for (const word of [...words].sort((one, other) => one.index - other.index || one.at - other.at)) {
        if (last === null || besideWord(last, 1) !== word) runs.push([]);
        runs.at(-1).push(word);
        last = word;
      }
      const hidden = [];
      for (const run of runs) {
        const reasons = [...new Set(run.map(({ why }) => why))].filter((why) => typeof why === "string" && why !== "");
        if (reasons.length === 0) continue;
        const parts = [];
        for (const { index, start, end } of run) {
          if (drawn[index].seen === "0") continue;
          if (parts.at(-1)?.[0] === index) parts.at(-1)[2] = end;
          else parts.push([index, start, end]);
        }
        const owners = parts.map(([index]) => ownerOf(drawn[index].node));
        const shadow = owners.some((owner) => owner[its.getRootNode]() instanceof ShadowRoot || shadowOwned.has(owner));
        hidden.push({ parts, tag: owners[0][its.localName], reasons, shadow });
      }
      const unjudged = ordersWaiting.length + ordersSettled.filter((order) => order.unjudged).length + (cut === null ? 1 : 0);
      return { hidden, unjudged };
    },

    // The next look at words the visible-only mode has to prove, as
    // orderPrepare() does for orders, or null when every word has been tried.
    proofPrepare() {
      inkGroup = [];
      proofWords ??= wordsToProve();
      const started = performance.now();
      if (proofGroups.length > 0) return setUpLook(proofGroups.shift());
      const step = window.innerHeight * PROOF_STEP;
      while (proofScreen !== null) {
        if (performance.now() - started > MAX_SETTLING_MS) return { clip: null };
        const top = proofScreen * step;
        const last = heldStill || top >= document.scrollingElement.scrollHeight - window.innerHeight;
        if (heldStill) backToPageStart();
        else window.scrollTo({ top, left: 0, behavior: "instant" });
        proofScreen = last ? null : proofScreen + 1;
        const pass = newOrderPass();
        proofGroups = looksFor(unprovenOnScreen(pass), pass);
        if (proofGroups.length > 0) return setUpLook(proofGroups.shift());
      }
      for (; proofNext < proofWords.length; proofNext += 1) {
        if (performance.now() - started > MAX_SETTLING_MS) return { clip: null };
        const word = proofWords[proofNext];
        if (word.proven !== undefined) continue;
        word.proven = false;
        const pass = newOrderPass();
        const owner = ownerOf(drawn[word.index].node);
        const box = owner === null ? null : boxHolding(owner, pass);
        if (box === null || typeof whyFromPlace(word, pass) === "string") continue;
        bringWordIntoSight(word, box);
        if (heldStill) backToPageStart();
        word.proven = undefined;
        const now = newOrderPass();
        const words = unprovenOnScreen(now).get(owner) ?? [];
        word.proven = false;
        // The rest of its text isn't tried again once it's been looked at in the middle of the screen.
        for (const each of words) each.word.proven = false;
        if (words.length > 0) return setUpLook([{ element: owner, words }]);
      }
      return null;
    },

    // Settles the words looked at that their pixels prove. Returns whether
    // the screenshots could be compared.
    async proofCompare({ before, after }) {
      const both = await pixelsOfBoth(before, after);
      if (both === null) return false;
      const [one, other] = both;
      const ratios = new Map();
      for (const { words, gone } of inkGroup) {
        if (!gone) continue;
        for (const { word, letters } of words) {
          const { node, data } = drawn[word.index];
          if (!node[its.isConnected] || node.data !== data) continue;
          const shown = letters.filter(
            (rect) => rect.tall >= MIN_PROVEN_PX && inkShows(one, other, inScreenshot(rect, one), ratios),
          ).length;
          if (shown > 0 && shown >= letters.length * MIN_LETTERS_PROVEN) word.proven = true;
        }
      }
      return true;
    },

    // The page with only its proven words, how many words that showed as far
    // as the other checks could tell are left out of it, and how many of
    // those there was no time to try.
    provenPage() {
      const words = (proofWords ?? wordsToProve()).filter(
        ({ index, start }) => start === 0 || /\s/.test(drawn[index].data[start - 1]),
      );
      return {
        html: provenPage(),
        left_out: words.filter(({ proven }) => proven !== true).length,
        untried: words.filter(({ proven }) => proven === undefined).length,
      };
    },

    async finish() {
      scanner.recheck();
      await watchAgain();
      // From here the final check covers what the watch would see.
      stopWatching();
      checkUnseen(true);
      stopLooking();
      const pass = newPass();
      const elements = collectTextElements();
      const counts = {
        text_elements: elements.length,
        visible_at_load: 0,
        revealed_on_scroll: 0,
        appeared_after_load: 0,
        hidden: 0,
      };
      const bucketOf = new Map();
      for (const element of elements) {
        const ended = outcome(seen.get(element));
        let bucket;
        if (ended === "visible at load") {
          bucket = "visible";
          counts.visible_at_load += 1;
        } else if (ended === "revealed") {
          bucket = "revealed";
          counts.revealed_on_scroll += 1;
        } else if (ended === "appeared") {
          bucket = "visible";
          counts.appeared_after_load += 1;
        } else {
          bucket = "hidden";
          counts.hidden += 1;
        }
        bucketOf.set(element, bucket);
      }

      // Text overlayCheck() found under something pinned wherever the page
      // scrolls it, unless the final check saw it clear.
      const overlaid = new Set(
        elements.filter((element) => seen.get(element).overlay === true && seenOnlyPinned(seen.get(element))),
      );

      // Tally each ancestor's text elements by bucket, and those overlaid, so
      // a run of hidden, revealed or overlaid text is reported once, on the
      // outermost element it fills.
      const tallies = new Map();
      for (const element of elements) {
        const bucket = bucketOf.get(element);
        for (let node = element; node !== null && node !== document.documentElement; node = node[its.parentElement]) {
          let tally = tallies.get(node);
          if (tally === undefined) {
            tally = { total: 0, visible: 0, revealed: 0, hidden: 0, overlaid: 0 };
            tallies.set(node, tally);
          }
          tally.total += 1;
          tally[bucket] += 1;
          if (overlaid.has(element)) tally.overlaid += 1;
        }
      }
      // The outermost element below the body that element's text fills
      // with text counted in key.
      const unitRoot = (element, key) => {
        let root = element;
        for (
          let parent = element[its.parentElement];
          parent !== null && parent !== document.body && parent !== document.documentElement;
          parent = parent[its.parentElement]
        ) {
          const tally = tallies.get(parent);
          if (tally[key] !== tally.total) break;
          root = parent;
        }
        return root;
      };
      const inShadow = (element) => element[its.getRootNode]() instanceof ShadowRoot || shadowOwned.has(element);

      const units = new Map();
      const rootOf = new Map();
      for (const element of elements) {
        const bucket = bucketOf.get(element);
        if (bucket === "visible") continue;
        const root = unitRoot(element, bucket);
        rootOf.set(element, root);
        let unit = units.get(root);
        if (unit === undefined) {
          unit = { bucket, reasons: [], shadow: false };
          units.set(root, unit);
        }
        if (inShadow(element)) unit.shadow = true;
        if (bucket === "hidden") {
          const reasons = inspect(element, pass, false);
          if (seen.get(element).covered) reasons.push(COVERED_REASON);
          if (seen.get(element).flashed || seen.get(element).timing === BRIEF) reasons.push(FLASH_REASON);
          const ink = seen.get(element).inkHidden;
          if (ink !== null && !reasons.includes(ink)) reasons.push(ink);
          if (reasons.length === 0) reasons.push(seen.get(element).away ? AWAY_REASON : LATE_REASON);
          for (const reason of reasons) {
            if (!unit.reasons.includes(reason)) unit.reasons.push(reason);
          }
        }
      }

      const hidden_units = [];
      const revealed_units = [];
      hiddenRootElements = [];
      for (const [root, unit] of units) {
        const item = { tag: root[its.localName], text: textOf(root, rootOf), shadow: unit.shadow };
        if (unit.bucket === "hidden") {
          hidden_units.push({ ...item, reasons: unit.reasons });
          hiddenRootElements.push(root);
        } else revealed_units.push(item);
      }

      const overlayUnits = new Map();
      const overlayRootOf = new Map();
      for (const element of overlaid) {
        const root = unitRoot(element, "overlaid");
        overlayRootOf.set(element, root);
        const shadow = overlayUnits.get(root) === true || inShadow(element);
        overlayUnits.set(root, shadow);
      }
      const overlay_units = Array.from(overlayUnits, ([root, shadow]) => ({
        tag: root[its.localName],
        text: textOf(root, overlayRootOf),
        shadow,
      }));
      // Images loaded over http(s) are requests a remote run's blocking should have refused.
      const fetched_images = Array.from(document.images).filter((image) =>
        /^https?:/i.test(image.currentSrc || image.src),
      ).length;
      const viewport = [window.innerWidth, window.innerHeight];
      const unsettled = elements.filter((element) => !inkJudged.has(element));
      const unjudged_cover = unsettled.filter((element) => unjudgedCover.has(element)).length;
      // Text that may be covered is counted once, as that.
      const unjudged_contrast = unsettled.filter((element) => unjudged.has(element) && !unjudgedCover.has(element)).length;
      // Text the looks couldn't settle: it counts as visible, and the notes
      // count it, apart when it was the time for looking that ran out.
      const shown = elements.filter((element) => bucketOf.get(element) !== "hidden");
      const leftOver = shown.filter((element) => glimpsed.has(element)).length;
      const outOfTime = flashSpent >= flashBudget;
      const untimed =
        shown.filter((element) => seen.get(element).timing === UNTIMED && !glimpsed.has(element)).length +
        (outOfTime ? 0 : leftOver);
      return {
        ...counts,
        viewport,
        fetched_images,
        untimed,
        flashes_unjudged: outOfTime ? leftOver : 0,
        unjudged_contrast,
        unjudged_cover,
        hidden_units,
        revealed_units,
        overlay_units,
      };
    },

    hiddenRoots() {
      return hiddenRootElements.slice();
    },
  };

  // Each call puts back what its hit tests changed before it returns, and
  // one that waits on the page before each wait and at its end.
  for (const [name, method] of Object.entries(scanner)) {
    scanner[name] = (...args) => {
      try {
        const result = method.apply(scanner, args);
        return result instanceof Promise ? result.finally(endHitTesting) : result;
      } finally {
        endHitTesting();
      }
    };
  }

  globalThis.loupeScanner = scanner;
  return true;
})();
