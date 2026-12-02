// Lesson video player: a YouTube embed with the lesson's timed transcript as
// subtitles. Words show their meaning on hover; clicking one opens the shared
// dictionary panel (lookup.js). Lines are matched to the video by their start
// times plus the viewer's sync offset.
(() => {
  const root = document.getElementById("player");
  const dataElement = document.getElementById("player-data");
  if (!root || !dataElement) return;
  const { lines, glossary } = JSON.parse(dataElement.textContent);
  const $ = (id) => document.getElementById(id);
  const stage = $("player-stage"), band = $("subtitle-band"), subtitle = $("subtitle"), subtitleEnglish = $("subtitle-en");
  const tip = $("word-tip"), list = $("player-transcript"), status = $("player-status");
  const playButton = $("play");

  const store = {
    get(key) { try { return localStorage.getItem(key); } catch { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch { /* storage unavailable */ } },
  };
  const offsetKey = `player-offset-${root.dataset.lesson}`;
  let offset = Number(store.get(offsetKey)) || 0; // seconds; positive shows subtitles later

  let player = null, ready = false, playing = false;
  let shown = -2;          // index of the line on screen (-1: none)
  let position = -1;       // last line started, kept through pauses between lines
  let pausedAfter = -1;    // line we already paused after ("pause after each line")
  let pinned = -1;         // line just jumped to, kept on screen until playback reaches it
  let held = -1;           // line we paused after, kept on screen until playback resumes
  let revealed = -1;       // line whose English was asked for (E or "Show English")
  let hoverPaused = false;

  const clock = (seconds) => {
    const s = Math.max(0, Math.floor(seconds));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    return (h ? `${h}:${String(m).padStart(2, "0")}` : String(m).padStart(2, "0")) + `:${String(r).padStart(2, "0")}`;
  };
  const start = (i) => lines[i].s + offset;
  const end = (i) => lines[i].e + offset;

  // --- Rendering -------------------------------------------------------------
  function tokens(line) {
    const fragment = document.createDocumentFragment();
    line.k.forEach((token) => {
      if (!token.g) { fragment.append(token.x); return; }
      const ruby = document.createElement("ruby");
      ruby.className = token.c || "";
      ruby.dataset.g = token.g;
      ruby.append(token.x);
      const rt = document.createElement("rt");
      rt.textContent = glossary[token.g]?.p || "";
      ruby.append(rt);
      fragment.append(ruby);
    });
    return fragment;
  }

  const rows = lines.map((line, i) => {
    const row = document.createElement("div");
    row.className = "pline";
    row.dataset.i = i;
    const time = document.createElement("button");
    time.type = "button";
    time.className = "ptime";
    time.textContent = line.time;
    time.setAttribute("aria-label", `Play from ${line.time}`);
    time.addEventListener("click", () => seekLine(i, true));
    const text = document.createElement("span");
    text.className = "ptext";
    text.append(tokens(line));
    if (line.en) {
      const english = document.createElement("span");
      english.className = "pen";
      english.lang = "en";
      english.textContent = line.en;
      text.append(english);
    }
    row.append(time, text);
    return row;
  });
  list.append(...rows);

  function show(i) {
    if (i === shown) return;
    shown = i;
    subtitle.replaceChildren(i >= 0 ? tokens(lines[i]) : "");
    subtitleEnglish.textContent = i >= 0 ? lines[i].en || "" : "";
    root.classList.toggle("has-en", i >= 0 && Boolean(lines[i].en));
    if (i >= 0 && i !== revealed) revealed = -1;  // a new line starts hidden again
    applyReveal();
    subtitle.dataset.line = i >= 0 ? lines[i].n : "";
    tip.hidden = true;
  }

  function mark(i) {
    if (i === position) return;
    rows[position]?.classList.remove("current");
    position = i;
    const row = rows[i];
    if (!row) return;
    row.classList.add("current");
    // Scroll only the transcript box, keeping the current line in its upper third.
    const top = row.offsetTop - list.clientHeight / 3; // the box is the rows' offset parent
    list.scrollTo({ top, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }

  // The last line whose start has passed (binary search over sorted starts).
  function lineAt(t) {
    let low = 0, high = lines.length - 1, found = -1;
    while (low <= high) {
      const mid = (low + high) >> 1;
      if (start(mid) <= t) { found = mid; low = mid + 1; } else high = mid - 1;
    }
    return found;
  }

  function tick() {
    if (!ready) return;
    const t = player.getCurrentTime();
    let i = lineAt(t);
    // A jump lands 0.1 s before the line (or wherever YouTube's seek ends up);
    // keep showing the chosen line until playback is inside or past it.
    if (pinned >= 0) {
      if (i >= pinned || t < start(pinned) - 2) pinned = -1;
      else i = pinned;
    }
    if (held >= 0) {
      if (playing) held = -1;
      else i = held;
    }
    const active = i >= 0 && (t < end(i) || i === pinned || i === held);
    // Pause once playback leaves the line it was on. Checked against the line
    // we were in, not the one at `t`: a line usually ends exactly where the next
    // begins, so by the next tick `t` already belongs to the following line.
    const last = position;
    if ($("pause-each").checked && playing && last >= 0 && pausedAfter !== last &&
        t >= end(last) - 0.05 && t < end(last) + 1.5) {
      pausedAfter = last;
      held = last;   // YouTube stops a moment late; keep the finished line readable
      playing = false; // don't wait for YouTube's state event, or the next tick clears `held`
      player.pauseVideo();
      return;
    }
    if (i >= 0) mark(i);
    show(active ? i : -1);
    root.classList.toggle("is-paused", !playing);
    status.textContent = `${clock(t)} / ${clock(player.getDuration() || 0)}` +
      (i >= 0 ? ` · line ${lines[i].n} of ${lines.at(-1).n}` : "");
    root.dataset.time = t.toFixed(2);   // read by tests; harmless otherwise
    root.dataset.shown = active ? lines[i].n : "";
  }

  // --- Controls ----------------------------------------------------------------
  function seekLine(i, play) {
    if (!ready || i < 0 || i >= lines.length) return;
    // We start 0.1 s early, inside the previous line; don't pause when it "ends".
    pausedAfter = i - 1;
    pinned = i;
    held = -1;
    player.seekTo(Math.max(0, start(i) - 0.1), true);
    mark(i);
    show(i);
    if (play) player.playVideo();
  }
  function togglePlay() {
    if (!ready) return;
    if (playing) player.pauseVideo();
    else { pausedAfter = position >= 0 && player.getCurrentTime() >= end(position) - 0.05 ? position : -1; player.playVideo(); }
  }
  function previousLine() {
    const t = ready ? player.getCurrentTime() : 0;
    const i = lineAt(t);
    // Within the first second of a line, go to the one before; otherwise restart it.
    seekLine(i >= 0 && t - start(i) > 1 ? i : i - 1, playing);
  }
  const nextLine = () => seekLine(lineAt(ready ? player.getCurrentTime() : 0) + 1, playing);
  const repeatLine = () => seekLine(Math.max(0, position), true);

  playButton.addEventListener("click", togglePlay);
  $("prev-line").addEventListener("click", previousLine);
  $("next-line").addEventListener("click", nextLine);
  $("repeat-line").addEventListener("click", repeatLine);
  $("speed").addEventListener("change", (event) => ready && player.setPlaybackRate(Number(event.target.value)));

  const pinyin = $("sub-pinyin");
  pinyin.checked = store.get("player-pinyin") === "1";
  const applyPinyin = () => root.classList.toggle("show-pinyin", pinyin.checked);
  pinyin.addEventListener("change", () => { applyPinyin(); store.set("player-pinyin", pinyin.checked ? "1" : "0"); });
  applyPinyin();

  ["pause-each", "pause-hover"].forEach((id) => {
    const box = $(id), saved = store.get(`player-${id}`);
    if (saved !== null) box.checked = saved === "1";
    box.addEventListener("change", () => store.set(`player-${id}`, box.checked ? "1" : "0"));
  });

  // English for the whole line: off, on request (E or the button), while paused, or always.
  const english = $("english");
  const modes = ["off", "ask", "paused", "always"];
  function setEnglish(mode) {
    root.dataset.english = english ? mode : "off";
    if (english) { english.value = mode; store.set("player-english", mode); }
  }
  if (english) {
    english.addEventListener("change", () => setEnglish(english.value));
    setEnglish(modes.includes(store.get("player-english")) ? store.get("player-english") : "ask");
  }
  function applyReveal() {
    const on = revealed >= 0 && (revealed === shown || (shown < 0 && revealed === position));
    root.classList.toggle("revealed", on);
    const button = $("show-english");
    if (button) button.textContent = on ? "Hide English" : "Show English";
  }
  // Reveal (or hide) the English of the line on screen, or of the last line in a pause between lines.
  function toggleEnglish() {
    if (!english) return;
    const target = shown >= 0 ? shown : position;
    if (target < 0 || !lines[target].en) return;
    revealed = revealed === target ? -1 : target;
    applyReveal();
  }
  $("show-english")?.addEventListener("click", toggleEnglish);
  $("reveal-en").addEventListener("click", toggleEnglish);

  band.dataset.position = store.get("player-subtitle-position") === "top" ? "top" : "bottom";
  $("sub-position").addEventListener("click", () => {
    band.dataset.position = band.dataset.position === "top" ? "bottom" : "top";
    store.set("player-subtitle-position", band.dataset.position);
  });

  function showOffset() { $("sync-value").textContent = `${offset > 0 ? "+" : ""}${offset.toFixed(1)} s`; }
  function shiftOffset(step) {
    offset = Math.round((offset + step) * 10) / 10;
    store.set(offsetKey, String(offset));
    showOffset();
    shown = -2;
    tick();
  }
  $("sync-earlier").addEventListener("click", () => shiftOffset(-0.2));
  $("sync-later").addEventListener("click", () => shiftOffset(0.2));
  showOffset();

  function toggleFullscreen() {
    if (document.fullscreenElement) document.exitFullscreen?.();
    else stage.requestFullscreen?.().catch(() => { status.textContent = "Full screen isn’t available here."; });
  }
  $("fullscreen").addEventListener("click", toggleFullscreen);

  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
    // Text fields keep their keys; checkboxes and buttons don't (Space plays).
    if (event.target.closest("select, textarea, [contenteditable], input:not([type=checkbox]):not([type=radio])")) return;
    const actions = { " ": togglePlay, k: togglePlay, ArrowLeft: previousLine, ArrowRight: nextLine, r: repeatLine, f: toggleFullscreen, e: toggleEnglish, ArrowDown: toggleEnglish };
    const action = actions[event.key] || actions[event.key.toLowerCase?.()];
    if (!action) return;
    event.preventDefault();
    action();
  });

  // --- Hover meanings ------------------------------------------------------------
  function showTip(node) {
    const entry = glossary[node.dataset.g];
    if (!entry) return;
    tip.replaceChildren();
    const head = document.createElement("div");
    const word = document.createElement("span");
    word.className = "tip-word";
    word.lang = "zh-Hant";
    word.textContent = entry.t;
    const reading = document.createElement("span");
    reading.className = "tip-pinyin";
    reading.textContent = entry.p;
    head.append(word, reading);
    const meaning = document.createElement("div");
    meaning.textContent = entry.e;
    tip.append(head, meaning);
    if (entry.s) {
      const state = document.createElement("div");
      state.className = "tip-state";
      state.textContent = `Your word · ${entry.s}`;
      tip.append(state);
    }
    tip.hidden = false;
    const box = node.getBoundingClientRect(), width = tip.offsetWidth, height = tip.offsetHeight;
    const left = Math.min(Math.max(8, box.left + box.width / 2 - width / 2), innerWidth - width - 8);
    const above = box.top - height - 10;
    tip.style.left = `${left}px`;
    tip.style.top = `${above > 8 ? above : box.bottom + 10}px`;
  }
  [subtitle, list].forEach((area) => {
    area.addEventListener("pointerover", (event) => {
      const node = event.target.closest("[data-g]");
      if (node) showTip(node); else tip.hidden = true;
    });
    area.addEventListener("pointerleave", () => { tip.hidden = true; });
  });
  // Checked on every move, not just on entering: playback may start (or the
  // line change) while the pointer is already resting on the subtitle.
  subtitle.addEventListener("pointermove", () => {
    if (ready && playing && !hoverPaused && $("pause-hover").checked) { hoverPaused = true; player.pauseVideo(); }
  });
  subtitle.addEventListener("pointerleave", () => {
    const lookupOpen = document.getElementById("lookup-panel") && !document.getElementById("lookup-panel").hidden;
    if (hoverPaused && !lookupOpen && ready) player.playVideo();
    hoverPaused = false;
  });

  // --- YouTube -------------------------------------------------------------------
  const params = new URLSearchParams(location.search);
  const startAt = Number(params.get("t"));

  window.onYouTubeIframeAPIReady = () => {
    // Build the iframe ourselves so it sends a referrer: YouTube refuses
    // embeds without one, and Django's default policy omits it cross-origin.
    const iframe = document.createElement("iframe");
    const query = new URLSearchParams({
      enablejsapi: "1", fs: "0", rel: "0", playsinline: "1", iv_load_policy: "3", cc_load_policy: "0",
      origin: location.origin,
    });
    iframe.src = `https://www.youtube.com/embed/${root.dataset.video}?${query}`;
    iframe.id = "player-video";
    iframe.title = "Lesson video";
    iframe.allow = "autoplay; encrypted-media; picture-in-picture";
    iframe.referrerPolicy = "strict-origin-when-cross-origin";
    $("player-video").replaceWith(iframe);
    // Clicking the video (YouTube's own play button, for example) moves keyboard
    // focus into YouTube's frame, where this page can't see key presses. Take
    // focus back right after; the click itself still reaches YouTube.
    window.addEventListener("blur", () => {
      setTimeout(() => {
        if (document.activeElement === iframe) stage.focus({ preventScroll: true });
      }, 0);
    });
    player = new YT.Player(iframe, {
      events: {
        onReady: () => {
          ready = true;
          status.textContent = "Ready.";
          if (startAt > 0) seekLine(Math.max(0, lineAt(startAt + offset)), true);
          setInterval(tick, 100);
          tick();
        },
        onStateChange: (event) => {
          playing = event.data === YT.PlayerState.PLAYING;
          playButton.textContent = playing ? "❚❚" : "▶";
          playButton.setAttribute("aria-label", playing ? "Pause" : "Play");
          if (playing && !$("pause-each").checked) pausedAfter = -1;
        },
        onError: (event) => {
          const blocked = event.data === 101 || event.data === 150;
          status.textContent = blocked
            ? "This video can’t be played inside the site. Use the transcript times to follow along on YouTube."
            : `The YouTube player reported an error (${event.data}).`;
        },
      },
    });
  };
  const api = document.createElement("script");
  api.src = "https://www.youtube.com/iframe_api";
  api.onerror = () => { status.textContent = "Couldn’t load the YouTube player. Check the internet connection."; };
  document.head.append(api);
})();
