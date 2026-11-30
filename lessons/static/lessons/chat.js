(() => {
  const STORAGE_KEY = "chat-history";
  const RATE_KEY = "chat-voice-rate";
  const log = document.getElementById("chat-log");
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const sendButton = document.getElementById("chat-send");
  const voiceToggle = document.getElementById("voice-toggle");
  const voiceSkip = document.getElementById("voice-skip");
  const voiceStatus = document.getElementById("voice-status");
  const voiceLevel = document.getElementById("voice-level");
  const rateSelect = document.getElementById("voice-rate");
  const csrf = form.querySelector("[name=csrfmiddlewaretoken]").value;
  const canSpeak = "speechSynthesis" in window;

  let history = [];
  try { history = JSON.parse(sessionStorage.getItem(STORAGE_KEY)) || []; } catch { history = []; }
  try { rateSelect.value = localStorage.getItem(RATE_KEY) || rateSelect.value; } catch { /* ignore */ }

  const save = () => {
    try { sessionStorage.setItem(STORAGE_KEY, JSON.stringify(history)); } catch { /* ignore */ }
  };

  // ---- Speech output -------------------------------------------------------

  let voice = null;
  const pickVoice = () => {
    const voices = speechSynthesis.getVoices().filter((v) => /zh[-_]TW/i.test(v.lang));
    voice = voices.find((v) => /premium|enhanced/i.test(v.name))
      || voices.find((v) => /mei-?jia/i.test(v.name))
      || voices[0] || null;
  };
  if (canSpeak) {
    pickVoice();
    speechSynthesis.addEventListener("voiceschanged", pickVoice);
  }

  // Text that should not be read aloud: pinyin/English glosses and emoji.
  const speakable = (text) => text
    .replace(/[（(][^）)]*[A-Za-z][^）)]*[）)]/g, "")
    .replace(/\p{Extended_Pictographic}️?/gu, "")
    .trim();

  let pendingUtterances = 0;
  let onSpeechIdle = null;

  const speak = (text) => {
    const clean = speakable(text);
    if (!canSpeak || !/[\p{L}\p{N}]/u.test(clean)) return;
    const utterance = new SpeechSynthesisUtterance(clean);
    utterance.lang = "zh-TW";
    if (voice) utterance.voice = voice;
    utterance.rate = Number(rateSelect.value);
    pendingUtterances += 1;
    const finished = () => {
      pendingUtterances = Math.max(0, pendingUtterances - 1);
      if (pendingUtterances === 0 && onSpeechIdle) onSpeechIdle();
    };
    utterance.onend = finished;
    utterance.onerror = finished;
    speechSynthesis.speak(utterance);
  };

  const stopSpeaking = () => {
    if (!canSpeak) return;
    pendingUtterances = 0;
    speechSynthesis.cancel();
  };

  // Splits a streamed reply into sentences for speech, skipping ✏️ corrections
  // and explanation lines (starting with a bracket or English).
  const sentenceSpeaker = () => {
    let buffer = "";
    let atLineStart = true;
    let skippingLine = false;
    const drain = (final) => {
      for (;;) {
        if (atLineStart) {
          const trimmed = buffer.replace(/^\s+/, "");
          if (!trimmed && !final) return;
          buffer = trimmed;
          // Correction lines and their explanations are shown, not spoken.
          skippingLine = /^(✏|[（(]|[A-Za-z])/.test(buffer);
          atLineStart = false;
        }
        if (skippingLine) {
          const newline = buffer.indexOf("\n");
          if (newline < 0) { if (final) buffer = ""; return; }
          buffer = buffer.slice(newline + 1);
          skippingLine = false;
          atLineStart = true;
          continue;
        }
        const end = buffer.search(/[。！？!?\n]/);
        if (end < 0) {
          if (final) { speak(buffer); buffer = ""; }
          return;
        }
        const sentence = buffer.slice(0, end + 1);
        buffer = buffer.slice(end + 1);
        speak(sentence);
        if (sentence.endsWith("\n")) atLineStart = true;
      }
    };
    return {
      feed(text) { buffer += text; drain(false); },
      finish() { drain(true); },
    };
  };

  // ---- Chat log ----------------------------------------------------------------

  const addBubble = (role, text) => {
    const bubble = document.createElement("div");
    bubble.className = `chat-msg ${role}`;
    const body = document.createElement("span");
    body.textContent = text;
    bubble.append(body);
    if (role === "assistant") {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "chat-speak";
      button.title = "Read aloud";
      button.textContent = "🔊";
      button.addEventListener("click", () => {
        stopSpeaking();
        const speaker = sentenceSpeaker();
        speaker.feed(body.textContent);
        speaker.finish();
      });
      bubble.append(button);
    }
    log.append(bubble);
    log.scrollTop = log.scrollHeight;
    return body;
  };

  const showError = (message) => {
    const err = addBubble("error", message);
    err.parentElement.classList.add("error");
  };

  history.forEach((m) => addBubble(m.role, m.content));

  let busy = false;

  // Sends text, streams the reply into the log, and optionally speaks it.
  // Resolves true on success.
  const send = async (text, { voiced = false } = {}) => {
    text = text.trim();
    if (!text || busy) return false;
    busy = true;
    sendButton.disabled = true;
    input.value = "";
    history.push({ role: "user", content: text });
    save();
    addBubble("user", text);
    const reply = addBubble("assistant", "…");
    const speaker = voiced ? sentenceSpeaker() : null;
    try {
      const response = await fetch(form.dataset.url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ messages: history }),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || `Request failed (${response.status})`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let content = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        const chunk = decoder.decode(value, { stream: true });
        content += chunk;
        reply.textContent = content;
        log.scrollTop = log.scrollHeight;
        if (speaker) speaker.feed(chunk);
      }
      if (speaker) speaker.finish();
      history.push({ role: "assistant", content });
      save();
      return true;
    } catch (error) {
      reply.parentElement.remove();
      history.pop();
      save();
      if (!voiced) input.value = text;
      showError(error.message);
      return false;
    } finally {
      busy = false;
      sendButton.disabled = false;
    }
  };

  // ---- Voice input: microphone → voice activity detection → Whisper -----------
  // listening → hearing → (pause) → transcribing → thinking → speaking → listening …

  const TARGET_RATE = 16000;
  const END_SILENCE_MS = 900;
  const MIN_SPEECH_MS = 300;
  const PREROLL_MS = 300;
  const MAX_RECORDING_MS = 29000;

  let voiceOn = false;
  let listening = false;
  let audioContext = null;
  let micStream = null;

  // Voice activity detector state.
  let noiseFloor = 0.005;
  let preroll = [];
  let recording = null; // { chunks, speechMs, silenceMs, totalMs }
  let loudChunks = 0;

  const setStatus = (state, text) => {
    voiceStatus.dataset.state = state;
    voiceStatus.textContent = text;
    voiceSkip.hidden = state !== "speaking";
  };

  const downsampleToPcm16 = (chunks, fromRate) => {
    const length = chunks.reduce((n, c) => n + c.length, 0);
    const samples = new Float32Array(length);
    let offset = 0;
    for (const c of chunks) { samples.set(c, offset); offset += c.length; }
    const ratio = fromRate / TARGET_RATE;
    const out = new Int16Array(Math.floor(length / ratio));
    for (let i = 0; i < out.length; i += 1) {
      // Average each block of input samples (a simple low-pass filter).
      const start = Math.floor(i * ratio);
      const end = Math.min(length, Math.floor((i + 1) * ratio));
      let sum = 0;
      for (let j = start; j < end; j += 1) sum += samples[j];
      const value = Math.max(-1, Math.min(1, sum / Math.max(1, end - start)));
      out[i] = value < 0 ? value * 0x8000 : value * 0x7fff;
    }
    return out;
  };

  const handleUtterance = async (chunks) => {
    listening = false;
    setStatus("transcribing", "Transcribing…");
    let text = "";
    try {
      const pcm = downsampleToPcm16(chunks, audioContext.sampleRate);
      const response = await fetch(form.dataset.transcribeUrl, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream", "X-CSRFToken": csrf },
        body: pcm.buffer,
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || `Transcription failed (${response.status})`);
      text = (data.text || "").trim();
    } catch (error) {
      showError(error.message);
    }
    if (!voiceOn) return;
    if (!text) { resumeListening(); return; }

    setStatus("thinking", "Thinking…");
    onSpeechIdle = null;
    const ok = await send(text, { voiced: true });
    if (!voiceOn) return;
    if (ok && pendingUtterances > 0) {
      setStatus("speaking", "Speaking…");
      onSpeechIdle = () => { onSpeechIdle = null; resumeListening(); };
    } else {
      resumeListening();
    }
  };

  const onAudioChunk = (chunk) => {
    let sum = 0;
    for (let i = 0; i < chunk.length; i += 1) sum += chunk[i] * chunk[i];
    const rms = Math.sqrt(sum / chunk.length);
    const ms = (chunk.length / audioContext.sampleRate) * 1000;
    voiceLevel.value = Math.min(1, rms * 8);
    if (!listening) return;

    const threshold = Math.max(0.012, noiseFloor * 3);
    const loud = rms > threshold;

    if (!recording) {
      if (!loud) noiseFloor = noiseFloor * 0.95 + rms * 0.05;
      preroll.push(chunk);
      while (preroll.length * ms > PREROLL_MS) preroll.shift();
      loudChunks = loud ? loudChunks + 1 : 0;
      if (loudChunks >= 2) {
        recording = { chunks: [...preroll], speechMs: 0, silenceMs: 0, totalMs: 0 };
        preroll = [];
        setStatus("hearing", "Hearing you…");
      }
      return;
    }

    recording.chunks.push(chunk);
    recording.totalMs += ms;
    if (loud) { recording.speechMs += ms; recording.silenceMs = 0; } else { recording.silenceMs += ms; }

    if (recording.silenceMs >= END_SILENCE_MS || recording.totalMs >= MAX_RECORDING_MS) {
      const finished = recording;
      recording = null;
      loudChunks = 0;
      if (finished.speechMs < MIN_SPEECH_MS) {
        setStatus("listening", "Listening… speak, then pause");
        return;
      }
      handleUtterance(finished.chunks);
    }
  };

  const resumeListening = () => {
    // A short gap keeps the end of the reply from being picked up by the mic.
    setTimeout(() => {
      if (!voiceOn) return;
      preroll = [];
      recording = null;
      loudChunks = 0;
      listening = true;
      setStatus("listening", "Listening… speak, then pause");
    }, 300);
  };

  const startVoice = async () => {
    if (!navigator.mediaDevices || !window.AudioWorkletNode) {
      showError("This browser cannot record audio here. Open the site at http://localhost:8000 (not an IP address) in a current browser.");
      return;
    }
    voiceToggle.disabled = true;
    try {
      micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      audioContext = new AudioContext();
      await audioContext.audioWorklet.addModule(voiceToggle.dataset.workletUrl);
      const source = audioContext.createMediaStreamSource(micStream);
      const recorder = new AudioWorkletNode(audioContext, "chat-recorder");
      recorder.port.onmessage = (event) => onAudioChunk(event.data);
      source.connect(recorder);
    } catch (error) {
      showError(error.name === "NotAllowedError"
        ? "Microphone access was blocked. Allow it in the browser's site settings, then try again."
        : `Could not start the microphone: ${error.message}`);
      stopVoice();
      voiceToggle.disabled = false;
      return;
    }
    voiceToggle.disabled = false;
    voiceOn = true;
    voiceLevel.hidden = false;
    voiceToggle.setAttribute("aria-pressed", "true");
    voiceToggle.textContent = "⏹ End voice chat";
    resumeListening();
  };

  const stopVoice = () => {
    voiceOn = false;
    listening = false;
    recording = null;
    onSpeechIdle = null;
    stopSpeaking();
    if (micStream) micStream.getTracks().forEach((track) => track.stop());
    if (audioContext) audioContext.close();
    micStream = null;
    audioContext = null;
    voiceLevel.hidden = true;
    voiceToggle.setAttribute("aria-pressed", "false");
    voiceToggle.textContent = "🎙 Start voice chat";
    setStatus("off", "");
  };

  voiceToggle.addEventListener("click", () => (voiceOn ? stopVoice() : startVoice()));
  voiceSkip.addEventListener("click", () => {
    stopSpeaking();
    onSpeechIdle = null;
    resumeListening();
  });
  rateSelect.addEventListener("change", () => {
    try { localStorage.setItem(RATE_KEY, rateSelect.value); } catch { /* ignore */ }
  });

  // ---- Typing ---------------------------------------------------------------------

  const sendTyped = async () => {
    if (voiceOn) return;
    const ok = await send(input.value);
    if (ok) input.focus();
  };
  form.addEventListener("submit", (event) => { event.preventDefault(); sendTyped(); });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendTyped();
    }
  });
  document.getElementById("chat-reset").addEventListener("click", () => {
    stopSpeaking();
    history = [];
    save();
    log.replaceChildren();
  });

  // Load Whisper and the chat model in the background so the first turn is fast.
  setStatus("loading", "Loading speech recognition and the model… (first load can take a minute)");
  fetch(form.dataset.warmUrl, { method: "POST", headers: { "X-CSRFToken": csrf } })
    .then(async (response) => {
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        showError(data.error || "Could not load the models.");
      }
    })
    .catch(() => showError("Could not reach the server to load the models."))
    .finally(() => { if (voiceStatus.dataset.state === "loading") setStatus("off", "Ready"); });
})();
