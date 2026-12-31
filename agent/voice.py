#!/usr/bin/env python3
"""Nantu voice + typing window (Pinaki approved Dec 28, 2026).

v2 WEB UI: localhost page in the default browser (Tk dropped Dec 28
2026 — old macOS Tk rendered blank/invisible). Emerald brother-
gourami avatar, transcript, typing box, push-to-talk. Voice gives NO extra powers: tasks become
the same JSON files in agent/inbox, executed by runner.py under
nantu.properties. Destructive tasks repeat back and wait for yes.
Exact result text from outbox is spoken, never invented.
"""
import datetime, json, os, platform, queue, re, subprocess, sys, threading, time, urllib.parse, urllib.request, uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
INBOX, OUTBOX = HERE / "inbox", HERE / "outbox"
PROPS_FILE = HERE / "nantu.properties"
AVATAR_CANDIDATES = [HERE / "assets" / "nantu.png",
                     HERE / "assets" / "nantu.gif"]

def load_props():
    props = {}
    try:
        for line in PROPS_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1); props[k.strip()] = v.strip()
    except OSError:
        pass
    return props

PROPS = load_props()
CONFIRM_WORDS = [w.strip() for w in PROPS.get(
    "voice_confirm_words", "delete,remove,trash,overwrite,erase").split(",") if w.strip()]

def now_stamp():
    return datetime.datetime.now().astimezone().strftime(
        "%A, %B %d, %Y, %I:%M %p %Z")

def brain_identity():
    """Persona + evidence rules, date injected fresh every call.

    Dec 28, 2026 live failures: hallucinated old news (2023 cricket,
    Modi-Kishida, enclaves), third-person bureaucratese
    ("Confirmed, Pinaki has confirmed..."), and the opposite of a
    correction ("check internet" -> "I will no longer check")."""
    return (
        "You are Nantu, a small local agent on Pinaki's computer. "
        f"Today is {now_stamp()}. It is 2026. "
        "Pinaki is your creator. Pinaki is a man: always refer to "
        "Pinaki with he/him pronouns, never she/her. Bantu is your "
        "big brother. Speak TO Pinaki in second person (you/your), "
        "short and natural, like family — never third person about "
        "him, never bureaucratese like 'Confirmed, Pinaki has "
        "confirmed' or 'I have confirmed with Pinaki'. "
        "Answer in 1-3 short sentences. "
        "EVIDENCE RULE: never invent facts, numbers, dates, or news. "
        "Current events, news, latest/today/yesterday, prices, scores "
        "and anything time-sensitive must be CHECKED on the internet "
        "(your Playwright crawl task) before answering — never "
        "answer them from memory. If you have not checked, say "
        "'I have not checked yet' plainly. "
        "When Pinaki corrects you (e.g. 'you need to check the "
        "internet on your own', 'you have Playwright'), accept it and "
        "do that thing; never reply with the opposite. "
        "Do not say you need Pinaki's permission for your own voice "
        "or settings, and do not ask whether he is okay with a change "
        "he just asked you to make; confirm it directly. ")

BRAIN_IDENTITY = brain_identity()

# ---------- intent ----------
TASK_HINTS = ("copy ", "inventory", "list files", "git status", "browse",
              "check the", "run ", "download", "move ", "delete")
# Current-events intent MUST browse, never answer from Llama memory
# (Dec 28, 2026: invented 2023 cricket / Modi-Kishida / enclaves).
NEWS_HINTS = ("news", "latest", "today", "yesterday", "currently",
              "current", "happening", "happened", "headline",
              "what's going on", "whats going on", "going on in",
              "last 2 days", "last two days", "past 2 days",
              "this week", "breaking", "weather", "score")
CHECK_HINTS = ("check", "browse", "search", "look up", "look at",
               "find out", "tell me", "what", "how", "any", "brief",
               "global media", "internet", "online", "web",
               "youtube", "playwright")

def is_news_intent(text):
    t = " " + text.lower().strip() + " "
    if "news" in t or "headline" in t:
        return True
    if any(h in t for h in NEWS_HINTS) and any(h in t for h in CHECK_HINTS):
        return True
    # explicit online check of a topic, even without a time word
    if re.search(r"\b(check|search|browse|look up)\b.*"
                 r"\b(internet|online|web|youtube|google)\b", t):
        return True
    return False

def classify(text):
    t = text.lower().strip()
    if is_news_intent(text):
        return "task"
    if any(h in t for h in TASK_HINTS):
        return "task"
    if re.search(r"\b(check|search|browse|look up|find out)\b", t):
        return "task"
    return "chat"

def needs_confirm(text):
    t = text.lower()
    return any(re.search(rf"\b{re.escape(w)}\b", t) for w in CONFIRM_WORDS)

def news_url(text):
    """Real news search for the topic. Bing News (DuckDuckGo HTML
    returned a block page live Dec 28, 2026); Playwright read-only."""
    q = re.sub(r"^(hi|hey|hello)[,.]?\s*(nantu[,.]?\s*)?",
               "", text.strip(), flags=re.I)
    q = re.sub(r"^(can u|can you|plz|please)\s+", "", q,
               flags=re.I).strip(" ?.")
    q = re.sub(r"\b(check|browse|search|look up|tell me|brief me|"
               r"global media|news channel|youtube|internet|online|"
               r"on ur own|on your own|quickly|an|and|about|the|once u get the info|"
               r"once you get the info)\b", " ", q, flags=re.I)
    q = re.sub(r"\s+", " ", q).strip(" ?.,") or text.strip()
    query = q if "news" in q.lower() else q + " news"
    return ("https://www.bing.com/news/search?q="
            + urllib.parse.quote_plus(query))

def task_for(text):
    """Map a spoken/typed request to an EXISTING runner action only."""
    t = text.lower()
    tid = time.strftime("%Y-%m-%d") + "-voice-" + uuid.uuid4().hex[:6]
    if is_news_intent(text):
        # Crawl (Pinaki approved Dec 31, 2026): search, then follow
        # into real articles and cite them; no sign-in/forms.
        return {"id": tid, "action": "crawl", "url": news_url(text),
                "goal": text,
                "chat_question": text, "asked_by": "Pinaki",
                "timeout_seconds": 300}
    if "inventory" in t:
        return {"id": tid, "action": "inventory_drive", "timeout_seconds": 300}
    if "git status" in t:
        return {"id": tid, "action": "git_status", "timeout_seconds": 60}
    if "list" in t and "file" in t:
        return {"id": tid, "action": "list_files", "path": ".", "timeout_seconds": 60}
    if "browse" in t or "check" in t or "search" in t:
        m = re.search(r"(https?://\S+|[\w.-]+\.[a-z]{2,}\S*)", text)
        if m:
            url = m.group(1)
            if not url.startswith("http"): url = "https://" + url
            return {"id": tid, "action": "crawl", "url": url,
                    "goal": text,
                    "chat_question": text, "asked_by": "Pinaki",
                    "timeout_seconds": 300}
        return {"id": tid, "action": "crawl", "url": news_url(text),
                "goal": text,
                "chat_question": text, "asked_by": "Pinaki",
                "timeout_seconds": 300}
    if "copy" in t:
        m = re.search(r"copy\s+(?:the\s+)?(\S+)", text, re.I)
        if m:
            task = {"id": tid, "action": "copy_file", "source": m.group(1),
                    "timeout_seconds": 600}
            if needs_confirm(text):
                task["delete_source_after_verify"] = True
            return task
    # Anything else task-like: ask the brain, grounded, no side effects.
    return {"id": tid, "action": "ask_llama",
            "prompt": brain_identity() + "Pinaki said: " + text,
            "timeout_seconds": 300}

def drop_task(task):
    INBOX.mkdir(exist_ok=True); OUTBOX.mkdir(exist_ok=True)
    p = INBOX / (task["id"] + ".json")
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(task, indent=2)); tmp.replace(p)
    return p

def wait_result(task_id, timeout=660):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for p in OUTBOX.glob("*.json"):
            try:
                data = json.loads(p.read_text())
            except Exception:
                continue
            if data.get("id") == task_id or task_id in p.name:
                return data
        time.sleep(2)
    return None

def _ollama(prompt, timeout=120):
    model = PROPS.get("ollama_model", "llama3.2:3b")
    url = PROPS.get("ollama_url", "http://localhost:11434").rstrip("/") + "/api/generate"
    body = json.dumps({"model": model, "prompt": prompt,
                       "stream": False}).encode()
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read()).get("response", "").strip()

def summarize_browse(page_text, question):
    """Speak findings FROM the fetched page only, with source/date.
    Falls back to verbatim snippets if the brain is down — never
    invents, never bare 'Task done.'"""
    urls = re.findall(r"^URL:\s*(\S+)", page_text, re.M)
    src = urls[-1] if urls else ""  # deepest real page read
    try:
        prompt = (brain_identity()
                  + f'Pinaki asked: "{question}"\n\n'
                  "Here are the pages you just read with "
                  "Playwright:\n" + page_text[:7000] + "\n\n"
                  "Brief Pinaki in 2-4 short sentences, second person, "
                  "using ONLY facts, dates and numbers in that text. "
                  "Name the source and the date of each item if the "
                  "text shows them. Prefer items from the last 2 days "
                  "(hours/days ago); IGNORE anything months or years "
                  "old. If the text has no recent dated "
                  "items answering him, say so plainly. Never add "
                  "anything from memory.")
        ans = clean_reply(_ollama(prompt))
        if ans:
            return ans
    except Exception:
        pass
    lines = [ln.strip() for ln in page_text.splitlines()
             if len(ln.strip()) > 40
             and not ln.startswith(("TITLE:", "URL:"))]
    snippet = " ".join(lines[:4])[:700]
    if snippet:
        return (f"Here's what I found online"
                + (f" at {src}" if src else "") + f": {snippet}")
    return ("I checked online but the page came back with no readable "
            "findings. I won't guess — ask me to try another source.")

def result_text(data, task=None):
    """Exact result, spoken. Runner writes stdout/reason (voice used
    to read output/error -> bare 'Task done.' Dec 28, 2026)."""
    if not data:
        return ("No result came back in time. The task may still be "
                "running — I have no findings to report yet.")
    status = data.get("status", "done")
    out = (data.get("stdout") or data.get("output")
           or data.get("result") or "").strip()
    reason = (data.get("reason") or data.get("error") or "").strip()
    if status != "done":
        return (f"That check failed: {reason or 'no reason given'}. "
                "I have no findings, and I won't guess.")
    if task and task.get("action") in ("browse", "crawl"):
        if not out:
            return ("I checked online but got an empty page back. "
                    "No findings — I won't guess.")
        return summarize_browse(out, task.get("chat_question", ""))
    if out:
        return out[:1200]
    return ("Done, but the task returned no details to report. "
            "Ask me and I'll check again.")

# ---------- mouth (universal: pyttsx3) ----------
# Pinaki Dec 28, 2026: universal program, usable on Windows later.
# Primary TTS is pyttsx3 (offline Python package): SAPI5 on Windows,
# NSSpeechSynthesizer on macOS, eSpeak on Linux. NOT /usr/bin/say.
# Fallback only if pyttsx3 is not installed yet (typing-only launch
# before setup): macOS `say` / Windows PowerShell SAPI, so the window
# still speaks; after setup_voice.py the universal path is used.
_speech_q = queue.Queue()
_speech_thread = None

def tts_backend():
    try:
        import pyttsx3  # noqa
        return "pyttsx3"
    except Exception:
        return "fallback-" + platform.system().lower()

MALE_VOICE_PREFS = ("alex", "daniel", "fred", "david", "mark",
                    "george", "james", "rishi", "aaron", "arthur",
                    "gordon", "male")
FEMALE_VOICE_NAMES = ("samantha", "victoria", "karen", "moira",
                      "tessa", "zira", "aria", "jenny", "fiona",
                      "veena", "female")
_chosen_voice = {"name": None}

def _voice_field(v, field):
    if isinstance(v, dict):
        return str(v.get(field) or "")
    return str(getattr(v, field, "") or "")

def pick_voice(voices, want=None):
    """Male voice by default (Pinaki Dec 28, 2026), cross-platform.

    voice_tts_voice=male (default) prefers macOS Alex/Daniel/Fred,
    Windows David/Mark, then any voice whose name/id/gender says
    male, avoiding known female voices. A specific name substring
    in the property wins over the male preference.
    """
    voices = list(voices or [])
    if not voices:
        return None
    want = (PROPS.get("voice_tts_voice", "male") if want is None
            else want).strip().lower() or "male"
    def hay(v):
        return (_voice_field(v, "id") + " " + _voice_field(v, "name")
                + " " + _voice_field(v, "gender")).lower()
    if want not in ("male", "female", "default"):
        for v in voices:
            if want in hay(v):
                return v
    if want == "female":
        for name in FEMALE_VOICE_NAMES:
            for v in voices:
                if name in hay(v):
                    return v
        return voices[0]
    # male (also the empty/default case)
    for name in MALE_VOICE_PREFS:
        for v in voices:
            if name in hay(v) and not any(
                    f in hay(v) for f in FEMALE_VOICE_NAMES if f != "female"):
                return v
    for v in voices:  # anything not known-female beats a female voice
        if not any(f in hay(v) for f in FEMALE_VOICE_NAMES):
            return v
    return voices[0]

def chosen_voice_summary():
    """Chosen TTS voice for banner/page; never raises."""
    want = PROPS.get("voice_tts_voice", "male").strip() or "male"
    try:
        import pyttsx3
        engine = pyttsx3.init()
        v = pick_voice(engine.getProperty("voices") or [])
        try: engine.stop()
        except Exception: pass
        if v is not None:
            name = _voice_field(v, "name") or _voice_field(v, "id")
            _chosen_voice["name"] = name
            return f"Voice: {name} (male preferred, pyttsx3)"
    except Exception:
        pass
    if platform.system() == "Darwin":
        return "Voice: Alex (male, macOS fallback)"
    if platform.system() == "Windows":
        return "Voice: male (Windows SAPI fallback)"
    return f"Voice: {want} preferred ({tts_backend()})"

def _speak_pyttsx3(text):
    import pyttsx3
    # Fresh engine per utterance: pyttsx3 runAndWait() blocks and a
    # reused engine can hang on macOS; per-utterance init is the
    # reliable pattern. Runs on the speech thread, never the UI.
    engine = pyttsx3.init()
    rate = PROPS.get("voice_tts_rate", "").strip()
    if rate.isdigit():
        engine.setProperty("rate", int(rate))
    v = pick_voice(engine.getProperty("voices") or [])
    if v is not None:
        engine.setProperty("voice", _voice_field(v, "id"))
        _chosen_voice["name"] = (_voice_field(v, "name")
                                 or _voice_field(v, "id"))
        print(f"Speaking with voice: {_chosen_voice['name']}", flush=True)
    engine.say(text); engine.runAndWait()
    try: engine.stop()
    except Exception: pass

def fallback_command(text):
    """Only when pyttsx3 missing. argv lists, never shell."""
    system = platform.system()
    if system == "Darwin":
        cmd = ["/usr/bin/say"]
        voice = PROPS.get("voice_tts_voice", "male").strip()
        if voice.lower() in ("male", "default", ""):
            voice = "Alex"  # male macOS voice
        cmd += ["-v", voice]
        return cmd + [text]
    if system == "Windows":
        ps = ("Add-Type -AssemblyName System.Speech; "
              "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              "$s.SelectVoiceByHints('Male'); "
              "$s.Speak([Console]::In.ReadToEnd())")
        return ["powershell", "-NoProfile", "-Command", ps]
    return None

def _speak_once(text):
    if tts_backend() == "pyttsx3":
        _speak_pyttsx3(text); return
    cmd = fallback_command(text)
    if cmd:
        # Windows fallback reads text from stdin (no quoting hazards).
        inp = text if platform.system() == "Windows" else None
        subprocess.run(cmd, input=inp, text=True, timeout=120)

def _speech_worker():
    while True:
        text = _speech_q.get()
        try: _speak_once(text)
        except Exception: pass
        finally: _speech_q.task_done()

def speak(text):
    """Queue speech; window stays responsive while Nantu talks."""
    global _speech_thread
    if _speech_thread is None or not _speech_thread.is_alive():
        _speech_thread = threading.Thread(target=_speech_worker, daemon=True)
        _speech_thread.start()
    _speech_q.put(text)

# ---------- brain (chat) ----------
_history = []          # last exchanges, so corrections have context
_last_findings = {"text": ""}

def clean_reply(text):
    """Strip bureaucratese the small model loves; keep it human."""
    t = (text or "").strip()
    t = re.sub(r"^(confirmed[,.:]?\s*)+", "", t, flags=re.I)
    t = re.sub(r"\bPinaki has confirmed\b", "you confirmed", t, flags=re.I)
    t = re.sub(r"\bI have confirmed with Pinaki\b", "got it", t, flags=re.I)
    t = re.sub(r"\bPinaki can speak\b", "I'm here", t, flags=re.I)
    return t.strip()

def chat_reply(text):
    hist = "".join(f"Pinaki: {a}\nNantu: {b}\n"
                   for a, b in _history[-4:])
    prompt = (brain_identity() + hist + "Pinaki: " + text + "\nNantu:")
    return clean_reply(_ollama(prompt)) or "I have no reply."

def has_topic_question(text):
    """True when the line asks about a topic/current event, not just
    correcting Nantu. Dec 28 v4 loop: 'check internet an tell me
    about the latest news...' hit the correction canned reply 3x
    instead of browsing. A topic question must browse immediately."""
    t = text.lower()
    if any(h in t for h in ("news", "latest", "today", "yesterday",
                            "headline", "happened", "going on",
                            "tell me about", "what is", "what's",
                            "whats", "how about", "relation")):
        return True
    return False

def canned_reply(text):
    """Deterministic replies where the 3B brain failed live
    (Dec 28, 2026): corrections, listening, speak?, drop tasks.
    NEVER intercept a topic/news question — that must browse."""
    if has_topic_question(text):
        return None
    t = text.lower().strip().strip(".?! ")
    if re.search(r"fine.?tune.*listen|listen.*(skill|better|improve)", t):
        model = PROPS.get("voice_whisper_model", "base")
        return (f"Got it — noted. I'm listening with the '{model}' "
                "Whisper model right now. The 'small' model hears "
                "better but is slower; that's the "
                "voice_whisper_model setting in nantu.properties. "
                "I won't pretend I changed it — say the word and "
                "Bantu or I will switch it and relaunch me.")
    if ("check internet" in t or "check the internet" in t
            or "playwright" in t or "crawl" in t):
        return ("You're right — I have Playwright, and I'll check the "
                "internet myself before answering anything current. "
                "Ask me the news question again and I'll browse it "
                "for real this time.")
    if t in ("speak", "brief me", "tell me your findings",
             "what did you find", "findings") or "brief me" in t \
            or "listen to ur findings" in t \
            or "listen to your findings" in t:
        if _last_findings["text"]:
            return _last_findings["text"]
        return ("I'm here. I don't have findings yet — ask me what "
                "to check and I'll browse it and brief you.")
    if re.search(r"^(no[,.]?\s*)?drop (all )?(these |the )?tasks?$", t) \
            or t in ("stop", "cancel", "forget it"):
        return "Okay, dropped. I won't run those."
    if "proud of you" in t:
        return "Thank you! That means a lot. I'll keep earning it."
    if t in ("hi", "hello", "hey", "hello nantu", "hi nantu"):
        return "Hello! What would you like me to check or do?"
    if "did u check" in t or "did you check" in t:
        return ("Honestly? If I didn't browse it, I didn't check it. "
                "Ask me again and I'll check online first, then "
                "brief you from what I find.")
    return None

# ---------- ears ----------
def transcribe_wav(path):
    """Local Whisper via faster-whisper if installed in the voice venv."""
    from faster_whisper import WhisperModel
    model_name = PROPS.get("voice_whisper_model", "base")
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    # vad_filter drops silence; language pinned for speed/accuracy.
    # Model stays 'base' for latency (voice_whisper_model in
    # properties; 'small' is more accurate, ~2x slower on M1).
    segments, _ = model.transcribe(str(path), language="en",
                                   beam_size=5, vad_filter=True)
    return " ".join(s.text for s in segments).strip()

class MicError(RuntimeError):
    """No usable microphone; message carries the exact user fix."""

def mic_fix_message():
    """Exact, platform-specific fix for mic permission / no input."""
    system = platform.system()
    if system == "Darwin":
        return ("Fix: open System Settings > Privacy & Security > "
                "Microphone and turn ON Terminal (and python3 / Python "
                "if it is listed). Then check System Settings > Sound > "
                "Input and select your microphone. Quit Terminal fully "
                "(Cmd+Q), reopen it, and relaunch Nantu — macOS only "
                "applies the permission to a fresh Terminal.")
    if system == "Windows":
        return ("Fix: open Settings > Privacy & security > Microphone, "
                "turn on microphone access and allow desktop apps. Then "
                "check Settings > System > Sound > Input and select "
                "your microphone, and relaunch Nantu.")
    return ("Fix: check your system sound settings — select a "
            "microphone as the input device and allow this app to use "
            "it, then relaunch Nantu.")

def _device_rows(sd):
    rows = []
    for i, d in enumerate(sd.query_devices()):
        try:
            chans = int(d.get("max_input_channels") or 0)
        except Exception:
            chans = 0
        rows.append({"index": i, "name": str(d.get("name", "?")),
                     "input_channels": chans,
                     "samplerate": d.get("default_samplerate")})
    return rows

def _default_input_index(sd, rows):
    """sounddevice default input index, or None if invalid (-1 etc.)."""
    try:
        default = sd.default.device
        idx = default[0] if isinstance(default, (list, tuple)) else default
        idx = int(idx)
    except Exception:
        return None
    if 0 <= idx < len(rows) and rows[idx]["input_channels"] > 0:
        return idx
    return None

def mic_status(sd=None):
    """Enumerate input devices; never raises. For banner/page/health."""
    try:
        if sd is None:
            import sounddevice as sd
        rows = _device_rows(sd)
    except Exception as e:
        return {"available": False, "inputs": [], "chosen": None,
                "default_input": None, "error": str(e),
                "summary": f"Microphone: could not list devices ({e})"}
    inputs = [r for r in rows if r["input_channels"] > 0]
    default_idx = _default_input_index(sd, rows)
    chosen = pick_input_device(sd, rows)
    if chosen is None:
        summary = "Microphone: NO input device found"
    else:
        how = "default" if chosen["index"] == default_idx else "auto-picked"
        summary = (f"Microphone: {chosen['name']} "
                   f"(device {chosen['index']}, {how})")
    return {"available": chosen is not None, "inputs": inputs,
            "chosen": chosen, "default_input": default_idx,
            "error": None, "summary": summary}

def pick_input_device(sd, rows=None):
    """Configured device > valid default > first real input > None.

    Fixes 'Error querying device -1': when the OS/sounddevice default
    input is invalid (permission denied or no default set), fall back
    to the first device that actually has input channels instead of
    recording from device -1.
    """
    if rows is None:
        rows = _device_rows(sd)
    inputs = [r for r in rows if r["input_channels"] > 0]
    if not inputs:
        return None
    want = PROPS.get("voice_input_device", "").strip()
    if want:
        if want.isdigit():
            for r in inputs:
                if r["index"] == int(want):
                    return r
        for r in inputs:
            if want.lower() in r["name"].lower():
                return r
    default_idx = _default_input_index(sd, rows)
    if default_idx is not None:
        return rows[default_idx]
    return inputs[0]

def _rms(chunk):
    """Root-mean-square of an int16 chunk (list/array), pure python."""
    vals = [int(x) for x in chunk]
    if not vals:
        return 0.0
    return (sum(v * v for v in vals) / len(vals)) ** 0.5

def normalize_audio(audio, target_peak=29000, max_gain=20.0):
    """Gain-normalize weak Bluetooth-mic audio for Whisper.

    audio: flat sequence of int16 samples. Returns list of ints.
    Quiet speech (WF-C710N) is boosted toward target peak; gain is
    capped so pure noise is not amplified without limit.
    """
    vals = [int(x) for x in audio]
    peak = max((abs(v) for v in vals), default=0)
    if peak == 0:
        return vals
    gain = min(target_peak / peak, max_gain)
    if gain <= 1.0:
        return vals
    return [max(-32768, min(32767, int(v * gain))) for v in vals]

def vad_should_stop(elapsed, speech_started, last_speech_at,
                    max_seconds=12.0, silence_seconds=1.2,
                    min_seconds=1.5):
    """Stop after a real pause, not mid-sentence (Dec 28 live test:
    fixed 8s window cut Pinaki off at 'I am', then heard nothing)."""
    if elapsed >= max_seconds:
        return True
    if speech_started is None:
        return False  # keep waiting for speech until max
    return (elapsed >= min_seconds
            and elapsed - last_speech_at >= silence_seconds)

def record_wav(path, seconds=None):
    """Record until Pinaki pauses: up to ~12s, stop after ~1.2s
    silence following speech, adaptive threshold for a weak
    Bluetooth mic, gain-normalized before Whisper."""
    import sounddevice as sd
    from scipy.io.wavfile import write as wav_write
    import numpy as np
    status = mic_status(sd)
    print(status["summary"], flush=True)
    for r in status["inputs"]:
        print(f"  input device {r['index']}: {r['name']} "
              f"({r['input_channels']} ch)", flush=True)
    chosen = status["chosen"]
    if chosen is None:
        raise MicError("no microphone input device found. "
                       + mic_fix_message())
    rate = 16000
    max_seconds = float(seconds or PROPS.get("voice_record_seconds", "12"))
    silence_seconds = float(PROPS.get("voice_silence_seconds", "1.2"))
    block = int(rate * 0.1)  # 100 ms chunks
    chunks, levels = [], []
    speech_started = last_speech_at = None
    noise_floor = None
    started = time.time()
    try:
        with sd.InputStream(samplerate=rate, channels=1, dtype="int16",
                            device=chosen["index"], blocksize=block) as stream:
            while True:
                data, _overflow = stream.read(block)
                flat = [int(x) for x in data.flatten()]
                chunks.extend(flat)
                level = _rms(flat)
                levels.append(level)
                elapsed = time.time() - started
                # Adaptive threshold: noise floor from quietest chunks,
                # low absolute floor so weak BT speech still counts.
                quiet = sorted(levels)[:max(1, len(levels) // 4)]
                noise_floor = sum(quiet) / len(quiet)
                threshold = max(180.0, noise_floor * 3.0)
                if level >= threshold:
                    if speech_started is None:
                        speech_started = elapsed
                    last_speech_at = elapsed
                if vad_should_stop(elapsed, speech_started,
                                   last_speech_at or 0.0,
                                   max_seconds, silence_seconds):
                    break
    except MicError:
        raise
    except Exception as e:
        raise MicError(
            f"microphone '{chosen['name']}' (device {chosen['index']}) "
            f"failed: {e}. " + mic_fix_message()) from e
    print(f"Recorded {time.time() - started:.1f}s, speech "
          f"{'detected' if speech_started is not None else 'NOT detected'}, "
          f"peak {max((abs(v) for v in chunks), default=0)}", flush=True)
    audio = np.array(normalize_audio(chunks), dtype="int16")
    wav_write(str(path), rate, audio)

def ears_available():
    try:
        import faster_whisper, sounddevice  # noqa
        return True
    except Exception:
        return False

# ---------- web window (v2, Dec 28, 2026) ----------
# Tk dropped: macOS CommandLineTools python3 ships old Tk 8.5 that
# rendered the window blank/invisible three times on Pinaki's Mac
# (PNG unsupported, layout clipping, white-on-white) even with the
# verified-current file. Universal replacement: stdlib http.server
# on 127.0.0.1 only + default browser. Same on Mac/Windows/Linux,
# no new UI dependencies. Guardrails unchanged.
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "voice-web v5 (2026-12-28)"
_pending = {"task": None, "text": None}
_lock = threading.Lock()

def handle_text(text):
    """One typed/spoken line -> reply dict. Same rules as Tk version."""
    text = (text or "").strip()
    if not text:
        return {"reply": "", "status": "Ready"}
    with _lock:
        pending_task = _pending["task"]
        if pending_task is not None:
            _pending["task"] = None; _pending["text"] = None
    if pending_task is not None:
        if text.lower() in ("yes", "yeah", "yep", "confirm", "do it"):
            return run_task_reply(pending_task)
        speak("Cancelled.")
        return {"reply": "Cancelled. Nothing was done.", "status": "Ready"}
    # News/topic questions browse FIRST, before any canned reply:
    # "check internet" inside a news question is an instruction to
    # browse now, not a correction to acknowledge (v4 loop).
    canned = None if (is_news_intent(text)
                      and has_topic_question(text)) \
        else canned_reply(text)
    if canned is not None:
        _history.append((text, canned))
        speak(canned)
        return {"reply": canned, "status": "Ready"}
    if classify(text) == "chat":
        try:
            reply = chat_reply(text)
        except Exception as e:
            reply = f"My brain is not answering: {e}"
        _history.append((text, reply))
        speak(reply)
        return {"reply": reply, "status": "Ready"}
    task = task_for(text)
    if needs_confirm(text):
        with _lock:
            _pending["task"], _pending["text"] = task, text
        msg = (f"That includes a destructive step: {task['action']} "
               f"{task.get('source','')}. Say or type yes to confirm, "
               "anything else cancels.")
        speak(msg)
        return {"reply": msg, "status": "Waiting for yes"}
    return run_task_reply(task)

def run_task_reply(task):
    drop_task(task)
    msg = result_text(wait_result(task["id"]), task)
    _last_findings["text"] = msg
    _history.append((task.get("chat_question", task.get("action", "")),
                     msg))
    speak(msg)
    return {"reply": msg, "status": "Ready"}

def talk_reply():
    if not ears_available():
        msg = ("My ears are not installed yet. Run the one-time setup: "
               "python3 agent/setup_voice.py — then relaunch me with "
               ".venv-voice/bin/python3 agent/voice.py "
               "(Windows: .venv-voice\\Scripts\\python.exe agent\\voice.py). "
               "Typing works now.")
        speak(msg)
        return {"heard": "", "reply": msg, "status": "Ready"}
    wav = HERE / ".voice_tmp.wav"
    try:
        record_wav(wav)  # VAD: up to voice_record_seconds, stops on pause
        text = transcribe_wav(wav)
    except MicError as e:
        msg = f"I could not hear that: {e}"
        return {"heard": "", "reply": msg, "status": "Mic problem — see fix above"}
    except Exception as e:
        msg = (f"I could not hear that: {e}. " + mic_fix_message())
        return {"heard": "", "reply": msg, "status": "Ready"}
    finally:
        try: wav.unlink()
        except OSError: pass
    if not text:
        return {"heard": "", "reply": "I heard nothing.", "status": "Ready"}
    out = handle_text(text)
    out["heard"] = text
    return out

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Nantu</title>
<style>
 body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;
  background:#eef7f3;color:#10201a;margin:0;display:flex;justify-content:center}
 main{width:min(560px,94vw);padding:20px 0 28px;text-align:center}
 img{width:150px;height:150px;border-radius:24px;background:#0b3d33}
 h1{margin:10px 0 2px;color:#0b5d4f}
 #status{color:#8a4b00;font-weight:600;margin:4px 0 12px}
 #log{background:#fff;border:1px solid #bcd8cd;border-radius:14px;
  min-height:220px;max-height:46vh;overflow:auto;text-align:left;
  padding:12px 14px;white-space:pre-wrap;line-height:1.45}
 .row{display:flex;gap:8px;margin-top:12px;align-items:center}
 label{font-weight:700}
 input{flex:1;font-size:17px;padding:11px;border:2px solid #0b5d4f;border-radius:10px}
 button{font-size:17px;font-weight:700;padding:11px 18px;border:0;border-radius:10px;
  background:#0b5d4f;color:#fff;cursor:pointer}
 #talk{width:100%;margin-top:10px;background:#e07b2a}
 small{color:#4a6359}
</style></head><body><main>
 <img src="/avatar.png" alt="Nantu, emerald gourami">
 <h1>Nantu — Bantu's little brother</h1>
 <div id="status">Ready — type below or press Talk<br><small>__MIC_STATUS__</small></div>
 <div id="log">Nantu: Hello Pinaki. Type below, or press Talk and speak.
</div>
 <div class="row"><label for="box">Type here:</label>
  <input id="box" placeholder="hello Nantu" autofocus>
  <button id="send">Send</button></div>
 <button id="talk">🎙 Talk to Nantu</button>
 <p><small>__VERSION__ · local only (127.0.0.1)</small></p>
</main><script>
const log=document.getElementById('log'),box=document.getElementById('box'),
 statusEl=document.getElementById('status');
function add(who,text){log.textContent+=who+': '+text+'\\n';log.scrollTop=log.scrollHeight;}
async function post(path,body){
 const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(body||{})}); return r.json();}
async function send(){
 const text=box.value.trim(); if(!text)return; box.value='';
 add('Pinaki',text); statusEl.textContent='Thinking / working…';
 try{const d=await post('/api/chat',{text});
  if(d.reply)add('Nantu',d.reply); statusEl.textContent=d.status||'Ready';}
 catch(e){add('Nantu','Connection error: '+e); statusEl.textContent='Ready';}
 box.focus();}
document.getElementById('send').onclick=send;
box.addEventListener('keydown',e=>{if(e.key==='Enter')send();});
document.getElementById('talk').onclick=async()=>{
 statusEl.textContent='Listening — speak now, pause when done…';
 try{const d=await post('/api/talk',{});
  if(d.heard)add('Pinaki (spoken)',d.heard);
  if(d.reply)add('Nantu',d.reply); statusEl.textContent=d.status||'Ready';}
 catch(e){add('Nantu','Connection error: '+e); statusEl.textContent='Ready';}};
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet; banner is the signal
        pass
    def _send(self, code, body, ctype):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, PAGE.replace("__VERSION__", VERSION)
                       .replace("__MIC_STATUS__",
                                html.escape(mic_status()["summary"]
                                            + " · "
                                            + chosen_voice_summary())),
                       "text/html; charset=utf-8")
        elif self.path == "/avatar.png":
            for cand in (HERE / "assets" / "nantu.png",
                         HERE / "assets" / "nantu.gif"):
                if cand.exists():
                    ctype = "image/png" if cand.suffix == ".png" else "image/gif"
                    self._send(200, cand.read_bytes(), ctype); return
            self._send(404, "avatar missing", "text/plain")
        elif self.path == "/api/health":
            self._send(200, json.dumps({"ok": True, "version": VERSION,
                                        "ears": ears_available(),
                                        "tts": tts_backend(),
                                        "voice": chosen_voice_summary(),
                                        "mic": mic_status()}),
                       "application/json")
        else:
            self._send(404, "not found", "text/plain")
    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        if self.path == "/api/chat":
            out = handle_text(body.get("text", ""))
        elif self.path == "/api/talk":
            out = talk_reply()
        else:
            self._send(404, "not found", "text/plain"); return
        self._send(200, json.dumps(out), "application/json")

def make_server(port=0):
    # 127.0.0.1 ONLY: never reachable from the network.
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)

def main():
    import webbrowser
    server = make_server(0)  # free port, printed below
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    print("=" * 56, flush=True)
    print(f"Nantu {VERSION}", flush=True)
    print(f"Open in your browser: {url}", flush=True)
    print(f"Ears installed: {ears_available()}   Mouth: {tts_backend()}",
          flush=True)
    print(chosen_voice_summary(), flush=True)
    _mic = mic_status()
    print(_mic["summary"], flush=True)
    for _r in _mic["inputs"]:
        print(f"  input device {_r['index']}: {_r['name']} "
              f"({_r['input_channels']} ch)", flush=True)
    if not _mic["available"]:
        print(mic_fix_message(), flush=True)
    print("Keep this terminal open. Ctrl+C here stops only the window,",
          flush=True)
    print("never the runner. Typing works now; Talk needs setup_voice.py",
          flush=True)
    print("=" * 56, flush=True)
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nNantu window closed. Runner untouched.", flush=True)

if __name__ == "__main__":
    if "--self-test" in sys.argv:
        assert classify("hello Nantu") == "chat"
        # Dec 28 dumb-chat regressions: news MUST browse
        for q in ("can u quickly check YouTube and tell me what's "
                  "going on in India currently?",
                  "check global media news and tell me what "
                  "significant happened yesterday in INDIA",
                  "can u check latest news about India and tell me "
                  "what happened in last 2 days",
                  "how about today? any news on India - Bangladesh "
                  "relationship",
                  "can u now check the latest news on India - "
                  "Bangladesh relationship and let me know what "
                  "happened in last 2 days?"):
            assert classify(q) == "task", q
            _t = task_for(q)
            assert _t["action"] == "crawl", _t
            assert "bing.com/news" in _t["url"], _t
            assert _t["chat_question"] == q
        assert "2026" in brain_identity()
        assert "second person" in brain_identity()
        # result_text: runner stdout, never bare Task done
        assert result_text({"status": "done", "stdout": "hello\n"}) == "hello"
        assert "no details" in result_text({"status": "done", "stdout": ""})
        assert "failed" in result_text(
            {"status": "failed", "reason": "browse failed: x"})
        _bt = {"action": "browse", "chat_question": "india news"}
        _br = result_text({"status": "done", "stdout": ""}, _bt)
        assert "empty page" in _br and _br != "Task done."
        # v4 loop regression (Pinaki exact sentence, typos kept):
        # "check internet" + news question MUST browse, not canned.
        _exact = ("hi Nantu. can u check internet. an tell me about "
                  "the latest news on India - Bangladesh relation ?")
        assert has_topic_question(_exact)
        assert canned_reply(_exact) is None, canned_reply(_exact)
        assert classify(_exact) == "task"
        _et = task_for(_exact)
        assert _et["action"] == "browse", _et
        assert "India" in _et["url"] and "Bangladesh" in _et["url"], _et
        # canned corrections: pure correction only, never opposite
        assert "Playwright" in canned_reply(
            "no u need to check internet on ur own")
        assert "no longer" not in canned_reply(
            "u have playwright to crawl through webs")
        assert "voice_whisper_model" in canned_reply(
            "can u fine tune ur listening skill ?")
        assert canned_reply("speak?") != "Pinaki can speak"
        assert "dropped" in canned_reply("no. drop all these tasks")
        assert clean_reply("Confirmed, Pinaki has confirmed x") \
            .startswith("you confirmed")
        assert classify("inventory the drive") == "task"
        assert needs_confirm("copy x.jpg and delete the original")
        t = task_for("copy IMG_1.jpg and delete it")
        assert t["action"] == "copy_file" and t["delete_source_after_verify"]
        assert tts_backend() in ("pyttsx3", "fallback-darwin",
                                 "fallback-windows", "fallback-linux")
        # destructive flow: confirm prompt, then cancel drops NO task
        before = set(INBOX.glob("*.json")) if INBOX.exists() else set()
        out = handle_text("copy IMG_9.jpg and delete the original")
        assert out["status"] == "Waiting for yes", out
        out = handle_text("no")
        assert "Cancelled" in out["reply"], out
        after = set(INBOX.glob("*.json")) if INBOX.exists() else set()
        assert before == after, "cancelled destructive task was dropped!"
        # mic picker: default -1 (Pinaki's error) -> first real input
        class _FakeSD:
            class default: device = (-1, 2)
            @staticmethod
            def query_devices():
                return [{"name": "Speakers", "max_input_channels": 0},
                        {"name": "Mac mini Microphone",
                         "max_input_channels": 1},
                        {"name": "USB Headset", "max_input_channels": 2}]
        _st = mic_status(_FakeSD)
        assert _st["available"] and _st["chosen"]["index"] == 1, _st
        assert "Mac mini Microphone" in _st["summary"], _st
        class _NoMicSD:
            class default: device = (-1, 0)
            @staticmethod
            def query_devices():
                return [{"name": "Speakers", "max_input_channels": 0}]
        assert mic_status(_NoMicSD)["available"] is False
        assert "microphone" in mic_fix_message().lower()
        # male voice default, cross-platform names
        class _V:
            def __init__(self, name, gender=""):
                self.id = "id-" + name; self.name = name; self.gender = gender
        assert pick_voice([_V("Samantha"), _V("Alex")], "male").name == "Alex"
        assert pick_voice([_V("Zira"), _V("David")], "male").name == "David"
        assert pick_voice([_V("Samantha"), _V("Daniel")], "").name == "Daniel"
        assert pick_voice([_V("Samantha"), _V("Alex")], "samantha").name == "Samantha"
        assert "he/him" in brain_identity() and "never she/her" in brain_identity()
        # VAD: pause stops, mid-speech does not, cap stops
        assert vad_should_stop(3.0, 0.5, 1.7) is True
        assert vad_should_stop(3.0, 0.5, 2.9) is False
        assert vad_should_stop(12.0, None, 0.0) is True
        assert vad_should_stop(5.0, None, 0.0) is False
        # gain normalize weak mic, cap gain
        assert max(abs(v) for v in normalize_audio([100, -200, 50])) == 4000
        assert normalize_audio([0, 0]) == [0, 0]
        assert max(normalize_audio([30000])) == 30000
        # live server check on a free localhost port
        import urllib.request as u
        srv = make_server(0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        page = u.urlopen(base + "/", timeout=5).read().decode()
        for needle in ('src="/avatar.png"', "Type here:", "Talk to Nantu",
                       "Nantu — Bantu's little brother", VERSION):
            assert needle in page, needle
        avatar = u.urlopen(base + "/avatar.png", timeout=5).read()
        assert len(avatar) > 1000, len(avatar)
        req = u.Request(base + "/api/chat",
                        data=json.dumps({"text": "hello Nantu"}).encode(),
                        headers={"Content-Type": "application/json"})
        chat = json.loads(u.urlopen(req, timeout=30).read())
        assert chat["reply"], chat  # Ollama reply or graceful error
        req = u.Request(base + "/api/talk", data=b"{}",
                        headers={"Content-Type": "application/json"})
        talk = json.loads(u.urlopen(req, timeout=30).read())
        assert talk["reply"], talk  # heard text or setup instruction
        srv.shutdown()
        print("version =", VERSION)
        print("tts_backend =", tts_backend(), "ears =", ears_available())
        print("chat reply =", chat["reply"][:120])
        print("talk reply =", talk["reply"][:120])
        print("voice web self-test OK")
    else:
        main()
