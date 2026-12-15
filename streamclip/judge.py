"""The AI judge: decides if a moment is worth posting and writes its title.

Works with any OpenAI-compatible endpoint (Gemini, Groq, Ollama, ...).

Why it used to "not work": gemini-2.5-flash was shut down by Google on
16 Oct 2026, so every call failed and every clip came back unjudged
(score 0) -- and unjudged clips are never auto-posted. Now:

* several models are tried in order (judge.model, then judge.fallback_models).
  A model that is gone (404) or out of daily quota (429) is skipped and the
  next one is used, so one dead model can't silently switch the judge off;
* the AI also sees a few still frames from the clip (Gemini can read images),
  so it knows what actually happened in the game, not only what was said;
* the AI first writes down what happens and why it is funny, THEN scores it
  and writes 3 hook titles from that understanding (not a quote of the
  streamer's words);
* every failure is kept in STATUS and shown on the dashboard, and a clip the
  AI could not judge says so on its card instead of pretending.
"""
import base64
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

from .hub import hub

DEFAULT_CONTEXT = (
    "Fortnite (Chapter 8 battle royale shooter game): building/box fights, edit "
    "plays, snipes, squad comms, fall-damage/storm chokes, third-party chaos, "
    "absurd bugs/items, and live streamer reactions for Shorts/Reels/TikTok."
)

TITLE_RULES = (
    "TITLE RULES (most important part):\n"
    "- The title is the HOOK shown on the video. 2 to 5 words. It must make "
    "someone stop scrolling.\n"
    "- Base it on your understanding of the situation: the irony, the payoff, "
    "the choke, or the joke. Do NOT just copy random words the player said.\n"
    "- Good examples: \"WRONG EDIT BRO\", \"FORGOT HE HAD NO MATS\", \"FALL DAMAGE "
    "GOT HIM\", \"WAIT FOR THE SNIPE\", \"INSTANT KARMA\", \"ZERO HP MIRACLE\", "
    "\"WORST SQUAD TEAMMATE\".\n"
    "- Bad examples: \"OH MY GOD BRO\" (a raw quote), \"FUNNY MOMENT\", "
    "\"CRAZY CLIP\", \"FORTNITE CLIP\" (generic), anything with hashtags, "
    "emoji or the streamer's name.\n"
    "- Write 3 different titles (different angles), then pick the best one."
)

CAPTION_RULES = (
    "CAPTION RULES: also write the text that goes UNDER the post on Facebook, "
    "Instagram, YouTube Shorts, and TikTok. 1-2 short sentences (max ~150 characters) "
    "that set up the moment or add a funny angle and make people want to watch / comment "
    "(a question works well). Natural, not cringe. At most one emoji. NO "
    "hashtags in the caption and don't just repeat the title."
)

SYSTEM = (
    "You are a sharp short-form editor picking Fortnite (shooter game) moments "
    "for Reels, YouTube Shorts, and TikTok. You get: a speech transcript with "
    "timestamps in seconds, optional Twitch chat with timestamps, and still "
    "frames from the gameplay/facecam.\n\n"
    "Work in this order:\n"
    "1. Understand what actually happens in Fortnite on screen and in voice/chat.\n"
    "2. Score fairly (0-10) — don't be overly harsh:\n"
    "   - 0-4: Dead air, menus/lobby waiting, or completely uneventful looting.\n"
    "   - 5-6: Average gameplay or mild banter, watchable but nothing standout.\n"
    "   - 7: Good entertaining clip — funny moment, solid reaction, nice snipe/clutch, "
    "good squad banter, or clean fail worth keeping.\n"
    "   - 8-10: Great/viral clip — hilarious fail or choke, comedy gold comms, big clutch "
    "reaction, insane shot, or chaotic moment people will rewatch and share.\n"
    "3. Set \"funny\": true if the clip is comedic, absurd, embarrassing, or a funny fail/karma "
    "moment; false if it's a serious/skill clip or not funny.\n"
    "4. Pick the exact clip length (10 to 60 seconds): start on the setup and STOP right "
    "after the payoff or reaction.\n"
    "5. Write the hook titles and post caption.\n"
    "6. SOUND EFFECTS RULE: ONLY add sfx_cues when \"funny\" is TRUE and a sound makes the "
    "joke/fail funnier (max 2 cues, using ONLY \"sfx_22\" BOOM for shocking/dumb/karma hits "
    "or \"sfx_29\" FAAHHH for fails/cringe/disappointed reactions). If \"funny\" is false, "
    "return \"sfx_cues\": [].\n\n"
    + TITLE_RULES + "\n\n" + CAPTION_RULES + "\n\n"
    "Reply with ONLY a JSON object, keys in this order:\n"
    '{"what_happens": "2-3 sentences", "why_it_works": "1 sentence", '
    '"funny": true|false, "clip": true|false, "score": 0-10, "start": seconds, "end": seconds, '
    '"sfx_cues": [{"time": seconds, "sfx": "sfx_22"|"sfx_29"}], '
    '"tags": ["fortnite", "fortnitechapter8", "gaming"], '
    '"titles": ["title 1", "title 2", "title 3"], "title": "the best of the 3", '
    '"caption": "post caption, no hashtags", '
    '"reason": "one short sentence explaining the score"}'
)

RETITLE_SYSTEM = (
    "You write the on-screen hook title for a vertical Fortnite (shooter game) short. "
    "You get the transcript with timestamps, chat, and still frames. "
    "First understand what happens and why it is funny or interesting, then "
    "write titles and caption.\n\n" + TITLE_RULES + "\n\n" + CAPTION_RULES + "\n\n"
    "Reply with ONLY a JSON object: "
    '{"what_happens": "2-3 sentences", "titles": ["t1", "t2", "t3", "t4", "t5"], '
    '"title": "the best one", "tags": ["fortnite", "fortnitechapter8"], "caption": "post caption, no hashtags"}'
)

SPEECH_SYSTEM = (
    "You scan a live Fortnite (shooter game) streamer's speech for entertaining, "
    "funny, hype, or quotable moments worth clipping into a short.\n"
    "Score 0-4 only for dull dead air, plain thanking subs, or routine callouts with zero energy.\n"
    "Score 7-10 for funny lines, jokes, comedic rage/fails, hype clutch reactions, or entertaining banter.\n"
    "Reply with ONLY a JSON object: "
    '{"score": 0-10, "moment_end": seconds when the moment ends, '
    '"why": "one short sentence"}'
)

# ---------------------------------------------------------------- status
_status_lock = threading.Lock()
STATUS = {"ok_at": None, "model": None, "error": None, "error_at": None,
          "calls": 0, "failures": 0}
_exhausted = {}          # model -> unix time its daily quota resets
_dead = {}               # model -> retry after (it answered "not found")


def _set_status(**kw):
    with _status_lock:
        STATUS.update(kw)


def status(cfg):
    """For the dashboard."""
    with _status_lock:
        s = dict(STATUS)
    s["available"] = available(cfg)
    s["models"] = models(cfg)
    s["key_env"] = cfg["judge"].get("api_key_env", "")
    now = time.time()
    s["out_of_quota"] = [m for m, t in _exhausted.items() if t > now]
    s["unavailable"] = [m for m, t in _dead.items() if t > now]
    return s


def models(cfg):
    j = cfg["judge"]
    out = [j["model"]] + list(j.get("fallback_models") or [])
    seen, uniq = set(), []
    for m in out:
        if m and m not in seen:
            seen.add(m)
            uniq.append(m)
    return uniq


def _next_pacific_midnight():
    # Gemini daily quotas reset at midnight Pacific time (UTC-8, or -7 in summer).
    now = datetime.now(timezone.utc) - timedelta(hours=8)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return (nxt + timedelta(hours=8)).timestamp()


# ---------------------------------------------------------------- helpers
def short_title(title, max_words=5):
    """2-5 words: strip quotes/hashtags/emoji, cut to max_words."""
    t = re.sub(r"#\w+", " ", str(title))
    t = re.sub(r"[^\w\s'!?\-]", " ", t)          # drops emoji, quotes, : ; , .
    words = t.split()[:max_words]
    return " ".join(words).strip(" -'")


def _fallback_title(transcript, channel):
    text = transcript.strip()
    if text:
        first = re.split(r"(?<=[.!?])\s", text)[0]
        t = short_title(first, 4)
        if t:
            return t
    return short_title(f"{channel} just went off")


def timed_transcript(words, every=4.0):
    """'[0] first words / [4] next words ...' so the AI can name times."""
    lines, cur, cur_t = [], [], None
    for w in words:
        if cur_t is None:
            cur_t = w.start
        cur.append(w.text)
        if w.end - cur_t >= every or w.text[-1:] in ".?!":
            lines.append(f"[{cur_t:.0f}] {' '.join(cur)}")
            cur, cur_t = [], None
    if cur:
        lines.append(f"[{cur_t:.0f}] {' '.join(cur)}")
    return "\n".join(lines)


def _providers(cfg, speech=False):
    """Return ordered list of (base_url, key, model_list, is_local) providers.

    Tries the primary provider (e.g. OpenRouter) first, then falls back to
    Gemini (GEMINI_API_KEY / GOOGLE_API_KEY) automatically if OpenRouter quota
    or tokens run out.
    """
    from . import config
    j = cfg["judge"]
    out = []
    prim_key = config.env(j.get("api_key_env", "")) if j.get("api_key_env") else ""
    prim_url = j["base_url"]
    prim_local = "localhost" in prim_url or "127.0.0.1" in prim_url
    prim_models = list(j.get("speech_models") or []) if speech else models(cfg)
    if not prim_models:
        prim_models = models(cfg)
    if prim_key or prim_local:
        out.append((prim_url, prim_key, prim_models, prim_local))

    gem_env = j.get("gemini_api_key_env", "GEMINI_API_KEY")
    gem_url = j.get("gemini_base_url", "https://generativelanguage.googleapis.com/v1beta/openai/")
    gem_models = list(j.get("gemini_speech_models" if speech else "gemini_models") or ["gemini-3.5-flash", "gemini-3.5-flash-lite"])
    gem_keys = []
    for k in (config.env(gem_env), config.env("GEMINI_API_KEY"), config.env("GOOGLE_API_KEY")):
        if k and k not in gem_keys:
            gem_keys.append(k)
    for k in re.split(r"[\s,;]+", str(j.get("extra_gemini_keys") or "")):
        k = k.strip()
        if k and k not in gem_keys:
            gem_keys.append(k)
    if "generativelanguage" not in prim_url:
        for gk in gem_keys:
            out.append((gem_url, gk, gem_models, False))
    elif len(gem_keys) > 1:
        for gk in gem_keys:
            if gk != prim_key:
                out.append((gem_url, gk, gem_models, False))
    return out


def available(cfg):
    return bool(_providers(cfg))


def grab_frames(video, times, width=512):
    """JPEG frames (base64) at the given seconds. Skips any that fail."""
    out = []
    for t in times:
        try:
            r = subprocess.run(
                ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                 "-ss", f"{max(t, 0):.2f}", "-i", str(video), "-frames:v", "1",
                 "-vf", f"scale={width}:-2", "-q:v", "6",
                 "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
                capture_output=True, timeout=30)
            if r.returncode == 0 and len(r.stdout) > 1000:
                out.append((t, base64.b64encode(r.stdout).decode()))
        except Exception:
            pass
    return out


def frame_times(duration, n=6):
    if duration <= 0 or n <= 0:
        return []
    step = duration / (n + 1)
    return [round(step * (i + 1), 1) for i in range(n)]


def _user_content(prompt, frames):
    if not frames:
        return prompt
    parts = [{"type": "text", "text": prompt},
             {"type": "text", "text": "Still frames from the footage:"}]
    for t, b64 in frames:
        parts.append({"type": "text", "text": f"Frame at {t:.0f} s:"})
        parts.append({"type": "image_url",
                      "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    return parts


def _err_text(r):
    try:
        body = r.json()
        if isinstance(body, list) and body:
            body = body[0]
        err = body.get("error", body) if isinstance(body, dict) else {}
        msg = err.get("message") if isinstance(err, dict) else None
        return (msg or r.text or "")[:240].replace("\n", " ")
    except Exception:
        return (r.text or "")[:240].replace("\n", " ")


def _parse_json(content):
    if isinstance(content, list):      # some servers return content parts
        content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    if not content:
        return None
    content = re.sub(r"```(?:json)?", "", content)
    m = re.search(r"\{.*\}", content, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        # trailing commas are the usual culprit
        try:
            return json.loads(re.sub(r",\s*([}\]])", r"\1", m.group(0)))
        except json.JSONDecodeError:
            return None


def _ask(cfg, system, prompt, channel="", frames=None, effort=None, model_list=None):
    """One judgement, trying each provider & model in turn.

    Returns (data, None) on success or (None, "why it failed")."""
    providers = _providers(cfg, speech=(model_list is not None))
    if not providers:
        return None, "No AI API key configured."
    errors = []
    _set_status(calls=STATUS["calls"] + 1)

    for p_idx, (base_url, key, p_models, _local) in enumerate(providers):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if "openrouter.ai" in base_url:
            headers.update({"HTTP-Referer": "https://streamclip.local", "X-Title": "streamclip"})
        url = base_url.rstrip("/") + "/chat/completions"
        gemini = "generativelanguage" in base_url
        has_backup = p_idx + 1 < len(providers)
        use_models = (model_list if (p_idx == 0 and model_list) else p_models)

        for model in use_models:
            key_tag = key[-6:] if key else "local"
            cache_k = f"{base_url}::{key_tag}::{model}"
            if _exhausted.get(cache_k, 0) > time.time():
                errors.append(f"{model}: out of daily quota")
                continue
            if _dead.get(cache_k, 0) > time.time():
                errors.append(f"{model}: model not available")
                continue
            # Optional extras are dropped one by one if the server rejects them.
            opts = {"frames": bool(frames), "json": True, "effort": bool(gemini and effort)}
            tries = 0
            key_bad = False
            while tries < 6:
                tries += 1
                body = {"model": model, "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": _user_content(prompt, frames if opts["frames"] else None)}]}
                if opts["json"]:
                    body["response_format"] = {"type": "json_object"}
                if opts["effort"]:
                    body["reasoning_effort"] = effort
                if not gemini:
                    body["temperature"] = 0.4
                try:
                    r = requests.post(url, json=body, headers=headers, timeout=120)
                except requests.RequestException as e:
                    errors.append(f"{model}: {e.__class__.__name__}")
                    if tries >= 3:
                        break
                    time.sleep(4)
                    continue

                if r.status_code == 200:
                    try:
                        content = r.json()["choices"][0]["message"].get("content")
                    except Exception:
                        content = None
                    data = _parse_json(content)
                    if data is not None:
                        _set_status(ok_at=time.time(), model=model, error=None)
                        return data, None
                    errors.append(f"{model}: reply was not JSON")
                    if tries >= 3:
                        break
                    continue

                text = _err_text(r)
                low = text.lower()
                if ("api key" in low and ("not valid" in low or "invalid" in low or "expired" in low)) \
                        or r.status_code == 402 \
                        or (r.status_code in (401, 403) and "permission" not in low and "model" not in low):
                    msg = f"the API key was rejected ({r.status_code}): {text}"
                    hub.log(f"AI judge ({'Gemini backup' if gemini else 'primary'}): {msg}", channel, "warn" if has_backup else "error")
                    if has_backup:
                        errors.append(f"{model}: {msg[:80]}")
                        key_bad = True
                        break
                    _set_status(error=msg, error_at=time.time(), failures=STATUS["failures"] + 1)
                    return None, msg
                if r.status_code == 404 or "not found" in low or "no longer available" in low \
                        or ("is not supported" in low and "model" in low):
                    errors.append(f"{model}: model not available")
                    _dead[cache_k] = time.time() + 6 * 3600
                    hub.log(f"AI judge: model {model} is not available, trying the next one", channel, "warn")
                    break
                if r.status_code == 429:
                    if "day" in low or "perday" in low.replace(" ", ""):
                        _exhausted[cache_k] = _next_pacific_midnight()
                        errors.append(f"{model}: daily free quota used up")
                        hub.log(f"AI judge: {model} used up today's free quota, trying the next model", channel, "warn")
                        break
                    errors.append(f"{model}: rate limited")
                    if tries >= 3:
                        break
                    time.sleep(12 * tries)
                    continue
                if r.status_code == 400:
                    if opts["frames"]:
                        opts["frames"] = False
                        continue
                    if opts["effort"]:
                        opts["effort"] = False
                        continue
                    if opts["json"]:
                        opts["json"] = False
                        continue
                errors.append(f"{model}: HTTP {r.status_code} {text[:120]}")
                if r.status_code >= 500 and tries < 3:
                    time.sleep(5)
                    continue
                break
            if key_bad:
                break

    msg = "; ".join(errors[-4:]) or "no model answered"
    hub.log(f"AI judge failed: {msg}", channel, "error")
    _set_status(error=msg, error_at=time.time(), failures=STATUS["failures"] + 1)
    return None, msg


def clean_tags(raw, limit=5):
    out, seen = [], set()
    for item in (raw or []):
        t = re.sub(r"[^a-zA-Z0-9_]", "", str(item).lstrip("#").strip().lower())
        if len(t) >= 2 and t not in seen:
            seen.add(t)
            out.append(t)
        if len(out) >= limit:
            break
    return out


def clean_caption(text):
    """The AI's caption without hashtags (the fixed tags are added at post time)."""
    t = re.sub(r"#\w+", "", str(text or ""))
    return re.sub(r"[ \t]+", " ", t).strip()[:400]


def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _context(cfg):
    return (cfg["judge"].get("context") or DEFAULT_CONTEXT).strip()


def _chat_lines(chat_sample, t0, limit=60):
    """Chat with times on the transcript's timeline (t0 = recording start)."""
    if len(chat_sample) > limit:                 # spread evenly over the clip
        step = len(chat_sample) / limit
        chat_sample = [chat_sample[int(i * step)] for i in range(limit)]
    lines = []
    for ts, u, t in chat_sample:
        rel = f"[{ts - t0:.0f}] " if t0 else ""
        lines.append(f"{rel}{u}: {t[:120]}")
    return "\n".join(lines)


def _prompt(cfg, channel, spike, words, chat_sample, hype, t0, length):
    hype_line = ", ".join(f"{t} x{c}" for t, c in hype) or "none"
    timed = timed_transcript(words) if words else "(no speech detected)"
    if spike.count:
        rel = f" around {spike.time - t0:.0f} s" if t0 else ""
        trigger = (f"Chat exploded{rel}: {spike.count} messages in 20 s, "
                   f"{spike.ratio:.1f}x this streamer's normal.\n")
    elif spike.ratio == 0 and spike.time and t0:
        trigger = (f"Picked from the streamer's speech (or by hand), the moment is "
                   f"around {spike.time - t0:.0f} s.\n")
    else:
        trigger = "Picked from the streamer's speech or by hand, not a chat spike.\n"
    return (
        f"Context: {_context(cfg)}\n\n"
        f"Streamer: {channel}\n{trigger}"
        f"Most spammed chat tokens: {hype_line}\n"
        f"The recording is {length:.0f} seconds long.\n\n"
        f"Transcript with timestamps:\n{timed}\n\n"
        f"Chat with timestamps:\n{_chat_lines(chat_sample, t0) or '(none)'}"
    )


def judge(cfg, channel, spike, transcript, chat_sample, hype, words=None,
          video=None, t0=None, length=None):
    """Full verdict for a clip. `video` = the footage the transcript belongs
    to (for frames), `t0` = its start as unix time (to place chat)."""
    fallback = {"clip": True, "score": None, "title": _fallback_title(transcript, channel), "caption": "",
                "titles": [], "what_happens": "", "reason": "",
                "judged": False, "start": None, "end": None, "sfx_cues": []}
    if not available(cfg):
        fallback["reason"] = "No AI key set, kept without an AI check."
        fallback["judge_error"] = f"no key in {cfg['judge'].get('api_key_env') or 'any variable'}"
        return fallback

    if length is None:
        length = words[-1].end if words else 0
    frames = []
    j = cfg["judge"]
    if video and j.get("send_frames", True):
        frames = grab_frames(video, frame_times(length, int(j.get("frames", 6))))
    prompt = _prompt(cfg, channel, spike, words or [], chat_sample, hype, t0, length)
    data, err = _ask(cfg, SYSTEM, prompt, channel, frames, j.get("reasoning_effort", "medium"))
    if data is None:
        fallback["reason"] = f"AI judge failed, kept for review: {err}"
        fallback["judge_error"] = err
        return fallback

    titles = [short_title(t) for t in (data.get("titles") or []) if isinstance(t, str)]
    titles = [t for t in titles if t]
    best = short_title(data.get("title", "")) or (titles[0] if titles else fallback["title"])
    if best not in titles:
        titles.insert(0, best)
    is_funny = bool(data.get("funny", False))
    cues = []
    if is_funny:
        for item in (data.get("sfx_cues") or []):
            if isinstance(item, dict) and item.get("sfx") in ("sfx_22", "sfx_29") and _num(item.get("time")) is not None:
                cues.append({"time": round(float(item["time"]), 2), "id": item["sfx"]})
        for t in (data.get("boom_times") or []):
            if _num(t) is not None:
                cues.append({"time": round(float(t), 2), "id": "sfx_22"})
    return {
        "clip": bool(data.get("clip", False)),
        "funny": is_funny,
        "score": _num(data.get("score"), 0.0),
        "title": best,
        "titles": titles[:5],
        "tags": clean_tags(data.get("tags")),
        "caption": clean_caption(data.get("caption")),
        "what_happens": str(data.get("what_happens", ""))[:600],
        "reason": str(data.get("why_it_works") or data.get("reason") or "")[:300],
        "judged": True,
        "start": _num(data.get("start")),
        "end": _num(data.get("end")),
        "sfx_cues": cues[:2],
    }


def retitle(cfg, channel, words, chat_sample, video, t0=None, length=None):
    """New title ideas for an existing clip. Returns (result, error)."""
    if not available(cfg):
        return None, "No AI key set."
    if length is None:
        length = words[-1].end if words else 0
    j = cfg["judge"]
    frames = grab_frames(video, frame_times(length, int(j.get("frames", 6)))) \
        if video and j.get("send_frames", True) else []
    from .spike import Spike
    prompt = _prompt(cfg, channel, Spike(0, 0, 0.0, 0.0), words, chat_sample, [], t0, length)
    data, err = _ask(cfg, RETITLE_SYSTEM, prompt, channel, frames, j.get("reasoning_effort", "medium"))
    if data is None:
        return None, err
    titles = [short_title(t) for t in (data.get("titles") or []) if isinstance(t, str)]
    best = short_title(data.get("title", ""))
    titles = [t for t in ([best] + titles) if t]
    uniq = list(dict.fromkeys(titles))
    return {"titles": uniq[:6], "tags": clean_tags(data.get("tags")),
            "caption": clean_caption(data.get("caption")),
            "what_happens": str(data.get("what_happens", ""))[:600]}, None


def judge_speech(cfg, channel, words):
    """Cheap scan of recent speech. Returns {'score', 'moment_end', 'why'} or None."""
    if not words or not available(cfg):
        return None
    prompt = f"Streamer: {channel}\n\nTranscript with timestamps:\n{timed_transcript(words)}"
    # The scanner asks often: give it the cheap model with the biggest free
    # quota, so the main model's daily allowance is saved for judging clips.
    data, _ = _ask(cfg, SPEECH_SYSTEM, prompt, channel, None, "low",
                   cfg["judge"].get("speech_models") or None)
    if data is None:
        return None
    return {"score": _num(data.get("score"), 0.0),
            "moment_end": _num(data.get("moment_end")),
            "why": str(data.get("why", ""))[:160]}


PICK_BEST_SYSTEM = (
    "You are a short-form video editor. Multiple clips were captured within a "
    "few minutes from the same live stream. Compare them and pick the ONE clip "
    "that is the best overall and gives the viewer the clearest, most complete "
    "context (setup + payoff, funniest reaction, best story).\n"
    "Reply with ONLY a JSON object: "
    '{"pick": 1-based index, "reason": "one short sentence why it is best"}'
)


def pick_best(cfg, channel, metas):
    """Given 2+ clip meta dicts from the same time window, return (0-based index, reason)."""
    if len(metas) <= 1:
        return 0, "only clip"
    # Fallback: highest AI score, then longest duration (more context).
    best_i = max(range(len(metas)),
                 key=lambda i: (float(metas[i].get("score") or 0), float(metas[i].get("length") or 0)))
    if not available(cfg):
        return best_i, "highest score"
    parts = [f"Streamer: {channel}\nCandidates:"]
    for idx, m in enumerate(metas, 1):
        parts.append(
            f"\n[{idx}] Title: {m.get('title')} | Score: {m.get('score')} | "
            f"Length: {m.get('length', 0)}s\n"
            f"What happens: {m.get('what_happens') or '(none)'}\n"
            f"Why it works: {m.get('reason') or '(none)'}\n"
            f"Transcript: {(m.get('transcript') or '')[:350]}"
        )
    data, _ = _ask(cfg, PICK_BEST_SYSTEM, "\n".join(parts), channel, None, "low")
    if isinstance(data, dict):
        try:
            pick = int(data.get("pick", 0)) - 1
            if 0 <= pick < len(metas):
                return pick, str(data.get("reason") or "AI picked best context")[:160]
        except (TypeError, ValueError):
            pass
    return best_i, "highest score"


FIND_VIRAL_SYSTEM = (
    "You are an expert short-form viral clip finder (like ClipForge / OpusClip). "
    "You receive a chunk of a YouTube video or Twitch VOD transcript with [seconds] timestamps, "
    "the video title, and an optional AI brief describing what the creator wants.\n\n"
    "Find the 1 to 4 MOST viral, funniest, or most shareable 15-to-60 second moments in this chunk.\n"
    "Look for: comedic fails, hilarious arguments/banter, shocking surprises, strong/controversial "
    "hot takes, clutch plays, emotional payoffs, or storytelling hooks that make people stop scrolling.\n"
    "Skip boring intros, dead air, sponsor reads, and mundane filler.\n"
    "Reply with ONLY a JSON object:\n"
    '{"moments": [{"start": start_seconds, "end": end_seconds, "score": 0-10, '
    '"funny": true|false, "title": "2-5 WORD HOOK TITLE", '
    '"summary": "1-2 sentences of what happens", '
    '"reason": "1 short sentence why people will share/watch this"}]}'
)


def find_viral_moments(cfg, channel, vid_title, timed_lines, brief="", max_moments=6):
    """Scan timed transcript lines across chunks with the AI judge pool.

    timed_lines: list of (start_sec, end_sec, text) tuples.
    Returns (moments_list, error_or_none).
    """
    if not timed_lines or not available(cfg):
        return [], "No transcript or AI key available"
    brief_txt = (brief or cfg["judge"].get("context") or DEFAULT_CONTEXT).strip()
    # Group lines into ~12-minute chunks (max ~7500 chars each) so long VODs stay accurate
    chunks, cur, cur_len, cur_t0 = [], [], 0, timed_lines[0][0]
    for s, e, txt in timed_lines:
        line = f"[{int(s)}s] {txt.strip()}"
        if cur and (s - cur_t0 > 720 or cur_len + len(line) > 7500):
            chunks.append("\n".join(cur))
            cur, cur_len, cur_t0 = [], 0, s
        cur.append(line)
        cur_len += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))

    # Evenly sample up to 4 chunks if the video is multi-hour
    if len(chunks) > 4:
        step = len(chunks) / 4
        chunks = [chunks[int(i * step)] for i in range(4)]

    found, last_err = [], None
    for idx, chunk in enumerate(chunks, 1):
        prompt = (
            f"Creator / Channel: {channel}\n"
            f"Video Title: {vid_title or '(unknown)'}\n"
            f"AI Brief / Focus: {brief_txt}\n"
            f"Part {idx} of {len(chunks)}:\n\n"
            f"Transcript with [seconds] timestamps:\n{chunk}"
        )
        data, err = _ask(cfg, FIND_VIRAL_SYSTEM, prompt, channel, None, "medium")
        if data is None:
            last_err = err
            continue
        for m in (data.get("moments") or []):
            if not isinstance(m, dict):
                continue
            s = _num(m.get("start"))
            e = _num(m.get("end"))
            if s is None or e is None or e <= s + 4:
                continue
            if e - s > 65:
                s = e - 60
            elif e - s < 12:
                s = max(0.0, s - 4)
                e = max(s + 12, e + 4)
            sc = _num(m.get("score"), 6.0)
            found.append({
                "start": round(float(s), 1),
                "end": round(float(e), 1),
                "duration": round(float(e - s), 1),
                "score": round(float(sc), 1),
                "funny": bool(m.get("funny", False)),
                "title": short_title(m.get("title") or "VIRAL MOMENT") or "VIRAL MOMENT",
                "summary": str(m.get("summary") or "")[:240],
                "reason": str(m.get("reason") or "")[:200],
            })
    # Sort highest score first and drop overlapping windows
    found.sort(key=lambda x: (x["score"], x["duration"]), reverse=True)
    picked = []
    for m in found:
        if any(not (m["end"] <= p["start"] + 5 or m["start"] >= p["end"] - 5) for p in picked):
            continue
        picked.append(m)
        if len(picked) >= max_moments:
            break
    return picked, (None if picked else last_err)


def test(cfg):
    """Connection check for the settings page: tries every provider & model
    and says which ones answer. Returns (ok, message)."""
    j = cfg["judge"]
    providers = _providers(cfg)
    if not providers:
        env = j.get("api_key_env", "")
        return False, (f"No key found. The variable {env or '(none set)'} (or GEMINI_API_KEY) is empty "
                       "in the window running streamclip. Set it (setx), close PowerShell, open a new "
                       "one and start streamclip again.")
    lines, first_ok = [], None
    for base_url, key, p_models, _local in providers:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if "openrouter.ai" in base_url:
            headers.update({"HTTP-Referer": "https://streamclip.local", "X-Title": "streamclip"})
        url = base_url.rstrip("/") + "/chat/completions"
        for model in p_models:
            body = {"model": model,
                    "messages": [{"role": "user", "content": "Reply with the single word OK."}]}
            try:
                r = requests.post(url, json=body, headers=headers, timeout=45)
            except requests.RequestException as e:
                lines.append(f"{model}: can't connect ({e.__class__.__name__})")
                continue
            if r.status_code == 200:
                lines.append(f"{model}: OK")
                first_ok = first_ok or model
                key_tag = key[-6:] if key else "local"
                cache_k = f"{base_url}::{key_tag}::{model}"
                _exhausted.pop(cache_k, None)
                _dead.pop(cache_k, None)
                continue
            hint = {400: "bad request", 401: "key rejected", 402: "out of credits",
                    403: "key not allowed for this model",
                    404: "model not found / shut down", 429: "rate limited or quota used up"
                    }.get(r.status_code, f"HTTP {r.status_code}")
            lines.append(f"{model}: {hint} — {_err_text(r)[:90]}")
    if first_ok:
        _set_status(ok_at=time.time(), model=first_ok, error=None)
        note = "" if first_ok == j["model"] else f" (your main model failed; {first_ok} will be used)"
        return True, f"Judge works with {first_ok}{note}. " + " | ".join(lines)
    return False, "No model answered. " + " | ".join(lines) + \
        f" — check model names / data policy for {j['base_url']}"
