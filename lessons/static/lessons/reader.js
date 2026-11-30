// Transcript reader: highlight modes, pinyin, and the word side panel.
(() => {
  const transcript = document.getElementById("transcript");
  const panel = document.getElementById("word-panel");
  const dataElement = document.getElementById("panel-words");
  if (!transcript || !panel || !dataElement) return;
  const words = JSON.parse(dataElement.textContent);

  const store = {
    get(key) { try { return localStorage.getItem(key); } catch { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch { /* storage unavailable */ } },
  };

  // Highlight mode
  const modeGroup = document.getElementById("highlight-mode");
  function setMode(mode) {
    transcript.dataset.highlight = mode;
    modeGroup.querySelectorAll("button").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.value === mode));
    });
    store.set("reader-highlight", mode);
  }
  modeGroup.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-value]");
    if (button) setMode(button.dataset.value);
  });
  const savedMode = store.get("reader-highlight");
  if (["lesson", "all", "off"].includes(savedMode)) setMode(savedMode);

  // Pinyin
  const pinyin = document.getElementById("show-pinyin");
  pinyin.checked = store.get("reader-pinyin") === "1";
  transcript.classList.toggle("show-pinyin", pinyin.checked);
  pinyin.addEventListener("change", () => {
    transcript.classList.toggle("show-pinyin", pinyin.checked);
    store.set("reader-pinyin", pinyin.checked ? "1" : "0");
  });

  // Pronunciation with the browser's voice
  function speak(text) {
    if (!("speechSynthesis" in window)) return;
    speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = "zh-TW";
    const voice = speechSynthesis.getVoices().find((v) => v.lang === "zh-TW") ||
      speechSynthesis.getVoices().find((v) => v.lang.startsWith("zh"));
    if (voice) utterance.voice = voice;
    speechSynthesis.speak(utterance);
  }

  function el(tag, props = {}, children = []) {
    const node = document.createElement(tag);
    Object.entries(props).forEach(([key, value]) => {
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value);
    });
    children.forEach((child) => child && node.append(child));
    return node;
  }

  let occurrences = [];
  let position = 0;

  function select(wordId, target) {
    const word = words[wordId];
    if (!word) return;
    transcript.querySelectorAll(".tw.sel, .tw.same").forEach((node) => node.classList.remove("sel", "same"));
    occurrences = [...transcript.querySelectorAll(`.tw[data-word="${wordId}"]`)];
    occurrences.forEach((node) => node.classList.add("same"));
    position = Math.max(0, occurrences.indexOf(target));
    const current = occurrences[position];
    if (current) current.classList.replace("same", "sel");
    render(wordId, word, target);
  }

  function move(step) {
    if (!occurrences.length) return;
    occurrences[position].classList.replace("sel", "same");
    position = (position + step + occurrences.length) % occurrences.length;
    const current = occurrences[position];
    current.classList.replace("same", "sel");
    current.scrollIntoView({ block: "center", behavior: "smooth" });
    panel.querySelector("[data-position]").textContent = `${position + 1} / ${occurrences.length}`;
  }

  function section(title, children) {
    return el("div", { style: "display:flex;flex-direction:column;gap:6px;margin-top:6px" }, [
      el("p", { class: "eyebrow", style: "margin:0", text: title }), ...children,
    ]);
  }

  function render(wordId, word, target) {
    const alternatives = (target?.dataset.alt || "").split(",").filter((id) => words[id]);
    const playIcon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    playIcon.setAttribute("viewBox", "0 0 24 24");
    playIcon.setAttribute("aria-hidden", "true");
    playIcon.innerHTML = '<path d="M11 5 6 9H2v6h4l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14"/>';

    const parts = [
      el("div", { class: "word-head" }, [
        el("div", {}, [
          el("div", { class: "zh", lang: "zh-Hant", text: word.traditional }),
          word.simplified !== word.traditional ? el("div", { class: "small muted", lang: "zh-Hans", text: `Simplified ${word.simplified}` }) : null,
          el("div", { style: "font-size:18px;font-weight:600;margin-top:4px", text: word.pinyin }),
          el("div", { text: word.english }),
        ]),
        el("button", { type: "button", class: "round", "aria-label": `Play ${word.traditional}`, onclick: () => speak(word.traditional) }, [playIcon]),
      ]),
      el("div", { class: "chips" }, [
        ...word.skills.map((skill) => el("span", { class: `pill pill-${skill.key}`, text: `${skill.label} · ${skill.state.toLowerCase()}` })),
        el("span", { class: "pill pill-none", text: word.inLesson ? "Lesson word" : "From another lesson" }),
      ]),
    ];
    if (occurrences.length) {
      parts.push(el("div", { class: "occurrences" }, [
        el("span", { text: `${occurrences.length} time${occurrences.length === 1 ? "" : "s"} in this text` }),
        el("span", {}, [
          el("button", { type: "button", "aria-label": "Previous occurrence", text: "‹", onclick: () => move(-1) }),
          el("strong", { "data-position": "", text: `${position + 1} / ${occurrences.length}` }),
          el("button", { type: "button", "aria-label": "Next occurrence", text: "›", onclick: () => move(1) }),
        ]),
      ]));
    }
    if (alternatives.length) {
      parts.push(section("Could also be", alternatives.map((id) => el("button", {
        type: "button", class: "link-button", style: "justify-content:flex-start",
        text: `${words[id].traditional} · ${words[id].pinyin} · ${words[id].english}`,
        onclick: () => render(id, words[id], null),
      }))));
    }
    if (word.examples.length) {
      parts.push(section("In your other texts", word.examples.map((example) => el("a", { class: "example-link", href: example.url }, [
        el("span", { class: "zh", lang: "zh", text: example.text }),
        el("span", { class: "small", text: example.source }),
      ]))));
    }
    if (word.related.length) {
      parts.push(section(`Words with ${[...word.traditional].join(" ")}`, word.related.map((related) => el("a", { class: "example-link", href: related.url }, [
        el("span", { class: "zh", lang: "zh-Hant", style: "display:inline;font-size:17px", text: related.traditional }),
        el("span", { class: "small", text: `  ${related.pinyin} · ${related.english}` }),
      ]))));
    }
    parts.push(el("a", { class: "btn btn-ghost", href: word.url, style: "justify-content:center;margin-top:8px", text: "Open word page →" }));
    panel.replaceChildren(...parts);
  }

  transcript.addEventListener("wordlookup", (event) => {
    const { id, target } = event.detail;
    if (!words[id]) return;
    event.preventDefault();
    select(id, target?.closest(".tw"));
  });
  transcript.addEventListener("keydown", (event) => {
    const node = event.target.closest(".tw");
    if (node && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      select(node.dataset.word, node);
    }
  });
})();
