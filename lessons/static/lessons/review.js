// Review session: reveal, keyboard grading, speech, and on-screen writing quizzes.
(() => {
  const card = document.getElementById("review-card");
  if (!card) return;
  const skill = card.dataset.skill;
  const form = card.dataset.form;
  const answer = document.getElementById("answer");
  const reveal = document.getElementById("reveal");
  const gradeForm = document.getElementById("grade-form");
  const note = document.getElementById("note");
  const started = Date.now();
  let revealed = false;

  function speak(text, rate = 1) {
    if (!("speechSynthesis" in window)) return;
    speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = "zh-TW";
    utterance.rate = rate;
    const voices = speechSynthesis.getVoices();
    const voice = voices.find((v) => v.lang === "zh-TW") || voices.find((v) => v.lang.startsWith("zh"));
    if (voice) utterance.voice = voice;
    speechSynthesis.speak(utterance);
  }

  function suggest(rating, text) {
    gradeForm.querySelectorAll("button").forEach((button) => {
      button.classList.toggle("suggested", Number(button.value) === rating);
    });
    if (text) {
      note.value = text;
      const result = document.getElementById("writing-result");
      if (result) result.textContent = `${text}. Suggested grade highlighted; choose another if it’s wrong.`;
    }
  }

  function showAnswer() {
    if (revealed) return;
    revealed = true;
    card.dataset.state = "answer";
    answer.hidden = false;
    gradeForm.hidden = false;
    reveal.hidden = true;
    if (skill === "writing") finishWriting(true);
    gradeForm.querySelector(".suggested, button[value='3']").focus({ preventScroll: true });
    gradeForm.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  reveal.addEventListener("click", showAnswer);
  gradeForm.addEventListener("submit", () => {
    document.getElementById("duration").value = String(Date.now() - started);
  });
  card.addEventListener("click", (event) => {
    const action = event.target.closest("[data-action]")?.dataset.action;
    if (action === "speak") speak(form);
    if (action === "speak-slow") speak(form, 0.6);
    if (action === "pinyin") document.getElementById("pinyin-hint").hidden = false;
  });

  document.addEventListener("keydown", (event) => {
    if (event.metaKey || event.ctrlKey || event.altKey || event.target.matches("input, textarea, select")) return;
    if (event.key === " " && !revealed) {
      event.preventDefault();
      showAnswer();
    } else if (revealed && ["1", "2", "3", "4"].includes(event.key)) {
      event.preventDefault();
      gradeForm.querySelector(`button[value="${event.key}"]`).click();
    } else if (event.key.toLowerCase() === "z") {
      document.getElementById("undo-form")?.requestSubmit();
    }
  });

  if (skill === "listening") {
    window.speechSynthesis?.getVoices();
    setTimeout(() => speak(form), 300);
  }

  // Writing
  if (skill !== "writing") return;
  const boxes = [...document.querySelectorAll(".writing-box")];
  const characters = [...(document.getElementById("writing-boxes").dataset.characters || "")];
  const status = document.getElementById("writing-status");
  const modeButtons = card.querySelectorAll("[data-mode]");
  let mode = "screen";
  let writers = [];
  let mistakes = 0;
  let hintsShown = 0;
  let completed = 0;

  function writerFor(index, options) {
    return HanziWriter.create(boxes[index], characters[index], {
      width: 216, height: 216, padding: 12,
      strokeColor: "#1b1f23", radicalColor: "#1b1f23", outlineColor: "#e5e1d8",
      drawingColor: "#1e6b5c", highlightColor: "#1e6b5c", drawingWidth: 22,
      ...options,
    });
  }

  function startQuiz(index) {
    if (index >= characters.length) return;
    boxes.forEach((box, i) => box.classList.toggle("active", i === index));
    const writer = writerFor(index, { showCharacter: false, showOutline: false, onLoadCharDataError: fallBackToPaper });
    writers[index] = writer;
    writer.quiz({
      showHintAfterMisses: 3,
      onMistake: (stroke) => {
        mistakes += 1;
        if (stroke.mistakesOnStroke === 3) hintsShown += 1;
        status.textContent = `${mistakes} stroke mistake${mistakes === 1 ? "" : "s"} so far.`;
      },
      onComplete: () => {
        completed += 1;
        boxes[index].classList.replace("active", "done");
        if (completed === characters.length) showAnswer();
        else startQuiz(index + 1);
      },
    });
  }

  function fallBackToPaper() {
    status.textContent = "Stroke data couldn’t load, so write this one on paper.";
    setMode("paper");
  }

  function setMode(next) {
    mode = next;
    modeButtons.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.mode === next)));
    writers.forEach((writer) => writer?.cancelQuiz?.());
    boxes.forEach((box) => { box.replaceChildren(); box.classList.remove("active", "done"); });
    writers = [];
    mistakes = hintsShown = completed = 0;
    if (next === "screen") {
      status.textContent = "Draw each character with your mouse or trackpad. A wrong stroke flashes and doesn’t count.";
      startQuiz(0);
    } else {
      status.textContent = "Write it on paper, then show the answer to check the strokes.";
      boxes.forEach((box) => { box.hidden = true; });
    }
    if (next === "screen") boxes.forEach((box) => { box.hidden = false; });
  }

  function finishWriting() {
    writers.forEach((writer) => writer?.cancelQuiz?.());
    boxes.forEach((box) => { box.hidden = false; });
    if (mode === "screen" && completed === characters.length) {
      const rating = hintsShown || mistakes >= 3 ? 1 : mistakes > 0 ? 2 : 3;
      const hint = hintsShown ? `, needed ${hintsShown} stroke hint${hintsShown === 1 ? "" : "s"}` : "";
      suggest(rating, `${mistakes} stroke mistake${mistakes === 1 ? "" : "s"}${hint}`);
    } else if (mode === "screen") {
      suggest(1, `Stopped after ${completed} of ${characters.length} characters`);
    } else {
      note.value = "Written on paper";
    }
    // Replay the strokes so the answer shows the correct order.
    boxes.forEach((box, index) => {
      box.replaceChildren();
      const writer = writerFor(index, { showCharacter: false, showOutline: true, strokeAnimationSpeed: 1.4, delayBetweenStrokes: 120 });
      setTimeout(() => writer.animateCharacter(), index * 900);
    });
  }

  modeButtons.forEach((button) => button.addEventListener("click", () => {
    if (!revealed) setMode(button.dataset.mode);
  }));
  window.addEventListener("load", () => {
    if (!characters.length || typeof HanziWriter === "undefined") fallBackToPaper();
    else startQuiz(0);
  });
})();
