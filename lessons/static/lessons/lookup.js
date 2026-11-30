// Delegated events also cover streamed chat and other dynamically inserted text.
(() => {
  const main = document.querySelector("main[data-lookup-url]");
  if (!main) return;
  const panel = document.getElementById("lookup-panel");
  const result = document.getElementById("lookup-result");
  const selectionButton = document.getElementById("lookup-selection");
  const han = /\p{Script=Han}/u;
  const excluded = "a, button, input, textarea, select, [contenteditable]:not([contenteditable=false]), script, style, rt, [data-no-lookup]";
  let controller, previousFocus, chosenText = "";

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function close() {
    controller?.abort();
    panel.hidden = true;
    CSS.highlights?.delete("word-lookup");
    previousFocus?.focus({ preventScroll: true });
  }
  document.getElementById("lookup-close").addEventListener("click", close);
  document.addEventListener("keydown", (event) => {
    // Review's grading shortcuts must not run while reading a definition.
    if (!panel.hidden) event.stopPropagation();
    if (event.key === "Escape" && !panel.hidden) { event.preventDefault(); close(); }
    if (event.altKey && event.key.toLowerCase() === "l" && chosenText) {
      event.preventDefault();
      lookup({ text: chosenText, exact: "1" });
    }
  }, true);

  function sourceLink(entry, text) {
    const link = element("a", text);
    link.href = entry.url || "https://www.mdbg.net/chinese/dictionary?page=worddict&wdrst=0&wdqb=" + encodeURIComponent(entry.traditional);
    if (!entry.url) { link.target = "_blank"; link.rel = "noopener"; }
    return link;
  }
  function render(data) {
    result.replaceChildren();
    if (!data.entries.length) {
      result.append(element("h2", data.text, "zh"), element("p", data.available
        ? "No dictionary entry found. Try selecting a shorter word."
        : "The local dictionary is unavailable. Your saved words are still searchable."));
      return;
    }
    data.entries.forEach((entry) => {
      const section = element("section", "", "lookup-entry");
      const title = element("h2", entry.traditional, "zh");
      title.lang = "zh-Hant";
      section.append(title, element("p", entry.pinyin, "lookup-reading"));
      if (entry.taiwan_reading) section.append(element("span", "Taiwan pronunciation", "pill pill-none"));
      const meanings = element("ol");
      entry.definitions.forEach((definition) => meanings.append(element("li", definition)));
      section.append(meanings);
      if (entry.skills?.length) {
        const chips = element("div", "", "chips");
        entry.skills.forEach((skill) => chips.append(element("span", `${skill.label} · ${skill.state}`, "pill pill-none")));
        section.append(chips);
      }
      section.append(sourceLink(entry, entry.id ? "Your vocabulary · Open word page →" : "CC-CEDICT · View source ↗"));
      result.append(section);
    });
    if (data.entries.some((entry) => !entry.id)) {
      const credit = element("p", "Dictionary: CC-CEDICT contributors, published by MDBG. ", "small muted");
      const license = element("a", "CC BY-SA 4.0");
      license.href = "https://creativecommons.org/licenses/by-sa/4.0/";
      license.target = "_blank"; license.rel = "noopener";
      credit.append(license);
      result.append(credit);
    }
  }

  async function lookup(params, target, context) {
    controller?.abort();
    CSS.highlights?.delete("word-lookup");
    controller = new AbortController();
    const active = controller;
    const url = new URL(main.dataset.lookupUrl, location.href);
    Object.entries(params).forEach(([key, value]) => url.searchParams.set(key, value));
    url.searchParams.set("lesson", main.dataset.lookupLesson);
    if (panel.hidden) previousFocus = document.activeElement;
    panel.hidden = false;
    selectionButton.hidden = true;
    result.replaceChildren(element("p", "Looking up…"));
    try {
      const response = await fetch(url, { signal: active.signal });
      if (!response.ok) throw new Error("Lookup failed");
      const data = await response.json();
      if (active.signal.aborted) return;
      // Retain the reader's examples, related words and occurrence navigation.
      const transcript = target?.closest("#transcript");
      if (transcript && data.entries.length === 1 && data.entries[0].id) {
        const event = new CustomEvent("wordlookup", { cancelable: true, detail: { id: data.entries[0].id, target } });
        if (!transcript.dispatchEvent(event)) { panel.hidden = true; return; }
      }
      render(data);
      if (context && data.entries.length && CSS.highlights && window.Highlight) {
        const start = context.positions[context.start + data.start];
        const end = context.positions[context.start + data.end - 1];
        if (start && end) {
          const range = new Range();
          range.setStart(start.node, start.offset);
          range.setEnd(end.node, end.offset + end.size);
          CSS.highlights.set("word-lookup", new Highlight(range));
        }
      }
      panel.focus({ preventScroll: true });
    } catch (error) {
      if (error.name !== "AbortError") result.replaceChildren(element("p", "Couldn’t load the definition. Click the word to try again."));
    }
  }

  function selectedText() {
    const selection = window.getSelection();
    const parent = selection?.anchorNode?.parentElement;
    if (!parent || parent.closest(excluded) || !(main.contains(parent) || panel.contains(parent))) return "";
    const text = selection.toString().trim();
    return text.length <= 240 && han.test(text) ? text : "";
  }
  document.addEventListener("selectionchange", () => {
    chosenText = selectedText();
    selectionButton.hidden = !chosenText;
  });
  selectionButton.addEventListener("pointerdown", (event) => event.preventDefault());
  selectionButton.addEventListener("click", () => { if (chosenText) lookup({ text: chosenText, exact: "1" }); });

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (target.closest(excluded) || !(main.contains(target) || result.contains(target))) return;
    if (window.getSelection()?.toString().trim()) return; // Selection uses the explicit lookup button.
    const caret = document.caretPositionFromPoint?.(event.clientX, event.clientY);
    const range = !caret && document.caretRangeFromPoint?.(event.clientX, event.clientY);
    const node = caret?.offsetNode || range?.startContainer;
    let offset = caret?.offset ?? range?.startOffset;
    if (!node || node.nodeType !== Node.TEXT_NODE || node.parentElement.closest(excluded)) return;
    // A caret is an insertion point: on the right half of a glyph it points
    // after that glyph. Check both neighbors to identify the actual hit.
    const before = Array.from(node.textContent.slice(0, offset)).at(-1);
    const candidates = [offset, offset - (before?.length || 0)];
    offset = candidates.find((index) => {
      if (index < 0 || index >= node.length) return false;
      const glyph = new Range();
      glyph.setStart(node, index);
      glyph.setEnd(node, index + String.fromCodePoint(node.textContent.codePointAt(index)).length);
      return [...glyph.getClientRects()].some((rect) => event.clientX >= rect.left && event.clientX <= rect.right && event.clientY >= rect.top && event.clientY <= rect.bottom);
    });
    if (offset === undefined) return;
    // Gather surrounding text across highlighted spans, excluding ruby pinyin.
    const block = node.parentElement.closest("p, li, td, th, h1, h2, h3, h4, article, section, div") || node.parentElement;
    const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT, {
      acceptNode(text) { return text.parentElement.closest("rt, script, style, [hidden]") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT; },
    });
    const characters = [], positions = [];
    let current, clicked = -1;
    while ((current = walker.nextNode())) {
      let utf16 = 0;
      for (const character of current.textContent) {
        if (current === node && utf16 <= offset && offset < utf16 + character.length) clicked = characters.length;
        characters.push(character);
        positions.push({ node: current, offset: utf16, size: character.length });
        utf16 += character.length;
      }
    }
    if (clicked < 0 || !han.test(characters[clicked])) return;
    const start = Math.max(0, clicked - 49);
    CSS.highlights?.delete("word-lookup");
    lookup({ text: characters.slice(start, clicked + 51).join(""), offset: clicked - start }, target, { positions, start });
  });
})();
