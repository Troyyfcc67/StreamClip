"use strict";

/* ------------------------------------------------------------------ helpers */
const $ = (s, r = document) => r.querySelector(s);

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

const pad2 = n => String(n).padStart(2, "0");
const clock = t => { const d = new Date(t * 1000); return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`; };
const mmss = s => { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 60)}:${pad2(s % 60)}`; };
const num = n => (n == null ? "-" : Number(n).toLocaleString());

function ago(iso) {
  const m = Math.round((Date.now() - new Date(iso)) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  const hrs = Math.round(m / 60);
  return hrs < 24 ? `${hrs} h ago` : `${Math.round(hrs / 24)} d ago`;
}

async function api(method, url, body) {
  const r = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await r.json(); } catch (e) { /* not JSON */ }
  if (!r.ok) throw new Error((data && data.error) || `Request failed (${r.status})`);
  return data;
}

function toast(message, bad = false) {
  const t = h("div", { class: "toast" + (bad ? " bad" : "") }, message);
  $("#toasts").append(t);
  setTimeout(() => t.remove(), bad ? 7000 : 4000);
}

function isYouTube(source) {
  try {
    const host = new URL(source).hostname.toLowerCase();
    return host === "youtu.be" || host === "youtube.com" || host.endsWith(".youtube.com")
      || host === "youtube-nocookie.com" || host.endsWith(".youtube-nocookie.com");
  } catch { return false; }
}

function sourcePlayer() {
  const element = h("section", { class: "source-player", hidden: true, "aria-label": "Source video" });
  let blobUrl;
  function clear() {
    element.replaceChildren();
    element.hidden = true;
    if (blobUrl) URL.revokeObjectURL(blobUrl);
    blobUrl = null;
  }
  function show(source, start = 0, local = false) {
    clear();
    let url;
    try { url = new URL(source instanceof File ? (blobUrl = URL.createObjectURL(source)) : source, location.href); }
    catch { return; }
    const host = url.hostname.replace(/^www\./, "");
    const seconds = Math.max(0, Math.floor(start));
    let embed;
    if (isYouTube(url.href)) return;
    if (host === "twitch.tv" || host === "clips.twitch.tv") {
      const id = url.pathname.match(/^\/videos\/(\d+)/)?.[1];
      const clip = host === "clips.twitch.tv" ? url.pathname.split("/").filter(Boolean).pop()
        : url.pathname.match(/\/clip\/([\w-]+)/)?.[1];
      if (id) {
        const params = new URLSearchParams({ video: `v${id}`, parent: location.hostname,
          time: `${seconds}s`, autoplay: "true" });
        embed = `https://player.twitch.tv/?${params}`;
        url.searchParams.set("t", `${seconds}s`);
      } else if (clip && /^[\w-]+$/.test(clip)) {
        const params = new URLSearchParams({ clip, parent: location.hostname, autoplay: "true" });
        embed = `https://clips.twitch.tv/embed?${params}`;
      }
    }
    if (embed) {
      element.append(h("iframe", { src: embed, title: "Full source video", allow: "autoplay; fullscreen",
        referrerpolicy: "strict-origin-when-cross-origin", allowfullscreen: true }));
    } else if (local || /\.mp4$/i.test(url.pathname)) {
      const video = h("video", { src: url.href, controls: true, playsinline: true, preload: "metadata" });
      video.addEventListener("loadedmetadata", () => { video.currentTime = Math.min(start, video.duration || start); }, { once: true });
      element.append(video);
      video.play().catch(() => {});
    }
    if (!local && ["http:", "https:"].includes(url.protocol)) {
      element.append(h("a", { class: "act small", href: url.href, target: "_blank", rel: "noopener" }, "Open on source site"));
    }
    if (element.childElementCount) {
      element.append(h("button", { class: "act small", type: "button", onclick: clear }, "Close source player"));
    }
    element.hidden = !element.childElementCount;
  }
  return { element, show, clear };
}

const keep = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
};

const S = {
  clips: [],
  autopost: null,
  live: { running: false },
  channel: keep.get("channel", null),
  video: keep.get("video", true),
  view: null,
  viewName: "",
};

/* ------------------------------------------------------------------- chrome */
const NAV = [["live", "◉", "Live"], ["pending", "▣", "My clips"], ["approved", "✓", "Approved"], ["posted", "↗", "Posted"], ["rejected", "✕", "Rejected"], ["style", "🎨", "Style & Captions"], ["settings", "👤", "Channels"]];
let chromeSig = "";

function renderChrome() {
  const count = s => S.clips.filter(c => s === "posted" ? ["posted", "post_failed"].includes(c.status) : c.status === s).length;
  const sig = S.viewName + [count("pending"), count("approved"), count("rejected"), count("posted")].join();
  if (sig !== chromeSig) {
    chromeSig = sig;
    const nav = $("#nav");
    nav.replaceChildren(...NAV.map(([key, ico, label]) => {
      const n = ["pending", "approved", "rejected", "posted"].includes(key) ? ` (${count(key)})` : "";
      return h("a", { href: `#${key}`, title: label + n, "aria-current": key === S.viewName ? "page" : null },
        h("span", { class: "ico" }, ico), h("span", { class: "lbl" }, label + n));
    }));
    const p = count("pending");
    document.title = (p ? `(${p}) ` : "") + "streamclip";
  }
  const w = $("#watcher");
  const L = S.live;
  let cls = "off", text = "Watcher off";
  if (L.offline) { cls = "bad"; text = "Can't reach streamclip"; }
  else if (L.running) {
    const rec = L.channels.filter(c => c.state === "recording").length;
    cls = rec ? "on" : "wait";
    text = L.channels.length ? `${rec} of ${L.channels.length} recording` : "No channels";
  }
  w.className = "watcher " + cls;
  w.replaceChildren(h("span", { class: "dot" }), text);
  w.title = L.running ? "" : "Start recording with: python run.py watch";
}

/* ------------------------------------------------------------------- router */
const views = {};

// Only one video may make sound at a time: playing a clip pauses all the others.
document.addEventListener("play", e => {
  if (!(e.target instanceof HTMLVideoElement)) return;
  document.querySelectorAll("video").forEach(v => { if (v !== e.target && !v.paused) v.pause(); });
}, true);

function route() {
  const name = (location.hash || "#live").slice(1);
  S.viewName = views[name] ? name : "live";
  if (S.view && S.view.unmount) S.view.unmount();
  const root = $("#view");
  root.classList.remove("view-anim");
  root.replaceChildren();
  S.view = views[S.viewName]();
  S.view.mount(root);
  chromeSig = "";
  renderChrome();
  S.view.update();
  void root.offsetWidth;
  root.classList.add("view-anim");
}

/* -------------------------------------------------------------------- clips */
function ClipsView(status) {
  let root, grid, headSig = null;
  const cards = new Map();            // id -> {el, sig, dirty}
  const titles = { pending: "Pending review", approved: "Approved", rejected: "Rejected", posted: "Posted" };
  const inView = c => status === "posted" ? ["posted", "post_failed"].includes(c.status) : c.status === status;
  const enc = encodeURIComponent;

  async function setStatus(c, s) {
    try {
      await api("POST", `/api/clips/${enc(c.id)}`, { status: s });
      toast(s === "approved" ? "Approved" : s === "rejected" ? "Rejected" : "Moved back to pending");
      await refreshClips();
    } catch (e) { toast(e.message, true); }
  }

  async function remove(c) {
    if (!confirm(`Delete "${c.title}" permanently? This removes the video file.`)) return;
    try {
      await api("DELETE", `/api/clips/${enc(c.id)}`);
      toast("Deleted");
      await refreshClips();
    } catch (e) { toast(e.message, true); }
  }

  const fmt = s => `${Number(s).toFixed(1)} s`;

  function openClipModal(c, playOnOpen = false) {
    const dlg = h("dialog", { class: "clip-modal" });
    const rev = c.rev || 0;
    const url = `/clips/${enc(c.id)}/final.mp4?v=${rev}`;
    const busy = c.busy;
    const ap = c.autopost || {};
    const posted = n => (ap[n] || {}).ok;
    const st = { dirty: false };

    const vidEl = h("video", { controls: true, preload: "metadata", playsinline: true, src: url });
    const source = sourcePlayer();
    const uploadStatus = h("p", { class: "hint", role: "status", hidden: true });
    let uploadTimer;
    function watchUpload() {
      uploadStatus.hidden = false;
      uploadStatus.textContent = "Uploading clip…";
      uploadTimer = setInterval(async () => {
        try {
          const clips = await api("GET", "/api/clips");
          const latest = clips.find(item => item.id === c.id);
          if (!latest || latest.busy === "posting") return;
          clearInterval(uploadTimer);
          uploadStatus.textContent = latest.status === "posted" ? "Clip posted."
            : latest.busy_error || "Upload ended. Check the clip’s posting status.";
        } catch { /* Retry on the next status check. */ }
      }, 2500);
    }

    // ---- title editor
    const t = h("input", { type: "text", "aria-label": "Clip title", maxlength: "60", value: c.title });
    const chips = h("div", { class: "chips titles" });
    const renderChips = list => chips.replaceChildren(...(list || []).filter(x => x).map(x =>
      h("button", { class: "chip", type: "button", title: "Use this title", onclick: () => { t.value = x; changed(); } }, x)));
    renderChips(c.titles);
    const what = h("p", { class: "what" }, c.what_happens || "");
    const ideas = h("button", { class: "act small", type: "button", onclick: async () => {
      ideas.disabled = true; ideas.textContent = "AI is thinking…";
      try {
        const r = await api("POST", `/api/clips/${enc(c.id)}/retitle`, {});
        renderChips(r.titles);
        if (r.caption) { cap.value = r.caption; changed(); }
        if (r.what_happens) what.textContent = r.what_happens;
        toast("New title ideas — click one to use it.");
      } catch (e) { toast(e.message, true); }
      ideas.disabled = false; ideas.textContent = "✨ New AI titles";
    } }, "✨ New AI titles");

    // ---- trim editor
    const ed = c.edit || null;
    let start = ed ? ed.start : 0, end = ed ? ed.end : 0;
    const startOut = h("output", {}), endOut = h("output", {}), lenOut = h("span", { class: "hint" });
    const clamp = () => {
      const L = ed.source_len;
      start = Math.max(0, Math.min(start, L - 3));
      end = Math.max(start + 3, Math.min(end, L));
      if (end - start > 90) end = start + 90;
      startOut.value = fmt(start); endOut.value = fmt(end);
      const extraB = start, extraA = L - end;
      lenOut.textContent = `Clip is ${Math.round(end - start)} s · ${Math.round(extraB)} s before, ${Math.round(extraA)} s after`;
    };
    const nudge = (which, d) => h("button", { class: "act tiny", type: "button", onclick: () => {
      if (which === "s") start += d; else end += d;
      clamp(); changed();
    } }, (d > 0 ? "+" : "−") + Math.abs(d));

    // ---- post caption + editable hashtags
    const tag = "#" + String(c.channel || "").replace(/[^A-Za-z0-9_]/g, "").toLowerCase();
    const defaultTagList = () => {
      const base = (S.autopost && S.autopost.caption_tags) || "#fortnite #fortnitechapter8 #streamer #clips";
      const list = [];
      if (tag.length > 1 && !["#vod", "#url", "#demo"].includes(tag)) list.push(tag);
      for (const x of base.split(/\s+/)) {
        if (!x) continue;
        const t = x.startsWith("#") ? x : "#" + x;
        if (!list.some(y => y.toLowerCase() === t.toLowerCase())) list.push(t);
      }
      return list.join(" ");
    };
    const origTags = (c.custom_tags || defaultTagList()).trim();
    const cap = h("textarea", { rows: "3", maxlength: "400", "aria-label": "Post caption", placeholder: "Caption under the post (the title is used if this is empty)" });
    cap.value = c.caption || "";
    cap.addEventListener("input", changed);
    const tagInp = h("input", { type: "text", "aria-label": "Hashtags", placeholder: "#streamername #fortnite #clips", value: origTags, style: "width:100%" });
    tagInp.addEventListener("input", changed);
    const quickTags = ["#fortnite", "#fortnitechapter8", "#streamer", "#clips", "#gaming", "#funny", "#viral", "#fyp", "#shorts"];
    const tagChips = h("div", { class: "chips titles", style: "margin-top:.35rem" },
      ...quickTags.map(qt => h("button", { class: "chip", type: "button", style: "text-transform:none", onclick: () => {
        const cur = tagInp.value.split(/\s+/).filter(Boolean);
        const idx = cur.findIndex(x => x.toLowerCase() === qt.toLowerCase());
        if (idx >= 0) cur.splice(idx, 1);
        else cur.push(qt);
        tagInp.value = cur.join(" ");
        changed();
      } }, qt)));
    const saveDefTagsBtn = h("button", { class: "act tiny", type: "button", title: "Save these hashtags (excluding streamer name) as your default for all future clips", onclick: async () => {
      const parts = tagInp.value.split(/\s+/).filter(Boolean).filter(x => x.toLowerCase() !== tag);
      const val = parts.join(" ");
      saveDefTagsBtn.disabled = true;
      try {
        await api("POST", "/api/settings", { values: { autopost: { caption_tags: val } } });
        S.autopost = await api("GET", "/api/autopost");
        toast("Saved as default hashtags for future clips!");
      } catch (e) { toast(e.message, true); }
      saveDefTagsBtn.disabled = false;
    } }, "💾 Save as default");
    const capBox = h("div", { class: "caption" },
      h("span", { class: "lbl" }, "Post caption"), cap,
      h("div", { class: "row", style: "justify-content:space-between;margin:.45rem 0 .2rem" },
        h("span", { class: "lbl", style: "margin:0" }, "Hashtags (for this clip)"),
        saveDefTagsBtn),
      tagInp, tagChips);

    let pendingSfx = null;   // relative cues if user edited SFX
    let pendingSegs = null;  // relative segments if user edited Zoom Cuts
    let placement;
    const music = h("select", { class: "inp", onchange: () => { audioChanged = true; changed(); } },
      h("option", { value: "" }, "No background music"));
    const musicVolume = h("input", { type: "range", min: 0, max: 100,
      value: Math.round((c.music?.volume ?? 0.18) * 100), "aria-label": "Music volume",
      oninput: () => { audioChanged = true; changed(); } });
    const autoSfxMode = h("select", { class: "inp", "aria-label": "Automatic funny sound effects",
      onchange: changed },
      c.auto_sfx == null ? h("option", { value: "default", selected: true, disabled: true }, "Using studio setting") : null,
      h("option", { value: "on", selected: c.auto_sfx === true }, "Keep automatic effects"),
      h("option", { value: "off", selected: c.auto_sfx === false }, "Remove automatic effects"));
    const originalSfxMode = autoSfxMode.value;
    let audioChanged = false;
    let musicPreview;
    function selectCustomMusic(track) {
      if (![...music.options].some(option => option.value === track)) {
        music.append(h("option", { value: track }, "My music"));
      }
      music.value = track;
    }
    const musicFile = h("input", { type: "file", accept: "audio/*,.mp3,.wav,.m4a,.ogg",
      "aria-label": "Add your own music", onchange: async () => {
        const file = musicFile.files[0];
        if (!file) return;
        musicFile.disabled = true;
        try {
          const response = await fetch(`/api/clips/${enc(c.id)}/music`, {
            method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file,
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || "Could not import music.");
          selectCustomMusic(result.track);
          audioChanged = true;
          changed();
        } catch (error) { toast(error.message, true); }
        finally { musicFile.disabled = false; musicFile.value = ""; }
      } });
    const audioControls = c.editable ? h("div", { class: "editor-audio" },
      h("strong", {}, "Music and effects"),
      h("div", { class: "row" }, music, h("label", { class: "hint" }, "Volume ", musicVolume),
        h("button", { class: "act small", type: "button", onclick: () => {
          musicPreview?.pause();
          if (!music.value) return;
          const track = encodeURIComponent(music.value);
          musicPreview = new Audio(music.value.startsWith("custom_")
            ? `/api/clips/${enc(c.id)}/music/${track}` : `/api/music/${track}.wav`);
          musicPreview.volume = Number(musicVolume.value) / 100;
          musicPreview.play().catch(e => toast(e.message, true));
        } }, "Preview music")),
      h("label", { class: "hint" }, "Add your own music ", musicFile),
      h("label", { class: "hint" }, "Automatic funny effects ", autoSfxMode)) : null;
    if (audioControls) {
      api("GET", "/api/music").then(tracks => {
        music.append(...Object.entries(tracks).map(([id, name]) => h("option", { value: id }, name)));
        if (audioChanged) return;
        if (c.music?.track?.startsWith("custom_")) selectCustomMusic(c.music.track);
        else music.value = c.music?.track || "";
      }).catch(e => toast(e.message, true));
    }
    const addStudioEdits = body => {
      if (placement !== undefined) body.placement = placement;
      if (audioChanged) {
        body.music = { track: music.value, volume: Number(musicVolume.value) / 100 };
      }
      if (autoSfxMode.value !== originalSfxMode) {
        body.auto_sfx = autoSfxMode.value === "on";
      }
      return body;
    };

    const videoChanged = () => (
      t.value.trim() !== c.title ||
      (ed && (Math.abs(start - ed.start) > 0.01 || Math.abs(end - ed.end) > 0.01)) ||
      pendingSfx !== null ||
      pendingSegs !== null || placement !== undefined || audioChanged || autoSfxMode.value !== originalSfxMode
    );
    const metaChanged = () => (
      cap.value.trim() !== (c.caption || "").trim() ||
      tagInp.value.trim() !== origTags
    );
    const save = h("button", { class: "act go", type: "button", disabled: true, onclick: async () => {
      const body = { title: t.value, caption: cap.value, custom_tags: tagInp.value.trim() };
      if (ed) { body.start = start; body.end = end; }
      if (pendingSfx !== null) body.manual_sfx = pendingSfx;
      if (pendingSegs !== null) body.cam_segments = pendingSegs;
      addStudioEdits(body);
      save.disabled = true;
      try {
        if (!videoChanged()) {
          await api("POST", `/api/clips/${enc(c.id)}`, { caption: cap.value, custom_tags: tagInp.value.trim() });
          toast("Caption & hashtags saved.");
        } else if (c.editable) {
          await api("POST", `/api/clips/${enc(c.id)}/render`, body);
          toast("Re-rendering with all your changes…");
        } else {
          await api("POST", `/api/clips/${enc(c.id)}`, { title: t.value, caption: cap.value, custom_tags: tagInp.value.trim() });
          toast("Title & hashtags saved.");
        }
        st.dirty = false;
        await refreshClips();
        dlg.close();
      } catch (e) { toast(e.message, true); save.disabled = false; }
    } }, c.editable ? "Save & re-render" : "Save title");
    function changed() {
      st.dirty = !!(videoChanged() || metaChanged());
      save.disabled = !st.dirty || !!busy;
      save.textContent = videoChanged() && c.editable ? "Save & re-render" : "Save";
    }
    t.addEventListener("input", changed);

    let trim = null;
    if (c.editable && ed) {
      clamp();
      trim = h("div", { class: "trim" },
        h("div", { class: "trim-row" }, h("span", { class: "lbl" }, "Start"), nudge("s", -5), nudge("s", -1), startOut, nudge("s", 1), nudge("s", 5)),
        h("div", { class: "trim-row" }, h("span", { class: "lbl" }, "End"), nudge("e", -5), nudge("e", -1), endOut, nudge("e", 1), nudge("e", 5)),
        h("p", { class: "hint" }, lenOut, " · ",
          h("button", { class: "act tiny", type: "button", onclick: () => {
            vidEl.pause();
            source.show(`/clips/${enc(c.id)}/source.mp4`, start, true);
          } }, "Watch source footage"),
          (ed.ai_start != null && (ed.ai_start !== ed.start || ed.ai_end !== ed.end)) ?
            [" · ", h("a", { href: "#", onclick: e => { e.preventDefault(); start = ed.ai_start; end = ed.ai_end; clamp(); changed(); } }, "back to AI's cut")] : null));
    }

    // ---- post row (placed right at the top of the right panel so it's always visible)
    const fbDef = S.autopost ? !!S.autopost.facebook_enabled : true;
    const igDef = S.autopost ? !!S.autopost.instagram_enabled : true;
    const showYt = !S.autopost || !!(S.autopost.youtube_enabled || S.autopost.youtube_ready);
    const showTk = !!(S.autopost && (S.autopost.tiktok_enabled || S.autopost.tiktok_ready));
    const fb = h("input", { type: "checkbox", checked: fbDef && !posted("facebook"), disabled: posted("facebook") });
    const ig = h("input", { type: "checkbox", checked: igDef && !posted("instagram"), disabled: posted("instagram") });
    const yt = h("input", { type: "checkbox", checked: (S.autopost ? !!S.autopost.youtube_enabled : true) && !posted("youtube"), disabled: posted("youtube") });
    const tk = h("input", { type: "checkbox", checked: !!(S.autopost && S.autopost.tiktok_enabled) && !posted("tiktok"), disabled: posted("tiktok") });
    const ytLbl = h("label", { hidden: !showYt }, yt, "YouTube");
    const tkLbl = h("label", { hidden: !showTk }, tk, "TikTok");
    const doneAll = posted("facebook") && posted("instagram") && (!showYt || posted("youtube")) && (!showTk || posted("tiktok"));
    const postBtn = h("button", { class: "act post", type: "button", disabled: !!busy || doneAll, onclick: async () => {
      const targets = [
        fb.checked && !posted("facebook") ? "facebook" : null,
        ig.checked && !posted("instagram") ? "instagram" : null,
        !ytLbl.hidden && yt.checked && !posted("youtube") ? "youtube" : null,
        !tkLbl.hidden && tk.checked && !posted("tiktok") ? "tiktok" : null,
      ].filter(Boolean);
      if (!targets.length) return toast("Tick at least one platform first.", true);
      if (st.dirty && !confirm("You have unsaved edits. Post the CURRENT video without them?")) return;
      if (!confirm(`Post "${c.title}" publicly to ${targets.join(" + ")} now?`)) return;
      postBtn.disabled = true;
      try { await api("POST", `/api/clips/${enc(c.id)}/post`, { targets }); watchUpload(); vidEl.play().catch(() => {}); await refreshClips(); }
      catch (e) { toast(e.message, true); postBtn.disabled = false; }
    } }, doneAll ? "✓ All posted" : c.status === "post_failed" ? "Retry post" : "↗ Post now");
    const postRow = h("div", { class: "row post-row" },
      h("label", {}, fb, "Facebook"), h("label", {}, ig, "Instagram"),
      ytLbl, tkLbl, postBtn);

    if (!S.autopost) {
      api("GET", "/api/autopost").then(apData => {
        S.autopost = apData;
        if (!posted("facebook")) fb.checked = !!apData.facebook_enabled;
        if (!posted("instagram")) ig.checked = !!apData.instagram_enabled;
        const hasYt = !!(apData.youtube_enabled || apData.youtube_ready);
        ytLbl.hidden = !hasYt;
        if (!posted("youtube")) yt.checked = !!apData.youtube_enabled;
        const hasTk = !!(apData.tiktok_enabled || apData.tiktok_ready);
        tkLbl.hidden = !hasTk;
        if (!posted("tiktok")) tk.checked = !!apData.tiktok_enabled;
        const allDone = posted("facebook") && posted("instagram") && (!hasYt || posted("youtube")) && (!hasTk || posted("tiktok"));
        postBtn.disabled = !!busy || allDone;
      }).catch(() => {});
    }

    const dlUrl = `/clips/${enc(c.id)}/download?v=${rev}`;
    const fbNeeded = posted("instagram") && !posted("facebook");
    const dlBtn = h("a", { class: fbNeeded ? "act fb-dl" : "act", href: dlUrl, download: `${c.id}.mp4` },
      fbNeeded ? "⬇ Download for Facebook" : "⬇ Download");
    const copyCapBtn = h("button", { class: "act small", type: "button", onclick: async () => {
      try {
        const r = await api("GET", `/api/clips/${enc(c.id)}/caption-preview`);
        if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(r.text);
        else { const ta = h("textarea", { value: r.text }); document.body.append(ta); ta.select(); document.execCommand("copy"); ta.remove(); }
        toast("Caption + hashtags copied!");
      } catch (e) { toast(e.message, true); }
    } }, "📋 Copy caption");

    const sfxCount = () => ((pendingSfx !== null ? pendingSfx.length : (c.manual_sfx || []).length) + (c.sfx_cues || []).length);
    const segCount = () => (pendingSegs !== null ? pendingSegs.length : (c.cam_segments || []).length);
    const extraBtns = [];
    if (c.editable && c.status !== "posted") {
      const sfxBtn = h("button", { class: "act small", type: "button", disabled: !!busy, onclick: () => openSfxModal(
        c, vidEl, pendingSfx,
        relCues => {
          pendingSfx = relCues;
          const n = sfxCount();
          sfxBtn.textContent = `🔊 Sound Effects${n ? ` (${n})` : ""}`;
          changed();
        },
        async relCues => {
          pendingSfx = relCues;
          const body = { title: t.value, caption: cap.value, manual_sfx: relCues };
          if (ed) { body.start = start; body.end = end; }
          if (pendingSegs !== null) body.cam_segments = pendingSegs;
          await api("POST", `/api/clips/${enc(c.id)}/render`, addStudioEdits(body));
          toast(`Re-rendering clip with ${relCues.length} sound effect(s)…`);
          st.dirty = false;
          await refreshClips();
          dlg.close();
        }
      ) }, `🔊 Sound Effects${sfxCount() ? ` (${sfxCount()})` : ""}`);
      const segBtn = h("button", { class: "act small", type: "button", disabled: !!busy, onclick: () => openSegmentsModal(
        c, vidEl, pendingSegs,
        relSegs => {
          pendingSegs = relSegs;
          const n = segCount();
          segBtn.textContent = `🎬 Zoom Cuts${n ? ` (${n})` : ""}`;
          changed();
        },
        async relSegs => {
          pendingSegs = relSegs;
          const body = { title: t.value, caption: cap.value, cam_segments: relSegs };
          if (ed) { body.start = start; body.end = end; }
          if (pendingSfx !== null) body.manual_sfx = pendingSfx;
          await api("POST", `/api/clips/${enc(c.id)}/render`, addStudioEdits(body));
          toast(`Re-rendering clip with ${relSegs.length} zoom cut(s)…`);
          st.dirty = false;
          await refreshClips();
          dlg.close();
        }
      ) }, `🎬 Zoom Cuts${segCount() ? ` (${segCount()})` : ""}`);
      extraBtns.push(sfxBtn, segBtn);
    }
    if (c.editable) {
      extraBtns.push(h("button", { class: "act small", type: "button", onclick: () => {
        const boxes = placement || c.placement || c;
        vidEl.pause();
        openCropEditor(c.title, boxes.facecam, boxes.game_crop, boxes.facecam_out, boxes.game_out,
          (facecam, game_crop, facecam_out, game_out) => {
            placement = { facecam, game_crop, facecam_out, game_out };
            changed();
          }, `/api/clips/${enc(c.id)}/frame.png?time=${start}`);
      } }, "Position gameplay & camera"));
      if (c.placement) extraBtns.push(h("button", { class: "act small", type: "button", onclick: () => {
        placement = null; changed(); toast("Default layout selected.");
      } }, "Reset placement"));
      extraBtns.push(h("button", { class: "act small", type: "button", disabled: !!busy, onclick: async () => {
        try { await api("POST", `/api/clips/${enc(c.id)}/render`, { apply_style: true }); toast("Re-rendering with your current Style & Captions…"); await refreshClips(); dlg.close(); }
        catch (e) { toast(e.message, true); }
      } }, "🎨 Apply style"));
    }

    const revBtns = [];
    if (!["approved", "posted"].includes(c.status)) revBtns.push(h("button", { class: "act go", onclick: async () => { await setStatus(c, "approved"); dlg.close(); } }, "Approve"));
    if (!["rejected", "posted"].includes(c.status)) revBtns.push(h("button", { class: "act no", onclick: async () => { await setStatus(c, "rejected"); dlg.close(); } }, "Reject"));
    if (!["pending", "posted"].includes(c.status)) revBtns.push(h("button", { class: "act", onclick: async () => { await setStatus(c, "pending"); dlg.close(); } }, "Back to pending"));
    if (c.status === "rejected") revBtns.push(h("button", { class: "act no", onclick: async () => { await remove(c); dlg.close(); } }, "Delete"));

    const unlockBtn = busy ? h("button", { class: "act small no", type: "button", onclick: async () => {
      try { await api("POST", `/api/clips/${enc(c.id)}/unlock`, {}); toast("Clip unlocked."); await refreshClips(); dlg.close(); }
      catch (e) { toast(e.message, true); }
    } }, "🔓 Unlock stuck " + busy) : null;
    const busyNote = busy ? h("div", { class: "row note" },
      h("span", {}, busy === "posting" ? "Currently posting in background…" : "Currently rendering…"),
      unlockBtn) : null;

    const rightCol = h("div", { class: "clip-modal-side" },
      busyNote,
      postRow,
      what,
      h("div", { class: "editor", style: "border-top:0;margin-top:0;padding-top:0" },
        t, chips, h("div", { class: "row" }, ideas), capBox, trim, h("div", { class: "row" }, save)),
      audioControls,
      extraBtns.length ? h("div", { class: "row" }, extraBtns) : null,
      h("div", { class: "row" }, revBtns),
      c.transcript ? h("details", {}, h("summary", {}, "Transcript"), h("p", {}, c.transcript)) : null);
    if (busy) {
      rightCol.querySelectorAll("button, input, textarea").forEach(x => {
        if (x !== unlockBtn) x.disabled = true;
      });
    }

    dlg.append(
      h("div", { class: "clip-modal-head" },
        h("h2", {}, `${c.channel} · ${c.length ? Math.round(c.length) + " s" : ""}`),
        h("button", { class: "act small", type: "button", onclick: () => dlg.close() }, "✕ Close")),
      h("div", { class: "clip-modal-grid" },
        h("div", { class: "clip-modal-vid" },
          vidEl,
          h("div", { class: "row", style: "margin-top:.6rem" }, dlBtn, copyCapBtn,
            (c.has_original || (c.source_url && !isYouTube(c.source_url))) ? h("button", { class: "act small", type: "button", onclick: () => {
              vidEl.pause();
              if (c.has_original) source.show(`/clips/${enc(c.id)}/original.mp4`, 0, true);
              else source.show(c.source_url);
            } }, "Watch full video") : null),
          uploadStatus, source.element),
        rightCol));
    dlg.addEventListener("close", () => {
      clearInterval(uploadTimer); vidEl.pause(); musicPreview?.pause(); source.clear(); dlg.remove();
    });
    document.body.append(dlg);
    dlg.showModal();
    if (busy === "posting") watchUpload();
    if (playOnOpen) vidEl.play().catch(() => {});
  }

  function card(c) {
    const st = { dirty: false };
    const rev = c.rev || 0;
    const url = `/clips/${enc(c.id)}/final.mp4?v=${rev}`;
    const busy = c.busy;
    const ap = c.autopost || {};
    const posted = n => (ap[n] || {}).ok;

    const badges = [];
    if ((c.judged || (c.judged === undefined && c.score)) && c.score != null) badges.push(h("span", { class: "badge " + (c.score >= 8 ? "good" : c.score >= 6 ? "mid" : "low"), title: "AI score out of 10" }, `AI ${c.score}`));
    else badges.push(h("span", { class: "badge bad", title: c.judge_error || "" }, "No AI check"));
    if (posted("facebook")) badges.push(h("span", { class: "badge good" }, "✓ Facebook"));
    if (posted("instagram")) badges.push(h("span", { class: "badge good" }, "✓ Instagram"));
    if (posted("youtube")) badges.push(h("span", { class: "badge good" }, "✓ YouTube"));
    if (posted("tiktok")) badges.push(h("span", { class: "badge good" }, "✓ TikTok"));
    if (c.status === "post_failed") badges.push(h("span", { class: "badge bad" }, "Post failed"));

    const dlUrl = `/clips/${enc(c.id)}/download?v=${rev}`;
    const fbNeeded = posted("instagram") && !posted("facebook");
    const dlBtn = h("a", { class: fbNeeded ? "act small fb-dl" : "act small", href: dlUrl, download: `${c.id}.mp4` },
      fbNeeded ? "⬇ Download for FB" : "⬇ Download");

    const enabledTargets = () => {
      const a = S.autopost;
      const list = [];
      if (!a || a.facebook_enabled) list.push("facebook");
      if (!a || a.instagram_enabled) list.push("instagram");
      if (a ? a.youtube_enabled : true) list.push("youtube");
      if (a && a.tiktok_enabled) list.push("tiktok");
      return list.filter(p => !posted(p));
    };
    const remTargets = enabledTargets();

    const actions = [
      h("button", { class: "act small go", type: "button", onclick: () => openClipModal(c) }, "✂ Edit & Post"),
    ];
    if (!busy && remTargets.length) {
      actions.push(h("button", { class: "act small post", type: "button", onclick: async () => {
        const targets = enabledTargets();
        if (!targets.length) return toast("All enabled platforms are already posted.");
        if (!confirm(`Post "${c.title}" publicly to ${targets.join(" + ")} now?`)) return;
        try {
          await api("POST", `/api/clips/${enc(c.id)}/post`, { targets });
          openClipModal({ ...c, busy: "posting" }, true);
          await refreshClips();
        }
        catch (e) { toast(e.message, true); }
      } }, c.status === "post_failed" ? "↻ Retry post" : "↗ Post"));
    } else if (busy === "posting") {
      actions.push(h("button", { class: "act small no", type: "button", onclick: async () => {
        try { await api("POST", `/api/clips/${enc(c.id)}/unlock`, {}); toast("Clip unlocked."); await refreshClips(); }
        catch (e) { toast(e.message, true); }
      } }, "🔓 Unlock"));
    }
    if (!["approved", "posted"].includes(c.status)) actions.push(h("button", { class: "act small", onclick: () => setStatus(c, "approved") }, "Approve"));
    if (!["rejected", "posted"].includes(c.status)) actions.push(h("button", { class: "act small no", onclick: () => setStatus(c, "rejected") }, "Reject"));
    actions.push(dlBtn);
    if (c.status === "rejected") actions.push(h("button", { class: "act small no", onclick: () => remove(c) }, "Delete"));

    const errs = [];
    if (c.busy_error) errs.push(h("p", { class: "err" }, c.busy_error));
    for (const n of ["facebook", "instagram", "youtube", "tiktok"]) if (ap[n] && !ap[n].ok && ap[n].error) errs.push(h("p", { class: "err" }, `${n}: ${ap[n].error}`));
    if (!c.judged && c.judge_error) errs.push(h("p", { class: "err" }, `AI judge: ${c.judge_error}`));

    const vidEl = h("video", { controls: true, preload: "metadata", playsinline: true, src: url });
    const el = h("article", { class: "clip" + (busy ? " is-busy" : "") },
      h("div", { class: "vid" },
        vidEl,
        busy ? h("div", { class: "busy-over" }, busy === "posting" ? "Posting…" : "Rendering your edit…") : null),
      h("div", { class: "badges" }, badges),
      h("div", { class: "meta" },
        h("span", {}, c.ratio ? `${c.channel}, chat ${c.ratio}x` : `${c.channel}, speech / manual`),
        h("span", {}, `${ago(c.created)}, ${c.length ? Math.round(c.length) + " s, " : ""}${c.size_mb} MB`)),
      h("h3", { class: "clip-title", title: "Click to open editor", onclick: () => openClipModal(c) }, c.title),
      c.what_happens ? h("p", { class: "what-short" }, c.what_happens) : null,
      errs,
      h("div", { class: "row" }, actions));
    return { el, st };
  }

  const cardSig = c => {
    const ap = S.autopost ? [S.autopost.facebook_enabled, S.autopost.instagram_enabled, S.autopost.youtube_enabled, S.autopost.tiktok_enabled] : null;
    return JSON.stringify([c.rev, c.busy, c.busy_error, c.status, c.title, c.titles, c.caption, c.custom_tags, c.autopost, c.score, c.judged, c.edit, c.manual_sfx, c.cam_segments, ap]);
  };

  function render(list) {
    const head = `${status}|${list.length}`;
    if (head !== headSig) {
      headSig = head;
      const extra = [];
      if (status === "approved" && list.length) {
        extra.push(h("a", { class: "act", href: "/api/clips/approved.zip", download: "approved-clips.zip" }, "Download all as .zip"));
      }
      const top = h("div", { class: "head" },
        h("div", {},
          h("span", { class: "eyebrow" }, "// CLIP STUDIO"),
          h("h1", {}, `${titles[status]} `, h("span", { class: "cnt-lime" }, `(${list.length})`))),
        h("div", { class: "row" }, extra));
      if (!list.length) {
        let msg;
        if (status === "pending" && !S.clips.length) {
          msg = ["No clips yet. Open ", h("a", { href: "#live" }, "Live"), " to watch for chat spikes, or try the pipeline on a video with ",
            h("code", {}, "python run.py demo some_video.mp4"), "."];
        } else if (status === "pending") msg = ["You're all caught up."];
        else msg = ["Nothing here yet."];
        root.replaceChildren(top, h("p", { class: "empty" }, msg));
        cards.clear(); grid = null;
        return;
      }
      grid = h("div", { class: "grid" });
      root.replaceChildren(top, grid);
    }
    if (!grid) return;
    const ids = new Set(list.map(c => c.id));
    for (const [id, k] of cards) if (!ids.has(id)) { k.el.remove(); cards.delete(id); }
    let prev = null;
    for (const c of list) {
      const sig = cardSig(c);
      let k = cards.get(c.id);
      // Never throw away what you're typing: an unsaved card only refreshes
      // once its clip becomes busy (i.e. after you pressed a button).
      if (!k || (k.sig !== sig && (!k.st.dirty || c.busy))) {
        const fresh = card(c);
        const nk = { el: fresh.el, st: fresh.st, sig };
        if (k) k.el.replaceWith(nk.el);
        cards.set(c.id, nk); k = nk;
      }
      const want = prev ? prev.nextSibling : grid.firstChild;
      if (want !== k.el) grid.insertBefore(k.el, want);
      prev = k.el;
    }
  }

  return {
    mount(r) { root = r; headSig = null; cards.clear(); grid = null; },
    update() { render(S.clips.filter(inView)); },
  };
}
for (const s of ["pending", "approved", "rejected", "posted"]) views[s] = () => ClipsView(s);

/* --------------------------------------------------------------- live graph */
function niceStep(x) {
  const p = Math.pow(10, Math.floor(Math.log10(x)));
  const f = x / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
}

function drawGraph(cv, ch, events, now) {
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth, ht = cv.clientHeight;
  if (!w || !ht) return;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(ht * dpr)) {
    cv.width = Math.round(w * dpr); cv.height = Math.round(ht * dpr);
  }
  const g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, ht);
  const css = getComputedStyle(document.documentElement);
  const col = n => css.getPropertyValue(n).trim();
  const pad = { l: 46, r: 12, t: 14, b: 26 };
  const span = 300, t0 = now - span;
  const pts = ch.history.filter(p => p[0] >= t0 - 5);

  let raw = 10;
  for (const p of pts) raw = Math.max(raw, p[1], p[2] || 0, p[3] || 0);
  const step = niceStep((raw * 1.12) / 4);
  const ymax = step * Math.ceil((raw * 1.12) / step);
  const X = t => pad.l + ((t - t0) / span) * (w - pad.l - pad.r);
  const Y = v => ht - pad.b - (v / ymax) * (ht - pad.t - pad.b);

  g.font = "11px Bahnschrift, 'Segoe UI', system-ui, sans-serif";
  g.fillStyle = col("--muted");
  g.strokeStyle = col("--line");
  g.lineWidth = 1;
  g.textAlign = "right"; g.textBaseline = "middle";
  for (let v = 0; v <= ymax + 0.001; v += step) {
    g.beginPath(); g.moveTo(pad.l, Y(v) + .5); g.lineTo(w - pad.r, Y(v) + .5); g.stroke();
    g.fillText(String(Math.round(v)), pad.l - 8, Y(v));
  }
  g.textAlign = "center"; g.textBaseline = "top";
  for (let m = 0; m <= 5; m++) g.fillText(m === 5 ? "now" : `${5 - m} min ago`, X(t0 + m * 60), ht - pad.b + 7);

  if (pts.length < 2) {
    g.fillStyle = col("--muted"); g.textAlign = "center"; g.textBaseline = "middle";
    g.fillText("Collecting chat data...", w / 2, ht / 2);
    return;
  }

  // chat speed area + line
  g.beginPath();
  pts.forEach((p, i) => (i ? g.lineTo(X(p[0]), Y(p[1])) : g.moveTo(X(p[0]), Y(p[1]))));
  g.lineTo(X(pts[pts.length - 1][0]), Y(0)); g.lineTo(X(pts[0][0]), Y(0)); g.closePath();
  g.fillStyle = col("--signal"); g.globalAlpha = .14; g.fill(); g.globalAlpha = 1;
  g.beginPath();
  pts.forEach((p, i) => (i ? g.lineTo(X(p[0]), Y(p[1])) : g.moveTo(X(p[0]), Y(p[1]))));
  g.strokeStyle = col("--signal"); g.lineWidth = 2; g.lineJoin = "round"; g.stroke();

  // normal + clip line
  const dashed = (idx, color) => {
    g.beginPath(); let started = false;
    for (const p of pts) {
      if (p[idx] == null) continue;
      started ? g.lineTo(X(p[0]), Y(p[idx])) : g.moveTo(X(p[0]), Y(p[idx]));
      started = true;
    }
    g.setLineDash([6, 5]); g.strokeStyle = color; g.lineWidth = 1.5; g.stroke(); g.setLineDash([]);
  };
  dashed(2, col("--muted"));
  dashed(3, col("--reject"));

  // spike markers
  for (const e of events) {
    if (e.channel !== ch.name || e.t < t0 || e.t > now) continue;
    const x = X(e.t);
    g.strokeStyle = col("--ink"); g.fillStyle = col("--ink"); g.lineWidth = 1;
    g.beginPath(); g.moveTo(x + .5, pad.t); g.lineTo(x + .5, ht - pad.b); g.stroke();
    g.beginPath(); g.moveTo(x - 5, pad.t - 4); g.lineTo(x + 6, pad.t - 4); g.lineTo(x + .5, pad.t + 5); g.closePath(); g.fill();
  }
}

/* --------------------------------------------------------------------- live */
function LiveView() {
  const el = {};
  let playerKey = "", playerMode = "", sig = "", ro = null, lastDraw = null, stuck = true;

  const STAGES = { idle: "Idle", waiting: "Waiting for footage", cutting: "Cutting", transcribing: "Transcribing", judging: "AI check", rendering: "Rendering" };
  const OUTCOMES = { queued: "Queued", processing: "In progress", clip: "Clip made", skipped: "Skipped", failed: "Failed" };

  function row(label, valueEl) { return [h("dt", {}, label), h("dd", {}, valueEl)]; }

  function build(root) {
    el.empty = h("p", { class: "empty" });
    el.bar = h("div", { class: "seg", role: "group", "aria-label": "Channel" });
    el.player = h("div", { class: "player" });
    el.toggle = h("button", { class: "act small", type: "button", onclick: () => {
      S.video = !S.video;
      keep.set("video", S.video);
      S.sound = false;
      playerKey = "";
      update();
    } });
    el.previewNote = h("p", { class: "hint", role: "status" });
    el.sound = h("input", { type: "checkbox", onchange: e => { S.sound = e.target.checked; playerKey = ""; update(); } });
    el.twitch = h("a", { target: "_blank", rel: "noopener" }, "Open on Twitch");
    el.state = h("span", { class: "pill" });
    el.buffer = h("span"); el.chatState = h("span"); el.rate = h("span"); el.base = h("span"); el.line = h("span");
    el.note = h("p", { class: "note" });
    el.clipNow = h("button", { class: "act go", onclick: clipNow }, "Clip the last minute now");
    el.cropBtn = h("button", { class: "act", onclick: () => {
      const ch = (S.live.channels || []).find(x => x.name === S.channel);
      if (ch) openCropEditor(ch.name, ch.facecam, ch.game_crop, ch.facecam_out, ch.game_out);
    } }, "✂ Crop & Place Screen");
    el.canvas = h("canvas", { class: "graph", role: "img" });
    el.hype = h("div", { class: "chips" });
    el.chat = h("ul", { class: "chat", "aria-label": "Recent chat messages" });
    el.stage = h("span"); el.stageTime = h("span");
    el.busy = h("div", { class: "busy" }, h("i"));
    el.detail = h("p", { class: "hint" });
    el.counts = h("p", { class: "counts" });
    el.events = h("ul", { class: "events" });
    el.log = h("ul", { class: "log", "aria-label": "Activity log" });
    el.ai = h("p", { class: "ai-text" });
    el.sess = h("div", {});
    el.mood = h("p", { class: "hint" });
    el.apPill = h("span", { class: "pill off" });
    el.apLine = h("p", { class: "hint" });
    el.apLast = h("p", { class: "hint" });
    el.apTest = h("button", { class: "act", disabled: true, onclick: testPost }, "Test post: newest pending clip");
    el.judge = h("p", { class: "judge-line" });

    el.pipeSteps = [
      ["waiting", "01", "RECORD / BUFFER"],
      ["cutting", "02", "CUT FOOTAGE"],
      ["transcribing", "03", "TRANSCRIBE"],
      ["judging", "04", "AI JUDGE"],
      ["rendering", "05", "RENDER 9:16"],
    ].map(([id, numStr, lbl]) => h("div", { class: "p-step", "data-stage": id },
      h("span", {}, lbl.replace(/^[A-Z /0-9:]+$/, text => text.toLowerCase()))));

    el.hero = h("section", { class: "panel live-hero" },
      h("div", { class: "hero-top" },
        h("div", {},
          h("span", { class: "eyebrow" }, "Live workspace"),
          h("h1", { class: "hero-title" }, "Catch the next ", h("span", { class: "acc" }, "great moment."))),
        h("div", { class: "row" },
          h("button", { class: "act", type: "button", onclick: openUrlClipModal }, "🔗 Clip URL"),
          el.clipNow, el.cropBtn)),
      h("div", { class: "pipe-bar" }, el.pipeSteps));

    el.body = h("div", { class: "live-grid", hidden: true },
      h("div", { class: "live-main" },
        el.hero,
        h("div", { class: "live-top" },
          h("section", { class: "panel" }, h("h2", {}, "Stream"), el.player,
            h("div", { class: "player-bar" }, el.toggle, h("label", {}, el.sound, "Sound"), el.twitch), el.previewNote),
          h("section", { class: "panel" }, h("h2", {}, "Status"),
            h("dl", { class: "stats" },
              row("Recording", el.state), row("Buffer", el.buffer), row("Chat", el.chatState),
              row("Speed", el.rate), row("Normal", el.base), row("Clip line", el.line)),
            el.note)),
        h("div", { class: "bento-2" },
          h("section", { class: "panel" }, h("h2", {}, "AI engine"), el.judge, el.ai),
          h("section", { class: "panel" }, h("h2", {}, "Auto-post"),
            h("p", {}, el.apPill), el.apLine, el.apLast, el.apTest)),
        h("div", { class: "bento-2" },
          h("section", { class: "panel" }, h("h2", {}, "Clip factory"),
            h("div", { class: "stage" }, el.stage, el.stageTime), el.busy, el.detail, el.counts,
            h("h2", { style: "margin-top:.85rem" }, "Latest spike verdicts"), el.events),
          h("section", { class: "panel" }, h("h2", {}, "Chat speed, 5 min"),
            h("div", { class: "legend" },
              h("span", { class: "key", style: "color:var(--signal)" }, h("i"), "Msgs/min"),
              h("span", { class: "key dash" }, h("i"), "Normal"),
              h("span", { class: "key dash", style: "color:var(--reject)" }, h("i"), "Clip line")),
            el.canvas)),
        h("section", { class: "panel" }, h("h2", {}, "Activity console"), el.log)),
      h("aside", { class: "live-rail" },
        h("section", { class: "panel rail-panel" }, h("h2", {}, "Live chat ", h("span", { class: "tw" }, "⬢")),
          el.hype, el.chat),
        h("section", { class: "panel" }, h("h2", {}, "Session analysis"), el.sess),
        h("section", { class: "panel" }, h("h2", {}, "Chat mood"), el.mood)));
    root.append(el.empty, el.bar, el.body);

    el.chat.addEventListener("scroll", () => { stuck = el.chat.scrollTop + el.chat.clientHeight >= el.chat.scrollHeight - 24; });
    ro = new ResizeObserver(() => { if (lastDraw) drawGraph(...lastDraw); });
    ro.observe(el.canvas);
  }

  async function clipNow() {
    const name = S.channel;
    el.clipNow.disabled = true;
    try {
      await api("POST", `/api/channels/${encodeURIComponent(name)}/clip-now`, {});
      toast("Clip queued. It appears under Pending in about 2 minutes.");
    } catch (e) { toast(e.message, true); }
  }

  // Trial post: publishes the newest not-yet-posted clip to both places
  // right now, whatever the AI scored it. This is a real public post.
  async function testPost() {
    el.apTest.disabled = true;
    try {
      const r = await api("POST", "/api/autopost/test", {});
      const res = r.result || {};
      const parts = Object.entries(res).map(([k, v]) => `${k} ${v && v.ok ? "✓" : "✕"}`);
      if (r.ok) toast(`Posted “${r.title}” (${parts.join(", ")}).`);
      else toast(`Test post had a problem — ${parts.join(", ")}. See the Auto-post panel.`, true);
      S.autopost = await api("GET", "/api/autopost");
      update();
    } catch (e) { toast(e.message, true); }
    finally { el.apTest.disabled = false; }
  }

  function showEmpty(...content) {
    const steps = h("div", { class: "steps-4" },
      ...[
        ["01", "Watch or Paste URL", "Monitor live Twitch streams or paste any YouTube / Twitch VOD / clip link."],
        ["02", "AI Finds Moments", "Multi-key AI watches frames, reads chat spikes, and scores viral potential."],
        ["03", "Captions & 9:16 Style", "Auto-crops facecam + gameplay with word-synced captions & custom titles."],
        ["04", "Auto-Post Everywhere", "Publishes top clips to Facebook Reels, Instagram Reels, and YouTube Shorts."],
      ].map(([n, t, d]) => h("div", { class: "step-card" },
        h("span", { class: "p-num" }, n), h("h3", {}, t), h("p", { class: "hint" }, d))));
    el.empty.replaceChildren(
      h("div", { class: "panel studio-hero" },
        h("span", { class: "eyebrow" }, "Your clip studio"),
        h("h1", { class: "hero-title" }, "Good moments. ", h("span", { class: "acc" }, "Ready to share.")),
        h("p", { class: "hint" }, ...content),
        h("div", { class: "row", style: "margin:1rem 0" },
          h("button", { class: "act go", type: "button", onclick: openUrlClipModal }, "🔗 Clip from URL / VOD"),
          h("a", { class: "act", href: "#pending" }, "▣ Open My clips"),
          h("a", { class: "act", href: "#settings" }, "⚙ Channels & Keys")),
        steps));
    el.empty.hidden = false;
    el.bar.hidden = true; el.body.hidden = true;
  }

  function update() {
    const L = S.live;
    updateSessions(L);
    if (L.offline) return showEmpty("Can't reach streamclip. Check that the PowerShell window running it is still open.");
    if (!L.running) {
      return showEmpty("The watcher isn't running. Start it with ", h("code", {}, "python run.py watch"),
        " to record streams and make clips automatically. You can still review clips and change settings here.");
    }
    if (!L.channels.length) return showEmpty("No channels yet. Add a Twitch channel in ", h("a", { href: "#settings" }, "Settings"), ".");
    el.empty.hidden = true; el.bar.hidden = L.channels.length < 2; el.body.hidden = false;

    if (!L.channels.some(c => c.name === S.channel)) { S.channel = L.channels[0].name; keep.set("channel", S.channel); }
    const names = L.channels.map(c => c.name).join("|") + "|" + S.channel;
    if (names !== sig) {
      sig = names;
      el.bar.replaceChildren(...L.channels.map(c => h("button", {
        "aria-pressed": String(c.name === S.channel),
        onclick: () => { S.channel = c.name; keep.set("channel", c.name); S.sound = false; playerKey = ""; sig = ""; update(); },
      }, c.name)));
    }
    const ch = L.channels.find(c => c.name === S.channel);

    // player (rebuilt only when the channel or toggle changes, so the video never reloads)
    el.twitch.href = `https://twitch.tv/${encodeURIComponent(ch.name)}`;
    el.toggle.textContent = S.video ? "Pause preview" : "Resume preview";
    el.toggle.setAttribute("aria-pressed", String(!S.video));
    el.previewNote.textContent = ch.state === "recording"
      ? "Recording and automatic clipping continue while the preview is paused."
      : ch.state === "connecting" ? "Connecting to the stream in the background."
      : "Waiting for the channel to go live.";
    el.sound.checked = !!S.sound;
    el.sound.disabled = !S.video;
    const mode = ch.state === "offline" ? "offline" : S.video ? "video" : "hidden";
    if (mode !== playerMode) {
      playerMode = mode;
      // Stop the old player completely before a new one starts, so two streams never play together.
      el.player.querySelectorAll("iframe").forEach(f => { f.src = "about:blank"; f.remove(); });
      if (mode === "offline") {
        el.player.replaceChildren(h("div", { class: "nobody" },
          h("h2", {}, "Nobody's live right now."),
          h("p", {}, `streamclip is watching ${L.channels.length} ${L.channels.length === 1 ? "channel" : "channels"} and starts recording the second one goes live.`),
          h("p", { class: "sub" }, `${L.counters.clips} clips made so far · ${ch.name} is offline`)));
      } else if (mode === "hidden") {
        el.player.replaceChildren(h("div", { class: "nobody" },
          h("h2", {}, "Preview paused"),
          h("p", {}, "Recording and clipping continue in the background.")));
      } else playerKey = "";
    }
    const key = `${ch.name}|${S.video}|${!!S.sound}`;
    if (mode === "video" && key !== playerKey) {
      playerKey = key;
      el.player.querySelectorAll("iframe").forEach(f => { f.src = "about:blank"; f.remove(); });
      const parents = [...new Set([location.hostname, "localhost", "127.0.0.1"])].map(p => `&parent=${encodeURIComponent(p)}`).join("");
      el.player.replaceChildren(h("iframe", {
        src: `https://player.twitch.tv/?channel=${encodeURIComponent(ch.name)}${parents}&autoplay=true&muted=${S.sound ? "false" : "true"}`,
        allow: "autoplay; fullscreen", allowfullscreen: true, title: `${ch.name} live stream`,
      }));
      el.twitch.href = `https://twitch.tv/${encodeURIComponent(ch.name)}`;
    }

    // status panel
    const label = { recording: "Recording", connecting: "Connecting", offline: "Offline" }[ch.state];
    const cls = { recording: "on", connecting: "wait", offline: "off" }[ch.state];
    el.state.className = "pill " + cls;
    el.state.replaceChildren(h("span", { class: "dot" }), label);
    el.buffer.textContent = ch.buffer_seconds ? mmss(ch.buffer_seconds) : "none yet";
    el.chatState.textContent = ch.chat_connected ? "Connected" : "Connecting";
    el.rate.textContent = `${num(ch.rate)} / min`;
    el.base.textContent = ch.baseline != null ? `${num(ch.baseline)} / min` : "learning";
    el.line.textContent = ch.threshold != null ? `${num(ch.threshold)} / min` : "learning";

    let note;
    if (ch.state === "offline") note = "The streamer is offline, or the name is wrong. Checking again every 20 seconds.";
    else if (ch.warmup_left > 0) note = `Learning this chat's normal speed. Clipping starts in ${mmss(ch.warmup_left)}.`;
    else if (ch.cooldown_left > 0) note = `Cooling down after the last spike. Next clip possible in ${mmss(ch.cooldown_left)}.`;
    else if (ch.ratio != null) note = `Chat is at ${ch.ratio}x normal. A clip starts at ${L.multiplier}x with at least ${L.min_messages} messages in 20 seconds.`;
    else note = "Collecting chat data.";
    el.note.textContent = note;
    el.clipNow.disabled = !(ch.state === "recording" && ch.buffer_seconds >= 20);
    el.clipNow.title = el.clipNow.disabled ? "Available once the stream is recording" : "Cut a clip from the footage right now";
    el.cropBtn.disabled = !(ch.state === "recording" && ch.buffer_seconds >= 10);
    el.cropBtn.title = el.cropBtn.disabled ? "Available once the stream is recording" : "Visually resize and move Facecam and Gameplay on a live frame";

    // graph
    el.canvas.setAttribute("aria-label", `Chat speed ${ch.rate} messages per minute. Normal ${ch.baseline ?? "unknown"}.`);
    lastDraw = [el.canvas, ch, L.events, L.now];
    drawGraph(...lastDraw);

    // chat
    el.hype.replaceChildren(...(ch.hype.length ? ch.hype.map(([tok, n]) => h("span", { class: "chip" }, `${tok} x${n}`))
      : [h("span", { class: "hint" }, "No spam in the last 30 seconds")]));
    const lis = ch.chat.length ? ch.chat.map(([, user, text]) => {
      let hue = 0; for (const c of user) hue = (hue * 31 + c.charCodeAt(0)) % 360;
      return h("li", {}, h("b", { style: `--h:${hue}` }, user), ": ", text);
    }) : [h("li", { class: "none" }, ch.chat_connected ? "Waiting for messages..." : "Connecting to chat...")];
    el.chat.replaceChildren(...lis);
    if (stuck) el.chat.scrollTop = el.chat.scrollHeight;

    // clip factory & live pipeline stepper
    const busy = L.stage !== "idle";
    if (el.pipeSteps) {
      el.pipeSteps.forEach(stepEl => {
        const s = stepEl.getAttribute("data-stage");
        stepEl.classList.toggle("active", s === L.stage || (s === "waiting" && !busy && ch.state === "recording"));
      });
    }
    el.stage.textContent = STAGES[L.stage] || L.stage;
    el.stageTime.textContent = busy ? mmss(L.now - L.stage_since) : (L.queue ? `${L.queue} waiting` : "");
    el.busy.className = "busy" + (busy ? " active" : "");
    el.detail.textContent = busy ? L.stage_detail : "Waiting for the next spike.";
    const c = L.counters;
    el.counts.textContent = `${c.clips} ${c.clips === 1 ? "clip" : "clips"} made, ${c.skipped} skipped by the AI, ${c.failed} failed`;
    el.events.replaceChildren(...(L.events.length ? L.events.map(e => h("li", {},
      h("span", { class: "t" }, clock(e.t)),
      h("span", { class: "what" }, `${L.channels.length > 1 ? e.channel + ", " : ""}${e.manual ? "manual clip" : `chat ${e.ratio}x`}`),
      h("span", { class: "out " + e.outcome }, OUTCOMES[e.outcome] || e.outcome),
      e.detail ? h("span", { class: "detail" }, e.detail) : null))
      : [h("li", {}, h("span", {}), h("span", { class: "hint" }, "No spikes yet."))]));

    // auto-post panel
    const ap = S.autopost;
    if (!ap) {
      el.apPill.className = "pill off";
      el.apPill.replaceChildren(h("span", { class: "dot" }), "Loading");
      el.apLine.textContent = "";
      el.apLast.textContent = "";
    } else if (!ap.enabled) {
      el.apPill.className = "pill off";
      el.apPill.replaceChildren(h("span", { class: "dot" }), "Off");
      el.apLine.textContent = "Auto-post is off — every clip stays in review. Turn it on in config.toml under [autopost].";
      el.apLast.textContent = ap.posted ? `${ap.posted} posted before it was turned off.` : "";
    } else if (!ap.token_set) {
      el.apPill.className = "pill wait";
      el.apPill.replaceChildren(h("span", { class: "dot" }), "On, no token");
      el.apLine.textContent = `On, but no Meta token is set — clips scored ${ap.min_score}+ stay in review. Add the Page token as page_token in config.toml.`;
      el.apLast.textContent = "";
    } else {
      el.apPill.className = "pill on";
      el.apPill.replaceChildren(h("span", { class: "dot" }), "On");
      const plats = [
        ap.facebook_enabled ? `Facebook Page “${ap.page_name}”` : null,
        ap.instagram_enabled ? `Instagram ${ap.ig_username}` : null,
        ap.youtube_enabled ? `YouTube Shorts${ap.youtube_ready ? "" : " (needs auth)"}` : null,
        ap.tiktok_enabled ? "TikTok" : null,
      ].filter(Boolean);
      el.apLine.textContent = `Clips the AI scores ${ap.min_score}+ post themselves to ${plats.join(" + ") || "no platforms"}` +
        `${ap.max_per_day ? ` (max ${ap.max_per_day} a day, ${ap.auto_today} today)` : ""}.` +
        `${ap.batch_wait_seconds ? ` Waits ${ap.batch_wait_seconds} s to pick the best if multiple spikes happen.` : ""}` +
        `${ap.waiting_count ? ` (${ap.waiting_count} waiting in batch right now.)` : ""} ${ap.posted} posted · ${ap.failed} failed. Any clip can also be posted by hand from My clips / Approved.`;
      const last = ap.last;
      if (!last) el.apLast.textContent = "No clip has scored high enough yet.";
      else {
        const mark = r => (r && r.ok ? "✓" : "✕");
        const parts = ["facebook", "instagram", "youtube", "tiktok"]
          .filter(k => last[k] && (last[k].ok !== undefined))
          .map(k => `${k} ${mark(last[k])}`);
        const err = ["facebook", "instagram", "youtube", "tiktok"].map(k => last[k]).filter(r => r && !r.ok).map(r => r.error).filter(Boolean)[0];
        el.apLast.textContent = `Last: “${last.title}” · score ${last.score} · ${ago(last.created)} — ${parts.join(", ")}${err ? ` — ${err}` : ""}`;
      }
    }
    // Is the AI judge actually answering? (The #1 reason auto-post "does nothing".)
    const J = ap && ap.judge;
    if (J) {
      let cls = "wait", txt;
      if (!J.available) { cls = "bad"; txt = `AI judge OFF: no key in ${J.key_env}. Clips are kept unscored and never auto-post.`; }
      else if (J.error && (!J.ok_at || J.error_at > J.ok_at)) { cls = "bad"; txt = `AI judge failing: ${J.error}. Use Settings → Test AI judge.`; }
      else if (J.ok_at) { cls = "on"; txt = `AI judge working (${J.model}), last answer ${ago(new Date(J.ok_at * 1000))}.`; }
      else txt = `AI judge ready (${J.models.join(" → ")}); no clip judged yet this run.`;
      if (J.out_of_quota && J.out_of_quota.length) txt += ` Out of today's quota: ${J.out_of_quota.join(", ")}.`;
      el.judge.className = "judge-line " + cls;
      el.judge.textContent = txt;
    }
    const apReady = !!(ap && ap.enabled && ap.token_set);
    el.apTest.disabled = !apReady;
    el.apTest.title = apReady ? "Posts the newest clip that hasn't gone out yet, whatever its score. This goes live on both accounts."
      : "Needs auto-post on and a token set.";

    // AI analysis / session analysis / chat mood (right rail + bottom panels)
    updateSessions(L);
    if (ch.state === "offline") el.ai.textContent = `${ch.name} is offline. streamclip starts recording the second they go live again.`;
    else if (ch.warmup_left > 0) el.ai.textContent = `Watching ${ch.name} — learning this chat's normal speed before clipping starts.`;
    else el.ai.textContent = `Watching ${ch.name}. Chat is at ${ch.ratio ?? "–"}x normal; a clip starts at ${L.multiplier}x with at least ${L.min_messages} messages in 20 seconds.`;
    el.sess.replaceChildren(
      h("div", { class: "sess-big" }, `${L.counters.clips} `, h("span", {}, "clips made · "),
        `${L.counters.skipped} `, h("span", {}, "skipped")),
      h("p", { class: "hint" }, `Chat speed · this stream: ${num(ch.rate)} / min (normal ${ch.baseline != null ? num(ch.baseline) : "learning"})`));
    el.mood.textContent = ch.state === "offline" ? "No chat to read while the stream is offline."
      : ch.hype.length ? `Spammed right now: ${ch.hype.map(([tok]) => tok).join(", ")}`
      : "Chat is quiet.";

    // activity
    const logs = L.logs.slice().reverse();
    el.log.replaceChildren(...(logs.length ? logs.map(l => h("li", { class: l.level },
      h("span", { class: "t" }, clock(l.t)), h("span", { class: "c" }, l.channel),
      h("span", {}, (l.level !== "info" ? l.level.toUpperCase() + ": " : "") + l.text)))
      : [h("li", {}, h("span", {}), h("span", {}), h("span", { class: "t" }, "Nothing yet."))]));
  }

  return {
    mount(root) { build(root); },
    update,
    clipNow,
    unmount() { if (ro) ro.disconnect(); },
  };
}
views.live = LiveView;

/* ---------------------------------------------------- visual crop editor */
function openCropEditor(name, initFc, initGm, initFcOut, initGmOut, onSaved, clipFrame) {
  const dlg = h("dialog");
  const status = h("p", { class: "hint" }, "Loading source frame…");
  const stage = h("div", { class: "crop-stage" });
  const img = h("img", { alt: `Source frame for ${name}`, draggable: "false" });
  const outWrap = h("div", { class: "crop-out-wrap" });
  const pvCanvas = h("canvas", { class: "crop-pv", width: 270, height: 480 });
  const autoChk = h("input", { type: "checkbox", checked: false });
  let timer = null, natW = 1920, natH = 1080;
  let fc = initFc ? [...initFc] : null;
  let gm = initGm ? [...initGm] : null;
  let fcOut = initFcOut ? [...initFcOut] : [0, 0, 1080, 720];
  let gmOut = initGmOut ? [...initGmOut] : [0, 720, 1080, 1200];

  const mkBox = (cls, lbl) => h("div", { class: `crop-box ${cls}`, hidden: true }, h("span", { class: "tag" }, lbl), h("div", { class: "crop-handle" }));
  const fcEl = mkBox("fc", "FACECAM");
  const gmEl = mkBox("gm", "GAMEPLAY");
  stage.append(img, gmEl, fcEl);

  const outGmEl = mkBox("gm", "GAMEPLAY");
  const outFcEl = mkBox("fc", "FACECAM");
  outWrap.append(pvCanvas, outGmEl, outFcEl);
  const sizeInput = (axis, maximum) => h("input", {
    type: "number", min: 64, max: maximum, step: 2, "aria-label": `Gameplay ${axis}`,
  });
  const gameWidth = sizeInput("width", 1080);
  const gameHeight = sizeInput("height", 1920);

  const drawPreview = () => {
    const ctx = pvCanvas.getContext("2d");
    ctx.fillStyle = "#050705";
    ctx.fillRect(0, 0, 270, 480);
    if (!img.complete || !img.naturalWidth) return;
    const drawCrop = (srcBox, dstBox) => {
      if (!srcBox || !dstBox) return;
      const [sx, sy, sw, sh] = srcBox;
      const [dx, dy, dw, dh] = dstBox.map(v => v * 0.25);
      // Fill box without stretching (matches ffmpeg increase+crop)
      const sAsp = sw / sh, dAsp = dw / dh;
      let cx = sx, cy = sy, cw = sw, ch = sh;
      if (sAsp > dAsp) { cw = sh * dAsp; cx = sx + (sw - cw) / 2; }
      else { ch = sw / dAsp; cy = sy + (sh - ch) / 2; }
      ctx.drawImage(img, cx, cy, cw, ch, dx, dy, dw, dh);
    };
    drawCrop(gm || [0, 0, natW, natH], gmOut);
    if (fc) drawCrop(fc, fcOut);
  };

  const syncBoxes = () => {
    const r = img.getBoundingClientRect();
    if (r.width && natW) {
      const sx = r.width / natW, sy = r.height / natH;
      const place = (el, box) => {
        if (!box) { el.hidden = true; return; }
        el.hidden = false;
        Object.assign(el.style, {
          left: `${box[0] * sx}px`, top: `${box[1] * sy}px`,
          width: `${box[2] * sx}px`, height: `${box[3] * sy}px`,
        });
      };
      place(fcEl, fc);
      place(gmEl, gm);
    }
    const placeOut = (el, box) => {
      if (!box) { el.hidden = true; return; }
      el.hidden = false;
      Object.assign(el.style, {
        left: `${box[0] * 0.25}px`, top: `${box[1] * 0.25}px`,
        width: `${box[2] * 0.25}px`, height: `${box[3] * 0.25}px`,
      });
    };
    placeOut(outGmEl, gmOut);
    placeOut(outFcEl, fc ? fcOut : null);
    gameWidth.value = gmOut[2];
    gameHeight.value = gmOut[3];
    drawPreview();
  };

  const wireBox = (el, getBox, setBox, getDims) => {
    const handle = el.querySelector(".crop-handle");
    const startDrag = (e, resize) => {
      e.preventDefault(); e.stopPropagation();
      el.setPointerCapture(e.pointerId);
      const { maxW, maxH, scaleX, scaleY } = getDims();
      const ox = e.clientX, oy = e.clientY;
      const orig = [...getBox()];
      const onMove = mv => {
        const dx = Math.round((mv.clientX - ox) * scaleX), dy = Math.round((mv.clientY - oy) * scaleY);
        let [x, y, w, ht] = orig;
        if (resize) {
          w = Math.max(64, Math.min(maxW - x, orig[2] + dx));
          ht = Math.max(64, Math.min(maxH - y, orig[3] + dy));
        } else {
          x = Math.max(0, Math.min(maxW - w, orig[0] + dx));
          y = Math.max(0, Math.min(maxH - ht, orig[1] + dy));
        }
        setBox([Math.round(x / 2) * 2, Math.round(y / 2) * 2, Math.round(w / 2) * 2, Math.round(ht / 2) * 2]);
        syncBoxes();
      };
      const onUp = () => {
        el.removeEventListener("pointermove", onMove);
        el.removeEventListener("pointerup", onUp);
        el.removeEventListener("lostpointercapture", onUp);
      };
      el.addEventListener("pointermove", onMove);
      el.addEventListener("pointerup", onUp);
      el.addEventListener("lostpointercapture", onUp);
    };
    el.addEventListener("pointerdown", e => startDrag(e, e.target === handle));
  };
  const srcDims = () => {
    const r = img.getBoundingClientRect();
    return { maxW: natW, maxH: natH, scaleX: natW / (r.width || natW), scaleY: natH / (r.height || natH) };
  };
  const outDims = () => ({ maxW: 1080, maxH: 1920, scaleX: 4, scaleY: 4 });
  wireBox(fcEl, () => fc, b => { fc = b; }, srcDims);
  wireBox(gmEl, () => gm, b => { gm = b; }, srcDims);
  wireBox(outFcEl, () => fcOut, b => { fcOut = b; }, outDims);
  wireBox(outGmEl, () => gmOut, b => { gmOut = b; }, outDims);
  for (const [input, index, limit] of [[gameWidth, 2, 1080], [gameHeight, 3, 1920]]) {
    input.addEventListener("change", () => {
      const size = Number.isFinite(input.valueAsNumber) ? input.valueAsNumber : gmOut[index];
      gmOut[index] = Math.max(64, Math.min(limit, Math.round(size / 2) * 2));
      gmOut[index - 2] = Math.min(gmOut[index - 2], limit - gmOut[index]);
      syncBoxes();
    });
  }

  const refreshFrame = () => {
    img.src = clipFrame || `/api/channels/${encodeURIComponent(name)}/frame.png?t=${Date.now()}`;
  };
  autoChk.onchange = () => {
    clearInterval(timer);
    if (autoChk.checked) timer = setInterval(refreshFrame, 2500);
  };

  img.onerror = () => { status.textContent = "Could not load the source frame."; saveBtn.disabled = true; };
  img.onload = () => {
    natW = img.naturalWidth; natH = img.naturalHeight;
    if (!gm) gm = [0, 0, natW, natH];
    status.textContent = "Crop on the left. Drag or resize each box on the right to place it in the short.";
    saveBtn.disabled = false;
    syncBoxes();
  };

  const preset = (newFcOut, newGmOut) => {
    fcOut = [...newFcOut]; gmOut = [...newGmOut]; syncBoxes();
  };

  const saveBtn = h("button", { class: "act go", disabled: true, onclick: async () => {
    saveBtn.disabled = true;
    try {
      if (clipFrame) {
        onSaved(fc, gm, fc ? fcOut : null, gmOut);
        dlg.close();
        return;
      }
      await api("POST", `/api/channels/${encodeURIComponent(name)}/crop`, {
        facecam: fc, game_crop: gm, facecam_out: fc ? fcOut : null, game_out: gmOut,
        use_custom_layout: true,
      });
      toast(`Saved cut & custom 9:16 placement for ${name}`);
      if (onSaved) onSaved(fc, gm, fcOut, gmOut);
      dlg.close();
    } catch (e) { toast(e.message, true); saveBtn.disabled = false; }
  } }, clipFrame ? "Use this placement" : "Save custom crop & placement");

  const saveCutsOnlyBtn = h("button", { class: "act", onclick: async () => {
    saveCutsOnlyBtn.disabled = true;
    try {
      await api("POST", `/api/channels/${encodeURIComponent(name)}/crop`, {
        facecam: fc, game_crop: gm, facecam_out: null, game_out: null,
        use_custom_layout: false,
      });
      toast(`Saved stream cuts for ${name} (uses Style & Captions layout)`);
      if (onSaved) onSaved(fc, gm, null, null);
      dlg.close();
    } catch (e) { toast(e.message, true); saveCutsOnlyBtn.disabled = false; }
  } }, "Save stream cuts only");

  dlg.append(
    h("h2", {}, `Manual Crop & 9:16 Placement — ${name}`),
    status,
    h("div", { class: "crop-dlg" },
      h("div", {},
        h("p", { class: "hint", style: "margin:0 0 .35rem" }, "Source crop"),
        stage,
        h("div", { class: "row", style: "margin-top:.6rem" },
          clipFrame ? null : h("button", { class: "act small", type: "button", onclick: refreshFrame }, "Refresh live frame"),
          clipFrame ? null : h("label", { class: "row hint" }, autoChk, "Live auto-refresh (2.5s)"),
          h("button", { class: "act small", type: "button", onclick: () => {
            if (!img.naturalWidth || fc) return;
            fc = [Math.round(natW * .72), Math.round(natH * .65), Math.round(natW * .25), Math.round(natH * .3)];
            syncBoxes();
          } }, "Add facecam"),
          h("button", { class: "act small", type: "button", onclick: () => { fc = null; syncBoxes(); } }, "No Facecam"),
          h("button", { class: "act small", type: "button", onclick: () => { gm = [0, 0, natW, natH]; syncBoxes(); } }, "Full source"))),
      h("div", {},
        h("p", { class: "hint", style: "margin:0 0 .35rem" }, "2. Place & size on 9:16 clip"),
        outWrap,
        h("div", { class: "row game-size" },
          h("label", {}, "Gameplay width ", gameWidth),
          h("label", {}, "Height ", gameHeight)),
        h("div", { class: "row", style: "margin-top:.5rem;gap:.3rem" },
          h("button", { class: "act tiny", type: "button", onclick: () => preset([0, 0, 1080, 720], [0, 720, 1080, 1200]) }, "Cam Top"),
          h("button", { class: "act tiny", type: "button", onclick: () => preset([0, 1200, 1080, 720], [0, 0, 1080, 1200]) }, "Game Top"),
          h("button", { class: "act tiny", type: "button", onclick: () => preset([30, 1340, 360, 420], [0, 260, 1080, 1400]) }, "Corner PiP"),
          h("button", { class: "act tiny", type: "button", onclick: () => preset([0, 0, 1080, 520], [0, 520, 1080, 1400]) }, "Wide Game"),
          h("button", { class: "act tiny", type: "button", onclick: () => { fc = null; gmOut = [0, 0, 1080, 1920]; syncBoxes(); } }, "Gameplay only")))),
    h("div", { class: "row", style: "margin-top:1rem" }, clipFrame ? null : saveCutsOnlyBtn, saveBtn, h("button", { class: "act", onclick: () => dlg.close() }, "Cancel")));
  dlg.addEventListener("close", () => { clearInterval(timer); dlg.remove(); });
  document.body.append(dlg);
  dlg.showModal();
  refreshFrame();
}

let _testAudio = null;
function playTestSfx(id) {
  if (_testAudio) { _testAudio.pause(); _testAudio = null; }
  _testAudio = new Audio(`/api/sfx/${encodeURIComponent(id)}.wav`);
  _testAudio.play().catch(e => toast(e.message, true));
}

async function openSfxModal(c, vidEl, stagedCues, onStage, onRender) {
  if (!S.sfxCatalog) {
    try { S.sfxCatalog = (await api("GET", "/api/sfx")).sfx || []; }
    catch (e) { toast(e.message, true); return; }
  }
  const cat = S.sfxCatalog;
  const nameOf = id => { const it = cat.find(x => x.id === id); return it ? (it.num ? `#${it.num} ${it.name}` : it.name) : id; };
  const baseStart = c.edit ? Number(c.edit.start || 0) : 0;
  const maxLen = c.edit ? Math.max(1, Number(c.edit.end - c.edit.start)) : 60;
  let cues = stagedCues !== null && stagedCues !== undefined
    ? stagedCues.map(x => ({ id: x.id, time: Number(x.time) }))
    : (c.manual_sfx || []).map(x => ({ id: x.id, time: Math.max(0, Number((x.time - baseStart).toFixed(1))) }));
  const aiCues = (c.sfx_cues || [])
    .map(x => ({ id: x.id || "sfx_22", time: Number((Number(x.time) - baseStart).toFixed(1)) }))
    .filter(x => x.time >= 0 && x.time <= maxLen);

  if (vidEl && !vidEl.paused) vidEl.pause();
  const dlg = h("dialog", { class: "clip-modal" });
  const pvVid = h("video", { controls: true, preload: "metadata", playsinline: true,
    src: `/clips/${encodeURIComponent(c.id)}/final.mp4?v=${c.rev || 0}` });
  const initT = vidEl && vidEl.currentTime ? vidEl.currentTime : 0;
  pvVid.addEventListener("loadedmetadata", () => { if (initT > 0 && initT < pvVid.duration) pvVid.currentTime = initT; }, { once: true });

  const timeInp = h("input", { type: "number", min: "0", max: String(Math.ceil(maxLen)), step: "0.1", value: initT.toFixed(1) });
  pvVid.addEventListener("timeupdate", () => {
    if (document.activeElement !== timeInp) timeInp.value = pvVid.currentTime.toFixed(1);
  });
  pvVid.addEventListener("seeked", () => {
    if (document.activeElement !== timeInp) timeInp.value = pvVid.currentTime.toFixed(1);
  });

  const searchInp = h("input", { type: "text", placeholder: "Search sound name or number...", style: "flex:1" });
  const cueBox = h("div", { class: "cue-list" });
  const listBox = h("div", { class: "sfx-list" });
  const renderBtn = h("button", { class: "act go", type: "button", onclick: async () => {
    renderBtn.disabled = true;
    pvVid.pause();
    if (_testAudio) _testAudio.pause();
    try {
      await onRender(cues);
      dlg.close();
    } catch (e) { toast(e.message, true); renderBtn.disabled = false; }
  } }, `Save & re-render (${cues.length})`);

  const renderCues = () => {
    renderBtn.textContent = `Save & re-render (${cues.length})`;
    const rows = [];
    aiCues.forEach(q => {
      rows.push(h("div", { class: "cue-item", style: "opacity:.82" },
        h("span", {}, `${q.time.toFixed(1)} s — `, h("strong", {}, nameOf(q.id)), h("span", { class: "hint" }, " (AI)")),
        h("div", { class: "row" },
          h("button", { class: "act tiny", type: "button", onclick: () => { pvVid.currentTime = q.time; } }, "⏱ Jump"),
          h("button", { class: "act tiny", type: "button", onclick: () => playTestSfx(q.id) }, "▶ Test"))));
    });
    cues.forEach((q, idx) => {
      const qTime = h("input", { type: "number", min: "0", max: String(Math.ceil(maxLen)), step: "0.1",
        value: q.time.toFixed(1), style: "width:4.8rem;padding:.2rem .35rem" });
      qTime.addEventListener("change", () => {
        q.time = Number(Math.max(0, Math.min(maxLen, Number(qTime.value) || 0)).toFixed(1));
        cues.sort((a, b) => a.time - b.time);
        renderCues();
      });
      rows.push(h("div", { class: "cue-item" },
        h("div", { class: "row", style: "gap:.4rem" }, qTime, h("span", {}, "s — "), h("strong", {}, nameOf(q.id))),
        h("div", { class: "row" },
          h("button", { class: "act tiny", type: "button", onclick: () => { pvVid.currentTime = q.time; } }, "⏱ Jump"),
          h("button", { class: "act tiny", type: "button", onclick: () => playTestSfx(q.id) }, "▶ Test"),
          h("button", { class: "act tiny no", type: "button", onclick: () => { cues.splice(idx, 1); renderCues(); } }, "Remove"))));
    });
    if (!rows.length) {
      cueBox.replaceChildren(h("p", { class: "hint" }, "Play or scrub the video on the left, then click + Add on any sounds below. You can add as many as you want before rendering."));
      return;
    }
    cueBox.replaceChildren(...rows);
  };

  const renderCatalog = () => {
    const q = searchInp.value.trim().toLowerCase();
    const filtered = cat.filter(it => !q || it.name.toLowerCase().includes(q) || String(it.num).includes(q));
    listBox.replaceChildren(...filtered.map(it => h("div", { class: "sfx-row" },
      h("div", {},
        h("div", { class: "nm" }, it.num ? `#${it.num} — ${it.name}` : it.name),
        h("div", { class: "meta" }, `${it.duration} s${it.ai_auto ? " · AI also uses this" : ""}`)),
      h("button", { class: "act small", type: "button", onclick: () => playTestSfx(it.id) }, "▶ Test"),
      h("button", { class: "act small go", type: "button", onclick: () => {
        const t = Math.max(0, Math.min(maxLen, Number(timeInp.value) || 0));
        cues.push({ id: it.id, time: Number(t.toFixed(1)) });
        cues.sort((a, b) => a.time - b.time);
        renderCues();
      } }, "+ Add"))));
  };

  const nudgeVid = d => {
    const nt = Math.max(0, Math.min(maxLen, (Number(timeInp.value) || 0) + d));
    pvVid.currentTime = nt;
    timeInp.value = nt.toFixed(1);
  };

  searchInp.addEventListener("input", renderCatalog);
  const draftBtn = h("button", { class: "act", type: "button", onclick: () => {
    onStage(cues.map(x => ({ id: x.id, time: x.time })));
    toast(`Staged ${cues.length} sound effect(s) — click "Save & re-render" in the editor when ready.`);
    dlg.close();
  } }, "Keep draft");

  dlg.append(
    h("div", { class: "clip-modal-head" },
      h("h2", {}, `Sound Effects — ${c.title}`),
      h("button", { class: "act small", type: "button", onclick: () => dlg.close() }, "✕ Close")),
    h("div", { class: "clip-modal-grid" },
      h("div", { class: "clip-modal-vid" },
        pvVid,
        h("div", { class: "row", style: "margin-top:.5rem;justify-content:center" },
          h("button", { class: "act tiny", type: "button", onclick: () => nudgeVid(-1) }, "−1 s"),
          h("button", { class: "act tiny", type: "button", onclick: () => nudgeVid(-0.5) }, "−0.5 s"),
          h("button", { class: "act tiny", type: "button", onclick: () => nudgeVid(0.5) }, "+0.5 s"),
          h("button", { class: "act tiny", type: "button", onclick: () => nudgeVid(1) }, "+1 s"))),
      h("div", { class: "clip-modal-side" },
        h("p", { class: "hint", style: "margin:0" }, "Scrub or play the video on the left — the time updates automatically. Add as many sounds as you like, then render all of them at once."),
        h("div", { class: "row" },
          h("label", { class: "hint" }, "At second:"), timeInp,
          searchInp),
        h("strong", { style: "font-size:.85rem" }, "Added to this clip:"),
        cueBox,
        h("strong", { style: "font-size:.85rem" }, "Sound Effects Library (33 numbered + Vine Boom):"),
        listBox,
        h("div", { class: "row" }, renderBtn, draftBtn, h("button", { class: "act", type: "button", onclick: () => dlg.close() }, "Cancel")))));
  dlg.addEventListener("close", () => { pvVid.pause(); if (_testAudio) _testAudio.pause(); dlg.remove(); });
  document.body.append(dlg);
  renderCues();
  renderCatalog();
  dlg.showModal();
}

function openSegmentsModal(c, vidEl, stagedSegs, onStage, onRender) {
  const baseStart = c.edit ? Number(c.edit.start || 0) : 0;
  const maxLen = c.edit ? Math.max(1, Number(c.edit.end - c.edit.start)) : 60;
  let segs = stagedSegs !== null && stagedSegs !== undefined
    ? stagedSegs.map(s => ({ start: Number(s.start), end: Number(s.end), mode: s.mode || "facecam_zoom" }))
    : (c.cam_segments || []).map(s => ({
        start: Math.max(0, Number((s.start - baseStart).toFixed(1))),
        end: Math.min(maxLen, Number((s.end - baseStart).toFixed(1))),
        mode: s.mode || "facecam_zoom",
      })).filter(s => s.end > s.start);

  if (vidEl && !vidEl.paused) vidEl.pause();
  const dlg = h("dialog", { class: "clip-modal" });
  const pvVid = h("video", { controls: true, preload: "metadata", playsinline: true,
    src: `/clips/${encodeURIComponent(c.id)}/final.mp4?v=${c.rev || 0}` });
  const initT = vidEl && vidEl.currentTime ? vidEl.currentTime : 0;
  pvVid.addEventListener("loadedmetadata", () => { if (initT > 0 && initT < pvVid.duration) pvVid.currentTime = initT; }, { once: true });

  const modeSel = h("select", { class: "inp" },
    h("option", { value: "facecam_zoom" }, "Facecam Zoom (Full 9:16)"),
    h("option", { value: "gameplay_zoom" }, "Gameplay Zoom (Full 9:16)"));
  const startInp = h("input", { type: "number", min: "0", max: String(Math.ceil(maxLen)), step: "0.5", value: initT.toFixed(1) });
  pvVid.addEventListener("timeupdate", () => { if (document.activeElement !== startInp) startInp.value = pvVid.currentTime.toFixed(1); });
  pvVid.addEventListener("seeked", () => { if (document.activeElement !== startInp) startInp.value = pvVid.currentTime.toFixed(1); });
  const durInp = h("input", { type: "number", min: "0.5", max: "30", step: "0.5", value: "5" });
  const segBox = h("div", { class: "cue-list" });

  const renderBtn = h("button", { class: "act go", type: "button", onclick: async () => {
    renderBtn.disabled = true;
    pvVid.pause();
    try {
      await onRender(segs);
      dlg.close();
    } catch (e) { toast(e.message, true); renderBtn.disabled = false; }
  } }, `Save & re-render (${segs.length})`);

  const renderSegs = () => {
    renderBtn.textContent = `Save & re-render (${segs.length})`;
    if (!segs.length) {
      segBox.replaceChildren(h("p", { class: "hint" }, "No zoom cuts yet — clip keeps your default layout throughout."));
      return;
    }
    segBox.replaceChildren(...segs.map((s, idx) => h("div", { class: "cue-item" },
      h("span", {}, `${s.start.toFixed(1)} s → ${s.end.toFixed(1)} s · `,
        h("strong", {}, s.mode === "facecam_zoom" ? "Facecam Zoom" : "Gameplay Zoom")),
      h("div", { class: "row" },
        h("button", { class: "act tiny", type: "button", onclick: () => { pvVid.currentTime = s.start; } }, "⏱ Jump"),
        h("button", { class: "act tiny no", type: "button", onclick: () => { segs.splice(idx, 1); renderSegs(); } }, "Remove")))));
  };

  const addBtn = h("button", { class: "act go", type: "button", onclick: () => {
    const s = Math.max(0, Math.min(maxLen - 0.5, Number(startInp.value) || 0));
    const d = Math.max(0.5, Number(durInp.value) || 5);
    const e = Math.min(maxLen, s + d);
    segs.push({ start: Number(s.toFixed(1)), end: Number(e.toFixed(1)), mode: modeSel.value });
    segs.sort((a, b) => a.start - b.start);
    renderSegs();
  } }, "+ Add zoom cut");

  const draftBtn = h("button", { class: "act", type: "button", onclick: () => {
    onStage(segs.map(s => ({ start: s.start, end: s.end, mode: s.mode })));
    toast(`Staged ${segs.length} zoom cut(s) — click "Save & re-render" in the editor when ready.`);
    dlg.close();
  } }, "Keep draft");

  dlg.append(
    h("div", { class: "clip-modal-head" },
      h("h2", {}, `Clip Shape / Zoom Cuts — ${c.title}`),
      h("button", { class: "act small", type: "button", onclick: () => dlg.close() }, "✕ Close")),
    h("div", { class: "clip-modal-grid" },
      h("div", { class: "clip-modal-vid" }, pvVid),
      h("div", { class: "clip-modal-side" },
        h("p", { class: "hint", style: "margin:0" }, "Scrub the video on the left, add multiple zoom cuts, then render once (or Keep draft to combine with sounds & trim)."),
        h("div", { class: "row" },
          modeSel,
          h("label", { class: "hint" }, "Start (s):"), startInp,
          h("label", { class: "hint" }, "Duration (s):"), durInp,
          addBtn),
        segBox,
        h("div", { class: "row" }, renderBtn, draftBtn, h("button", { class: "act", type: "button", onclick: () => dlg.close() }, "Cancel")))));
  dlg.addEventListener("close", () => { pvVid.pause(); dlg.remove(); });
  document.body.append(dlg);
  renderSegs();
  dlg.showModal();
}

/* ----------------------------------------------------------------- settings */
function SettingsView() {
  let root;
  const el = {};

  function pickFacecam(name, inputs, curGm, curFcOut, curGmOut) {
    openCropEditor(name, inputs.every(i => i.value !== "") ? inputs.map(i => Number(i.value)) : null, curGm, curFcOut, curGmOut, fc => {
      inputs.forEach((i, k) => { i.value = fc ? fc[k] : ""; });
      load();
    });
  }

  function channelRow(c) {
    const fc = c.facecam || [];
    const inputs = ["x", "y", "w", "h"].map((n, k) => h("input", { type: "number", min: "0", "aria-label": `Facecam ${n}`, value: fc[k] ?? "" }));
    const read = () => {
      const v = inputs.map(i => i.value);
      return v.every(x => x === "") ? null : v.map(Number);
    };
    return h("div", { class: "ch" },
      h("div", { class: "name" }, c.name),
      h("div", { class: "row" },
        h("button", { class: "act no", onclick: async () => {
          if (!confirm(`Stop watching ${c.name}?`)) return;
          try { await api("DELETE", `/api/channels/${encodeURIComponent(c.name)}`); toast(`Stopped watching ${c.name}`); load(); } catch (e) { toast(e.message, true); }
        } }, "Remove")),
      h("div", { class: "box" }, h("label", {}, "Facecam x, y, width, height"), inputs,
        h("button", { class: "act", onclick: () => pickFacecam(c.name, inputs, c.game_crop || null, c.facecam_out || null, c.game_out || null) }, "✂ Crop & Place Screen"),
        h("button", { class: "act", onclick: async () => {
          try { await api("POST", `/api/channels/${encodeURIComponent(c.name)}/facecam`, { facecam: read() }); toast("Facecam saved"); } catch (e) { toast(e.message, true); }
        } }, "Save")),
      h("p", { class: "hint", style: "grid-column:1/3;margin:0" }, "Leave the facecam empty for a blurred-background layout."));
  }

  function renderChannels(data) {
    const name = h("input", { type: "text", placeholder: "channel name or twitch.tv link", "aria-label": "Channel name", autocomplete: "off", size: "28" });
    const add = async () => {
      try { const n = await api("POST", "/api/channels", { name: name.value }); toast(`Now watching ${n.name}`); name.value = ""; load(); } catch (e) { toast(e.message, true); }
    };
    name.addEventListener("keydown", e => { if (e.key === "Enter") add(); });
    el.channels.replaceChildren(h("h2", {}, "Channels"),
      ...(data.channels.length ? data.channels.map(channelRow) : [h("p", { class: "empty" }, "No channels yet.")]),
      h("div", { class: "row", style: "margin-top:1rem" }, name, h("button", { class: "act go", onclick: add }, "Add channel")),
      h("p", { class: "hint" }, "Only clip streamers who allow it. A channel starts recording as soon as you add it."));
  }

  const HELP = {
    "general.clip_retain_hours": "Automatically delete finished clips after this many hours (0 = keep forever). Busy or queued clips are not deleted.",
    "spike.multiplier": "How many times faster than normal chat must be before a clip starts. Lower gives more clips.",
    "spike.min_messages": "Chat must also have at least this many messages in 20 seconds. Stops tiny chats from triggering.",
    "spike.cooldown_seconds": "Wait this long after a spike before another clip can start.",
    "clip.pre_seconds": "How much footage before the spike goes into the clip.",
    "clip.post_seconds": "How much footage after the spike goes into the clip.",
    "judge.min_score": "The AI scores each moment from 0 to 10. Moments below this are skipped.",
    "autopost.min_score": "Clips the AI scores this high or higher post themselves to Facebook + Instagram.",
    "autopost.max_per_day": "Safety cap on automatic posts per day (0 = no cap). Your own Post now presses don't count.",
    "autopost.batch_wait_seconds": "Wait this long before auto-posting so multiple spikes in a few minutes can be compared and only the best clip is posted (0 = instant).",
    "clip.face_height": "Height of the facecam strip on the 1920 px tall video. 720 matches the reference look; bigger = more face.",
    "clip.face_zoom": "How much around the face is shown. 2.0 is tight, 3.0 is wide. Applies to new clips.",
    "clip.title_seconds": "How long the hook title stays on screen. 0 keeps it for the whole clip.",
    "clip.caption_size": "Default caption scale percentage (60-160%). Also editable in Style & Captions.",
    "clip.caption_words": "Default words shown at once (0 = use the selected style's default).",
  };

  function renderDetection(data) {
    const inputs = [];
    const fields = [];
    for (const [section, keys] of Object.entries(data.limits)) {
      for (const [key, lim] of Object.entries(keys)) {
        const id = `f-${section}-${key}`;
        const input = h("input", { type: "number", id, min: lim.min, max: lim.max, step: Number.isInteger(lim.min) && key !== "multiplier" && key !== "min_score" ? "1" : "any", value: data.values[section][key] });
        inputs.push([section, key, input]);
        fields.push(h("div", { class: "field" }, h("label", { for: id }, lim.label), input, h("p", { class: "hint" }, HELP[`${section}.${key}`])));
      }
    }
    const apVals = data.values.autopost || {};
    const jVals = data.values.judge || {};
    const ctxInp = h("input", { type: "text", id: "f-judge-ctx", placeholder: "Leave blank for any content (podcasts, IRL, gaming, comedy, sports...)", value: jVals.context || "", style: "width:100%" });
    const briefPresets = [
      ["Fortnite Fails & Comedy", "Fortnite (Chapter 8 battle royale shooter game): funny fails, comedic comms, chokes, karma, clutch plays, and wild reactions."],
      ["Clutch & Hype Plays", "Competitive shooter & gaming highlights: insane clutches, sniper shots, squad wipes, and hype reactions."],
      ["Podcast & Hot Takes", "Podcast and interview clips: bold opinions, funny stories, debates, and sharp one-liners."],
      ["All Viral Moments", "Any funny, shocking, dramatic, or shareable creator moment across gaming, IRL, and reactions."],
    ];
    const briefChips = h("div", { class: "chips titles", style: "grid-column:2/4;margin:.1rem 0 .3rem" },
      ...briefPresets.map(([lbl, txt]) => h("button", { class: "chip", type: "button", style: "text-transform:none", onclick: () => { ctxInp.value = txt; } }, lbl)));
    const extraKeysInp = h("input", { type: "text", id: "f-judge-keys", placeholder: "Paste extra Gemini API keys separated by commas (rotates automatically if quota runs out)", value: jVals.extra_gemini_keys || "", style: "width:100%" });
    const tagsInp = h("input", { type: "text", id: "f-ap-tags", placeholder: "e.g. #fortnite #fortnitechapter8 #streamer #clips", value: apVals.caption_tags || "", style: "width:100%" });
    const ytCatSel = h("select", { class: "inp", id: "f-ap-ytcat" },
      ...[["20", "Gaming"], ["24", "Entertainment (All content)"], ["22", "People & Blogs / IRL"], ["23", "Comedy"], ["17", "Sports"], ["25", "News & Politics"], ["28", "Science & Tech"]].map(([v, l]) =>
        h("option", { value: v, selected: String(apVals.youtube_category || "20") === v }, l)));
    const enChk = h("input", { type: "checkbox", id: "f-ap-en", checked: apVals.enabled !== false });
    const fbChk = h("input", { type: "checkbox", id: "f-ap-fb", checked: !!apVals.facebook_enabled });
    const igChk = h("input", { type: "checkbox", id: "f-ap-ig", checked: apVals.instagram_enabled !== false });
    const ytChk = h("input", { type: "checkbox", id: "f-ap-yt", checked: !!apVals.youtube_enabled });
    const tkChk = h("input", { type: "checkbox", id: "f-ap-tk", checked: !!apVals.tiktok_enabled });
    fields.push(
      h("div", { class: "field wide" }, h("label", { for: "f-judge-ctx" }, "AI Brief (niche hint)"), ctxInp, h("p", { class: "hint" }, "Tell the AI what kind of moments to look for, or click a quick preset below:"), briefChips),
      h("div", { class: "field wide" }, h("label", { for: "f-judge-keys" }, "Backup Gemini keys"), extraKeysInp, h("p", { class: "hint" }, "Multi-key pool: add extra free Gemini API keys separated by commas for automatic rotation.")),
      h("div", { class: "field wide" }, h("label", { for: "f-ap-tags" }, "Default hashtags"), tagsInp, h("p", { class: "hint" }, "Always added after channel tag (e.g. #fortnite #fortnitechapter8 #streamer #clips).")),
      h("div", { class: "field wide" }, h("label", { for: "f-ap-ytcat" }, "YouTube category"), ytCatSel, h("p", { class: "hint" }, "Category used when uploading Shorts to YouTube.")),
      h("div", { class: "field" }, h("label", { for: "f-ap-en" }, "Auto-post ON"), enChk, h("p", { class: "hint" }, "Automatically post clips that meet the Auto-post minimum AI score.")),
      h("div", { class: "field" }, h("label", { for: "f-ap-fb" }, "Auto-post to Facebook"), fbChk, h("p", { class: "hint" }, "Untick this if you download Instagram clips and post to Facebook yourself.")),
      h("div", { class: "field" }, h("label", { for: "f-ap-ig" }, "Auto-post to Instagram"), igChk, h("p", { class: "hint" }, "Automatically publish high-scoring clips as Instagram Reels.")),
      h("div", { class: "field" }, h("label", { for: "f-ap-yt" }, "Auto-post to YouTube Shorts"), ytChk, h("p", { class: "hint" }, "Uses client_secret.json + youtube_token.json (run youtube-auth once).")),
      h("div", { class: "field" }, h("label", { for: "f-ap-tk" }, "Auto-post to TikTok"), tkChk, h("p", { class: "hint" }, "Requires TIKTOK_ACCESS_TOKEN in Windows env or config.toml."))
    );
    el.detection.replaceChildren(h("h2", {}, "Detection, layout & auto-post"), h("div", { class: "fields" }, fields),
      h("div", { class: "row", style: "margin-top:1rem" }, h("button", { class: "act go", onclick: async () => {
        const values = {};
        for (const [s, k, i] of inputs) (values[s] ||= {})[k] = i.value;
        (values.judge ||= {}).context = ctxInp.value;
        values.judge.extra_gemini_keys = extraKeysInp.value;
        (values.autopost ||= {}).enabled = enChk.checked;
        values.autopost.caption_tags = tagsInp.value;
        values.autopost.youtube_category = ytCatSel.value;
        values.autopost.facebook_enabled = fbChk.checked;
        values.autopost.instagram_enabled = igChk.checked;
        values.autopost.youtube_enabled = ytChk.checked;
        values.autopost.tiktok_enabled = tkChk.checked;
        try { await api("POST", "/api/settings", { values }); S.autopost = await api("GET", "/api/autopost"); toast("Settings saved. They apply right away."); } catch (e) { toast(e.message, true); }
      } }, "Save settings")),
      h("p", { class: "hint" }, "Saved to settings.json next to config.toml, which overrides it. Delete settings.json to go back to config.toml. Whisper, the AI model and video quality are set in config.toml and need a restart."));
  }

  async function renderHealth() {
    const out = h("ul", { class: "checks" });
    const result = h("p", { class: "note", hidden: true });
    const test = h("button", { class: "act", onclick: async () => {
      test.disabled = true; result.hidden = false; result.textContent = "Testing the AI judge...";
      try { const r = await api("POST", "/api/doctor/judge", {}); result.textContent = (r.ok ? "Works. " : "Problem. ") + r.message; } catch (e) { result.textContent = e.message; }
      test.disabled = false;
    } }, "Test AI judge");
    el.health.replaceChildren(h("h2", {}, "Health check"), out, h("div", { class: "row" }, test,
      h("button", { class: "act", onclick: renderHealth }, "Check again")), result);
    try {
      const checks = await api("GET", "/api/doctor");
      const word = { ok: "OK", warn: "Check", fail: "Problem" };
      out.replaceChildren(...checks.map(c => h("li", {}, h("span", {}, c.name), h("span", { class: "lvl " + c.level }, word[c.level]), h("span", {}, c.message))));
    } catch (e) { out.replaceChildren(h("li", {}, e.message)); }
  }

  async function load() {
    try {
      const data = await api("GET", "/api/settings");
      renderChannels(data); renderDetection(data);
    } catch (e) { toast(e.message, true); }
  }

  return {
    mount(r) {
      root = r;
      el.channels = h("section", { class: "panel" }); el.detection = h("section", { class: "panel" }); el.health = h("section", { class: "panel" });
      root.append(h("h1", {}, "Settings"), h("div", { class: "settings" }, el.channels, el.detection, el.health));
      load(); renderHealth();
    },
    update() {},
  };
}
views.settings = SettingsView;

/* ----------------------------------------------------------- style studio */
function StyleView() {
  let root, tab = "layout";
  let styles = {}, cfg = {}, presets = {};

  const TITLE_STYLES = [
    { id: "reference", name: "Reference", t1: "WAIT FOR", t2: "THE ENDING", c1: "#FFFFFF", c2: "#FF5C00" },
    { id: "white_pill", name: "White Pill", t1: "Nobody saw that coming!", t2: "", pillBg: "#FFFFFF", pillFg: "#111111" },
    { id: "purple_pill", name: "Purple Pill", t1: "NO WAY THAT HAPPENED", t2: "", pillBg: "#7C3AED", pillFg: "#FFFFFF" },
    { id: "black_pill", name: "Black Pill", t1: "HE WASN'T READY", t2: "", pillBg: "#111111", pillFg: "#FFE600" },
    { id: "crimson_pill", name: "Crimson Pill", t1: "THIS SHOULD BE ILLEGAL", t2: "", pillBg: "#D90429", pillFg: "#FFFFFF" },
    { id: "yellow_pop", name: "Yellow Pop", t1: "HE WASN'T", t2: "READY", c1: "#FFFFFF", c2: "#FFE600" },
    { id: "lime_pop", name: "Lime Pop", t1: "WAIT FOR", t2: "THE ENDING", c1: "#FFFFFF", c2: "#A8E10C" },
    { id: "red_alert", name: "Red Alert", t1: "THIS SHOULD BE", t2: "ILLEGAL", c1: "#FFFFFF", c2: "#FF2D2D" },
    { id: "neon_cyan", name: "Neon Cyan", t1: "HE ACTUALLY", t2: "SAID THAT", c1: "#FFFFFF", c2: "#00F0FF" },
    { id: "gold_rush", name: "Gold Rush", t1: "INSTANT", t2: "REGRET", c1: "#FFD700", c2: "#FF8C00" },
    { id: "hot_pink", name: "Hot Pink", t1: "CHAT WENT", t2: "CRAZY", c1: "#FFFFFF", c2: "#FF2A85" },
    { id: "minimal", name: "Minimal", t1: "WHAT JUST", t2: "HAPPENED", c1: "#FFFFFF", c2: "#FFFFFF" },
    { id: "none", name: "Off", t1: "Off", t2: "" },
  ];

  const LAYOUT_MODES = [
    { id: "gameplay_top", name: "Split", cls: "", desc: "Gameplay on top, facecam on bottom" },
    { id: "facecam_top", name: "Cam Top", cls: "camtop", desc: "Facecam on top, gameplay below" },
    { id: "face_bubble", name: "Face bubble", cls: "bub", desc: "Full gameplay + circular facecam bubble" },
    { id: "blurred", name: "Blur fit", cls: "blur", desc: "Full 16:9 gameplay on blurred background" },
    { id: "caption_bar", name: "Caption bar", cls: "cbar", desc: "16:9 gameplay with dark top & bottom bars" },
    { id: "card", name: "Card", cls: "cardbg", desc: "Facecam + gameplay card on blurred backdrop" },
    { id: "streamer_only", name: "Streamer only", cls: "sronly", desc: "Full-screen facecam reaction" },
    { id: "gameplay_only", name: "Gameplay only", cls: "gmonly", desc: "Full-screen gameplay edge-to-edge" },
    { id: "wide_zoom", name: "Wide + zoom", cls: "blur", desc: "74% wide gameplay on blurred backdrop" },
    { id: "big_streamer", name: "Big streamer", cls: "big", desc: "Tall facecam (57%) + gameplay above" },
    { id: "framed_stack", name: "Framed stack", cls: "framed", desc: "Framed gameplay + facecam stack" },
    { id: "neon_split", name: "Neon split", cls: "neon", desc: "Split with glowing cyan/pink divider" },
    { id: "custom", name: "Custom", cls: "camtop", desc: "Uses the custom 9:16 boxes from Crop & Place Screen" },
  ];

  const swatchCss = (id, s) => {
    if (id === "none") return { color: "var(--muted)", background: "transparent" };
    if (id === "pill") return { background: "#7C3AED", color: "#fff", borderRadius: "999px", padding: "0 .7rem" };
    if (id === "lime_box") return { background: "#A8E10C", color: "#0A0F0A", padding: "0 .6rem" };
    if (id === "classic_box") return { background: "rgba(17,17,17,.85)", color: "#fff", padding: "0 .5rem" };
    if (id === "tiktok") return { color: "#fff", textShadow: "-2px -1px 0 #00F0FF, 2px 1px 0 #FF2A85" };
    if (id === "cyber") return { color: "#00F0FF", textShadow: "0 0 8px #FF2A85" };
    if (id === "neon") return { color: "#00F0FF", textShadow: "0 0 10px #00F0FF" };
    if (id === "glow") return { color: "#fff", textShadow: "0 0 10px #38BDF8" };
    if (id === "typewriter") return { fontFamily: "var(--mono)", color: "#E2E8F0" };
    if (id === "cine") return { fontWeight: "400", fontSize: ".8rem", color: "#F3F4F6" };
    return { color: s.highlight || s.color, textShadow: "0 2px 3px #000" };
  };

  function renderPreview(phone, pvTitle, pvCap, pvLogo) {
    const lm = cfg.layout_mode || "facecam_top";
    const clsMap = {
      gameplay_top: "is-gtop",
      face_bubble: "is-bubble",
      blurred: "is-blurred",
      caption_bar: "is-blurred",
      wide_zoom: "is-blurred",
      streamer_only: "is-sronly",
      gameplay_only: "is-gmonly",
      big_streamer: "is-gtop is-big",
      neon_split: "is-gtop is-neon",
      framed_stack: "is-gtop is-framed",
      card: "is-blurred",
    };
    phone.className = "phone " + (clsMap[lm] || "");

    const ts = TITLE_STYLES.find(x => x.id === (cfg.title_style || "reference")) || TITLE_STYLES[0];
    const posCls = ["gameplay_top", "big_streamer", "neon_split", "framed_stack"].includes(lm) ? "pos-seam"
      : ["blurred", "face_bubble", "streamer_only", "gameplay_only", "card", "caption_bar", "wide_zoom"].includes(lm) ? "pos-mid" : "pos-top";
    pvTitle.className = `pv-title ${posCls} st-${ts.id}`;
    pvTitle.hidden = ts.id === "none";
    pvTitle.style.marginTop = `${Math.round((cfg.title_y_offset || 0) * 0.25)}px`;
    const t1 = pvTitle.querySelector(".t1"), t2 = pvTitle.querySelector(".t2");
    t1.textContent = ts.t1;
    t1.style.color = ts.pillFg || ts.c1 || "#FFFFFF";
    t2.textContent = ts.t2;
    t2.style.color = ts.c2 || "#FF5C00";

    const stId = cfg.caption_style || "highlight";
    const st = styles[stId] || {};
    pvCap.hidden = stId === "none";
    pvCap.style.marginBottom = `${Math.round(-(cfg.caption_y_offset || 0) * 0.25)}px`;
    if (!pvCap.hidden) {
      const span = pvCap.querySelector("span");
      const words = (cfg.caption_words || st.words || 3) === 1 ? ["WAIT!"] : ["NO", "WAY", "BRO!"];
      const caseMode = cfg.caption_case === "style" ? st.case : cfg.caption_case;
      const fmtWord = (w, idx) => caseMode === "lower" ? w.toLowerCase() : caseMode === "sentence" ? (idx ? w.toLowerCase() : w[0] + w.slice(1).toLowerCase()) : w.toUpperCase();
      const baseCol = cfg.caption_color || st.color || "#FFFFFF";
      const hiCol = cfg.caption_highlight || st.highlight || "#FFFF00";
      const scale = (cfg.caption_size || 100) / 100;
      const font = cfg.caption_font && cfg.caption_font !== "style" ? cfg.caption_font : (st.font || "Arial");
      const css = swatchCss(stId, st);
      Object.assign(span.style, {
        fontFamily: font === "Anton" ? "Impact, Anton, sans-serif" : font === "Consolas" ? "var(--mono)" : font,
        fontSize: `${(1.05 * scale).toFixed(2)}rem`,
        fontWeight: "800",
        background: css.background || "transparent",
        borderRadius: css.borderRadius || "5px",
        padding: css.padding || ".12rem .35rem",
        textShadow: cfg.caption_outline === "off" ? "none" : (css.textShadow || "0 2px 4px #000,-1px -1px 0 #000,1px -1px 0 #000,-1px 1px 0 #000,1px 1px 0 #000"),
      });
      span.replaceChildren(...words.map((w, idx) => h("span", {
        style: `padding:0 .18rem;color:${idx === words.length - 1 ? hiCol : baseCol}`,
      }, fmtWord(w, idx))));
    }

    if (pvLogo) {
      pvLogo.hidden = cfg.logo_enabled === false;
      const sc = Number(cfg.logo_scale || 55);
      const lx = Number(cfg.logo_x ?? 50);
      const ly = Number(cfg.logo_y ?? 14);
      pvLogo.style.width = `${sc}%`;
      pvLogo.style.left = `${lx}%`;
      pvLogo.style.top = `${ly}%`;
    }
  }

  function render() {
    const phone = h("div", { class: "phone" },
      h("div", { class: "pv-face" }, "Facecam"),
      h("div", { class: "pv-game" }, "Gameplay"),
      h("div", { class: "pv-title" }, h("span", { class: "t1" }), h("span", { class: "t2" })),
      h("div", { class: "pv-cap" }, h("span", {})),
      h("img", { class: "pv-logo", src: "/api/sponsor-logo.png", alt: "Sponsor logo", draggable: "false" }));
    const pvTitle = phone.querySelector(".pv-title");
    const pvCap = phone.querySelector(".pv-cap");
    const pvLogo = phone.querySelector(".pv-logo");
    const syncPreview = () => renderPreview(phone, pvTitle, pvCap, pvLogo);

    // Drag sponsor logo in X & Y on the 9:16 phone preview
    let lxRange = null, lyRange = null, lxOut = null, lyOut = null;
    pvLogo.addEventListener("pointerdown", e => {
      e.preventDefault();
      pvLogo.setPointerCapture(e.pointerId);
      const rect = phone.getBoundingClientRect();
      const onMove = mv => {
        const x = Math.max(0, Math.min(100, Math.round(((mv.clientX - rect.left) / rect.width) * 100)));
        const y = Math.max(0, Math.min(100, Math.round(((mv.clientY - rect.top) / rect.height) * 100)));
        cfg.logo_x = x; cfg.logo_y = y;
        if (lxRange) lxRange.value = x;
        if (lyRange) lyRange.value = y;
        if (lxOut) lxOut.textContent = `${x}%`;
        if (lyOut) lyOut.textContent = `${y}%`;
        syncPreview();
      };
      const onUp = () => {
        pvLogo.removeEventListener("pointermove", onMove);
        pvLogo.removeEventListener("pointerup", onUp);
      };
      pvLogo.addEventListener("pointermove", onMove);
      pvLogo.addEventListener("pointerup", onUp);
    });

    // Drag title & caption vertically on the 9:16 phone preview (480px tall = 1920px * 0.25)
    let tRange = null, cRange = null, tOut = null, cOut = null;
    const makeDrag = (el, key, getRange, getOut) => {
      el.addEventListener("pointerdown", e => {
        e.preventDefault();
        el.setPointerCapture(e.pointerId);
        const startY = e.clientY;
        const startOff = Number(cfg[key] || 0);
        const onMove = mv => {
          const v = Math.max(-800, Math.min(800, Math.round(startOff + (mv.clientY - startY) * 4)));
          cfg[key] = v;
          if (getRange()) getRange().value = v;
          if (getOut()) getOut().textContent = `${v > 0 ? "+" : ""}${v} px`;
          syncPreview();
        };
        const onUp = () => {
          el.removeEventListener("pointermove", onMove);
          el.removeEventListener("pointerup", onUp);
        };
        el.addEventListener("pointermove", onMove);
        el.addEventListener("pointerup", onUp);
      });
    };
    makeDrag(pvTitle, "title_y_offset", () => tRange, () => tOut);
    makeDrag(pvCap, "caption_y_offset", () => cRange, () => cOut);

    const posBox = h("div", { class: "panel ctrl-grid", style: "width:100%" },
      h("h2", {}, "Drag on preview or adjust"),
      (() => {
        tOut = h("span", { class: "hint" }, `${(cfg.title_y_offset || 0) > 0 ? "+" : ""}${cfg.title_y_offset || 0} px`);
        tRange = h("input", { type: "range", min: "-800", max: "800", step: "10", value: cfg.title_y_offset || 0, oninput: e => {
          cfg.title_y_offset = Number(e.target.value); tOut.textContent = `${cfg.title_y_offset > 0 ? "+" : ""}${cfg.title_y_offset} px`; syncPreview();
        } });
        return h("div", { class: "row", style: "justify-content:space-between" }, h("span", { class: "hint" }, "Title Y"), tRange, tOut);
      })(),
      (() => {
        cOut = h("span", { class: "hint" }, `${(cfg.caption_y_offset || 0) > 0 ? "+" : ""}${cfg.caption_y_offset || 0} px`);
        cRange = h("input", { type: "range", min: "-800", max: "800", step: "10", value: cfg.caption_y_offset || 0, oninput: e => {
          cfg.caption_y_offset = Number(e.target.value); cOut.textContent = `${cfg.caption_y_offset > 0 ? "+" : ""}${cfg.caption_y_offset} px`; syncPreview();
        } });
        return h("div", { class: "row", style: "justify-content:space-between" }, h("span", { class: "hint" }, "Caption Y"), cRange, cOut);
      })(),
      h("button", { class: "act small", type: "button", onclick: () => {
        cfg.title_y_offset = 0; cfg.caption_y_offset = 0;
        tRange.value = 0; cRange.value = 0; tOut.textContent = "0 px"; cOut.textContent = "0 px";
        syncPreview();
      } }, "Reset positions"));

    const saveBtn = h("button", { class: "act go", type: "button", onclick: async () => {
      saveBtn.disabled = true;
      try {
        await api("POST", "/api/settings", { values: { clip: cfg } });
        toast("Saved! New clips will use this style & layout.");
      } catch (e) { toast(e.message, true); }
      saveBtn.disabled = false;
    } }, "Use for new clips");

    const applyAllBtn = h("button", { class: "act", type: "button", onclick: async () => {
      if (!confirm("Re-render all non-posted clips using these settings?")) return;
      applyAllBtn.disabled = true;
      try {
        await api("POST", "/api/settings", { values: { clip: cfg } });
        const r = await api("POST", "/api/clips/apply-style", {});
        toast(r.queued ? `Queued ${r.queued} clip(s) to re-render!` : "No pending/approved clips to update.");
        await refreshClips();
      } catch (e) { toast(e.message, true); }
      applyAllBtn.disabled = false;
    } }, "Apply to all clips");

    const presetBtn = h("button", { class: "act", type: "button", onclick: async () => {
      const name = prompt("Name this preset (e.g. Podcast Split, Cam Bubble):");
      if (!name || !name.trim()) return;
      try {
        const r = await api("POST", "/api/presets", { name: name.trim(), values: cfg });
        presets = r.presets || {};
        toast(`Saved preset "${name.trim()}"`);
        render();
      } catch (e) { toast(e.message, true); }
    } }, "Save as preset…");

    const previewCol = h("div", { class: "phone-wrap" }, phone, posBox,
      h("p", { class: "hint", style: "text-align:center;max-width:260px" }, "Selected style & positions stay active for all future clips until you change them again."));

    const presetBar = Object.keys(presets).length ? h("div", { class: "preset-bar" },
      h("span", { class: "hint" }, "Presets:"),
      ...Object.entries(presets).map(([name, vals]) => h("span", { class: "preset-chip" },
        h("button", { type: "button", title: "Load preset", onclick: () => {
          cfg = Object.assign({}, cfg, vals);
          toast(`Loaded preset "${name}" — click "Use for new clips" to save.`);
          render();
        } }, name),
        h("button", { type: "button", class: "del", title: "Delete preset", onclick: async () => {
          const r = await api("DELETE", `/api/presets/${encodeURIComponent(name)}`);
          presets = r.presets || {};
          render();
        } }, "×")))) : null;

    const tabBar = h("div", { class: "st-tabs" },
      ...[["layout", "Style / Layout"], ["captions", "Captions"], ["title", "Title Style"], ["logo", "Sponsor Logo"]].map(([id, label]) =>
        h("button", { type: "button", "aria-pressed": String(tab === id), onclick: () => { tab = id; render(); } }, label)));

    const body = h("div", { class: "studio-panel" },
      h("div", { class: "studio-acts" }, applyAllBtn, saveBtn, presetBtn),
      presetBar,
      tabBar);

    if (tab === "captions") {
      const grid = h("div", { class: "style-grid" },
        ...Object.entries(styles).map(([id, s]) => {
          const sample = id === "none" ? "Off" : id === "pill" ? "PILL" : id === "lime_box" ? "LIME" : id === "tiktok" ? "tik tok" : id === "cyber" ? "CYBER" : id === "cine" ? "a quiet line" : id === "one_word" ? "WORD" : id === "karaoke" ? "SING IT" : id === "beast" ? "BIG WIN" : id === "typewriter" ? "type_" : s.name.toUpperCase();
          const sw = h("div", { class: "st-swatch", style: swatchCss(id, s) }, sample);
          return h("button", {
            type: "button", class: "st-card", "aria-pressed": String((cfg.caption_style || "highlight") === id),
            title: s.desc,
            onclick: e => {
              cfg.caption_style = id;
              grid.querySelectorAll(".st-card").forEach(b => b.setAttribute("aria-pressed", "false"));
              e.currentTarget.setAttribute("aria-pressed", "true");
              syncPreview();
            },
          }, sw, h("span", { class: "st-name" }, s.name));
        }));

      const fontSel = h("select", { class: "inp", onchange: e => { cfg.caption_font = e.target.value; syncPreview(); } },
        ...[["style", "Style's own"], ["Anton", "Anton"], ["Arial", "Arial"], ["Bahnschrift", "Bahnschrift"], ["Impact", "Impact"], ["Consolas", "Consolas"], ["Georgia", "Georgia"]].map(([v, l]) =>
          h("option", { value: v, selected: (cfg.caption_font || "Arial") === v }, l)));

      const sizeOut = h("span", { class: "hint" }, `${cfg.caption_size || 100}%`);
      const sizeInp = h("input", { type: "range", min: "60", max: "160", step: "5", value: cfg.caption_size || 100, oninput: e => {
        cfg.caption_size = Number(e.target.value); sizeOut.textContent = `${cfg.caption_size}%`; syncPreview();
      } });

      const pillGroup = (opts, cur, onPick) => {
        const box = h("div", { class: "pill-opts" });
        opts.forEach(([val, lbl]) => {
          const btn = h("button", { type: "button", "aria-pressed": String(cur === val), onclick: () => {
            onPick(val);
            box.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", "false"));
            btn.setAttribute("aria-pressed", "true");
            syncPreview();
          } }, lbl);
          box.append(btn);
        });
        return box;
      };

      const colInp = h("input", { type: "color", value: cfg.caption_color || "#FFFFFF", oninput: e => { cfg.caption_color = e.target.value; syncPreview(); } });
      const hiInp = h("input", { type: "color", value: cfg.caption_highlight || "#FFFF00", oninput: e => { cfg.caption_highlight = e.target.value; syncPreview(); } });

      body.append(
        h("section", { class: "panel" }, h("h2", {}, "Caption style"), grid),
        h("section", { class: "panel ctrl-grid" },
          h("h2", {}, "Text & colour"),
          h("div", { class: "ctrl-row" }, h("label", {}, "Font"), fontSel),
          h("div", { class: "ctrl-row" }, h("label", {}, "Size"), h("div", { class: "row" }, sizeInp, sizeOut)),
          h("div", { class: "ctrl-row" }, h("span", { class: "lbl" }, "Letters"), pillGroup([["style", "Style"], ["upper", "ABC"], ["lower", "abc"], ["sentence", "Abc"]], cfg.caption_case || "style", v => { cfg.caption_case = v; })),
          h("div", { class: "ctrl-row" }, h("span", { class: "lbl" }, "Words at a time"), pillGroup([[0, "Style"], [1, "1"], [2, "2"], [3, "3"], [4, "4"], [5, "5"]], Number(cfg.caption_words || 0), v => { cfg.caption_words = v; })),
          h("div", { class: "ctrl-row" }, h("span", { class: "lbl" }, "Text colour"), h("div", { class: "row" }, colInp, h("button", { class: "act small", type: "button", onclick: () => { cfg.caption_color = ""; colInp.value = "#FFFFFF"; syncPreview(); } }, "Reset"))),
          h("div", { class: "ctrl-row" }, h("span", { class: "lbl" }, "Highlight colour"), h("div", { class: "row" }, hiInp, h("button", { class: "act small", type: "button", onclick: () => { cfg.caption_highlight = ""; hiInp.value = "#FFFF00"; syncPreview(); } }, "Reset"))),
          h("div", { class: "ctrl-row" }, h("span", { class: "lbl" }, "Outline"), pillGroup([["auto", "Auto"], ["on", "On"], ["off", "Off"]], cfg.caption_outline || "auto", v => { cfg.caption_outline = v; }))));
    } else if (tab === "title") {
      const tgrid = h("div", { class: "style-grid" },
        ...TITLE_STYLES.map(ts => {
          const sw = ts.pillBg
            ? h("div", { class: "st-swatch", style: `background:${ts.pillBg};color:${ts.pillFg};font-size:.66rem;padding:0 .5rem;border-radius:999px` }, ts.name)
            : ts.id === "none"
              ? h("div", { class: "st-swatch", style: "color:var(--muted)" }, "Off")
              : h("div", { class: "st-swatch", style: "font-family:Impact,sans-serif;font-size:.75rem;line-height:1" }, h("div", { style: `color:${ts.c1 || "#fff"}` }, ts.t1), h("div", { style: `color:${ts.c2}` }, ts.t2));
          return h("button", {
            type: "button", class: "st-card", "aria-pressed": String((cfg.title_style || "reference") === ts.id),
            onclick: e => {
              cfg.title_style = ts.id;
              cfg.title_hold_left = ts.id === "none" ? 0 : 4;
              tgrid.querySelectorAll(".st-card").forEach(b => b.setAttribute("aria-pressed", "false"));
              e.currentTarget.setAttribute("aria-pressed", "true");
              syncPreview();
            },
          }, sw, h("span", { class: "st-name" }, ts.name));
        }));
      const rotChk = h("input", { type: "checkbox", checked: cfg.title_rotate !== false, onchange: e => { cfg.title_rotate = e.target.checked; } });
      const tSec = h("input", { type: "number", min: "0", max: "90", value: cfg.title_seconds ?? 0, oninput: e => { cfg.title_seconds = Number(e.target.value); } });
      body.append(
        h("section", { class: "panel" }, h("h2", {}, "Title style"), tgrid,
          h("p", { class: "hint", style: "margin-top:.6rem" },
            cfg.title_hold_left > 0
              ? `Using "${cfg.title_style}" for the next ${cfg.title_hold_left} clip(s), then alternating automatically.`
              : "Title styles alternate one by one on each new clip. Picking one uses it for the next 4 clips, then resumes alternating.")),
        h("section", { class: "panel ctrl-grid" },
          h("div", { class: "ctrl-row" }, h("label", {}, "Alternate per clip"), h("label", { class: "row" }, rotChk, h("span", { class: "hint" }, "Use a different title style for each clip (after 4 clips on a chosen style)"))),
          h("div", { class: "ctrl-row" }, h("label", {}, "Title duration (s)"), h("div", { class: "row" }, tSec, h("span", { class: "hint" }, "0 = stays on screen the whole clip")))));
    } else if (tab === "logo") {
      const enChk = h("input", { type: "checkbox", checked: cfg.logo_enabled !== false, onchange: e => { cfg.logo_enabled = e.target.checked; syncPreview(); } });
      const vbChk = h("input", { type: "checkbox", checked: cfg.vine_boom !== false, onchange: e => { cfg.vine_boom = e.target.checked; } });
      const scOut = h("span", { class: "hint" }, `${cfg.logo_scale || 55}%`);
      const scInp = h("input", { type: "range", min: "20", max: "120", step: "5", value: cfg.logo_scale || 55, oninput: e => {
        cfg.logo_scale = Number(e.target.value); scOut.textContent = `${cfg.logo_scale}%`; syncPreview();
      } });
      lxOut = h("span", { class: "hint" }, `${cfg.logo_x ?? 50}%`);
      lxRange = h("input", { type: "range", min: "0", max: "100", step: "1", value: cfg.logo_x ?? 50, oninput: e => {
        cfg.logo_x = Number(e.target.value); lxOut.textContent = `${cfg.logo_x}%`; syncPreview();
      } });
      lyOut = h("span", { class: "hint" }, `${cfg.logo_y ?? 14}%`);
      lyRange = h("input", { type: "range", min: "0", max: "100", step: "1", value: cfg.logo_y ?? 14, oninput: e => {
        cfg.logo_y = Number(e.target.value); lyOut.textContent = `${cfg.logo_y}%`; syncPreview();
      } });
      body.append(
        h("section", { class: "panel ctrl-grid" },
          h("h2", {}, "Animated Sponsor Logo (Vavada)"),
          h("p", { class: "hint" }, "Plays continuously with the green screen removed. Drag the logo directly on the 9:16 preview or use the sliders below."),
          h("div", { class: "ctrl-row" }, h("label", {}, "Show on every clip"), enChk),
          h("div", { class: "ctrl-row" }, h("label", {}, "Vine boom SFX"), h("label", { class: "row" }, vbChk, h("span", { class: "hint" }, "Play Vine boom when AI catches a dumb moment"))),
          h("div", { class: "ctrl-row" }, h("label", {}, "Logo size"), h("div", { class: "row" }, scInp, scOut)),
          h("div", { class: "ctrl-row" }, h("label", {}, "Horizontal (X)"), h("div", { class: "row" }, lxRange, lxOut)),
          h("div", { class: "ctrl-row" }, h("label", {}, "Vertical (Y)"), h("div", { class: "row" }, lyRange, lyOut)),
          h("div", { class: "row" }, h("button", { class: "act small", type: "button", onclick: () => {
            cfg.logo_x = 50; cfg.logo_y = 14; cfg.logo_scale = 55;
            lxRange.value = 50; lyRange.value = 14; scInp.value = 55;
            lxOut.textContent = "50%"; lyOut.textContent = "14%"; scOut.textContent = "55%";
            syncPreview();
          } }, "Reset logo position"))));
    } else {
      const lgrid = h("div", { class: "lay-grid" },
        ...LAYOUT_MODES.map(m => h("button", {
          type: "button", class: "st-card", title: m.desc,
          "aria-pressed": String((cfg.layout_mode || "facecam_top") === m.id),
          onclick: e => {
            cfg.layout_mode = m.id;
            lgrid.querySelectorAll(".st-card").forEach(b => b.setAttribute("aria-pressed", "false"));
            e.currentTarget.setAttribute("aria-pressed", "true");
            syncPreview();
          },
        },
        h("div", { class: `lay-thumb ${m.cls}` }, h("div", { class: "lg" }), h("div", { class: "lf" })),
        h("span", { class: "st-name" }, m.name))));
      const FRAME_MODES = [
        { id: "fill", name: "Edge-to-Edge (No Blur)", desc: "Shows as much gameplay as possible edge-to-edge with no blurred bars" },
        { id: "wide", name: "Wide (72% on Blur)", desc: "Wider view with blurred top/bottom bars" },
      ];
      const fgrid = h("div", { class: "ctrl-grid" },
        ...FRAME_MODES.map(m => h("button", {
          type: "button", class: "st-card", style: "justify-items:start;text-align:left;padding:.8rem 1rem",
          "aria-pressed": String((cfg.untracked_view || "fill") === m.id),
          onclick: e => {
            cfg.untracked_view = m.id;
            fgrid.querySelectorAll(".st-card").forEach(b => b.setAttribute("aria-pressed", "false"));
            e.currentTarget.setAttribute("aria-pressed", "true");
          },
        }, h("strong", {}, m.name), h("span", { class: "hint" }, m.desc))));
      const fh = h("input", { type: "number", min: "400", max: "1100", value: cfg.face_height || 720, oninput: e => { cfg.face_height = Number(e.target.value); } });
      const fz = h("input", { type: "number", min: "1.5", max: "5", step: "0.1", value: cfg.face_zoom || 2.6, oninput: e => { cfg.face_zoom = Number(e.target.value); } });
      body.append(
        h("section", { class: "panel" }, h("h2", {}, "Layout"), lgrid),
        h("section", { class: "panel" }, h("h2", {}, "Gameplay Framing"), fgrid),
        h("section", { class: "panel ctrl-grid" },
          h("div", { class: "ctrl-row" }, h("label", {}, "Facecam height (px)"), fh),
          h("div", { class: "ctrl-row" }, h("label", {}, "Facecam zoom-out"), fz)));
    }

    syncPreview();
    root.replaceChildren(h("h1", {}, "Style & Captions"), h("div", { class: "studio" }, previewCol, body));
  }

  return {
    async mount(r) {
      root = r;
      root.replaceChildren(h("p", { class: "hint" }, "Loading styles…"));
      try {
        const [stData, setData, preData] = await Promise.all([api("GET", "/api/styles"), api("GET", "/api/settings"), api("GET", "/api/presets")]);
        styles = stData.caption_styles || {};
        cfg = Object.assign({}, setData.values.clip || {});
        presets = preData.presets || {};
        render();
      } catch (e) { toast(e.message, true); }
    },
    update() {},
  };
}
views.style = StyleView;

/* ------------------------------------------------------- sidebar sessions */
function updateSessions(L) {
  const box = $("#sessions");
  if (!box) return;
  if (!L || !L.channels || !L.channels.length) {
    box.replaceChildren(h("p", { class: "hint" }, "No channels yet."));
    return;
  }
  const live = L.channels.filter(c => c.state === "recording").length;
  const rows = L.channels.map(c => h("div", { class: "sess-row" },
    h("span", { class: "avatar" }, c.name[0]),
    h("div", {}, h("div", {}, c.name),
      h("div", { class: "sub" }, c.state === "recording" ? "live · recording" : c.state === "connecting" ? "connecting…" : "offline")),
    h("span", { class: "n" }, c.state === "recording" ? "●" : "○")));
  box.replaceChildren(
    h("p", { class: "hint" }, `${live} live · ${L.channels.length - live} offline`),
    ...rows);
}

/* -------------------------------------------------------------------- start */
let clipTimer = null;
async function refreshClips() {
  clearTimeout(clipTimer);
  try { S.clips = await api("GET", "/api/clips"); } catch (e) { /* keep the old list */ }
  renderChrome();
  if (S.view) S.view.update();
  // Poll fast while a clip is rendering or posting, slowly otherwise.
  clipTimer = setTimeout(refreshClips, S.clips.some(c => c.busy) ? 2000 : 10000);
}
let apLastFetch = 0;
async function refreshLive() {
  try { S.live = await api("GET", "/api/live"); } catch (e) { S.live = { running: false, offline: true }; }
  let apUpdated = false;
  if (Date.now() - apLastFetch > 10000) {
    apLastFetch = Date.now();
    try { S.autopost = await api("GET", "/api/autopost"); apUpdated = true; } catch (e) { /* keep the old status */ }
  }
  renderChrome();
  if (S.view && (S.viewName === "live" || apUpdated)) S.view.update();
}

function openUrlClipModal() {
  const dlg = h("dialog", { class: "clip-modal vod-modal" });
  const source = sourcePlayer();
  const fmtVodSec = s => {
    const n = Math.max(0, Math.round(Number(s) || 0));
    const hrs = Math.floor(n / 3600), mins = Math.floor((n % 3600) / 60), secs = n % 60;
    const p = v => String(v).padStart(2, "0");
    return hrs ? `${hrs}:${p(mins)}:${p(secs)}` : `${mins}:${p(secs)}`;
  };

  const urlInp = h("input", { type: "text", id: "source-video-url", placeholder: "https://youtube.com/watch?v=... or https://twitch.tv/videos/..." });
  const chInp = h("input", { type: "text", placeholder: "Streamer / tag (auto-detected if blank)", style: "width:100%" });
  const startInp = h("input", { type: "text", placeholder: "Start e.g. 12:00 (blank = full)" });
  const endInp = h("input", { type: "text", placeholder: "End e.g. 45:00 (optional)" });
  const cntSel = h("select", { class: "inp" },
    h("option", { value: "1" }, "Top 1 Short"),
    h("option", { value: "2", selected: true }, "Top 2 Shorts"),
    h("option", { value: "3" }, "Top 3 Shorts"),
    h("option", { value: "5" }, "Top 5 Shorts"));
  const briefInp = h("input", { type: "text", placeholder: "What to look for (e.g. funniest fails, clutch wins, heated debates)...", style: "width:100%" });

  const presets = [
    ["😂 Funny moments", "funny moments, comedic fails, unexpected laughs, and chat explosions"],
    ["🎯 Clutches & snipes", "insane 1vX clutches, crazy snipes, high-skill kills, and hyped reactions"],
    ["🔥 Hot takes & debates", "bold opinions, heated arguments, quotable rants, and spicy takes"],
    ["💀 Fails & rage", "hilarious chokes, rage moments, jumpscares, and unlucky deaths"],
  ];
  const briefPills = h("div", { class: "pill-opts", style: "margin-top:.35rem" });
  const setPreset = (txt, activeBtn) => {
    briefInp.value = txt;
    for (const b of briefPills.children) b.setAttribute("aria-pressed", String(b === activeBtn));
  };
  for (const [label, txt] of presets) {
    const b = h("button", { type: "button", "aria-pressed": "false", onclick: () => setPreset(txt, b) }, label);
    briefPills.append(b);
  }

  const progWrap = h("div", { style: "display:none;margin:.75rem 0" });
  const progTxt = h("div", { class: "hint", style: "color:var(--cyan);font-weight:600;margin-bottom:.35rem" }, "Scanning…");
  progWrap.append(progTxt, h("div", { class: "busy active" }, h("i")));
  const analysisTitle = h("strong", {}, "YouTube analysis");
  const analysisMessage = h("p", { role: "status" });
  const analysisPulse = h("div", { class: "busy active", "aria-hidden": "true" }, h("i"));
  const analysisImage = h("img", { alt: "", hidden: true, referrerpolicy: "no-referrer" });
  const analysisView = h("section", { class: "analysis-preview", hidden: true },
    analysisImage, h("div", {}, analysisTitle, analysisMessage, analysisPulse));
  function showAnalysis(message, state = {}, active = true) {
    source.clear();
    analysisView.hidden = false;
    analysisMessage.textContent = message;
    analysisPulse.hidden = !active;
    if (state.title) analysisTitle.textContent = state.title;
    if (state.thumbnail && /^https:\/\//i.test(state.thumbnail)) {
      analysisImage.src = state.thumbnail;
      analysisImage.hidden = false;
    }
  }
  async function waitForYouTubeClips(scanId) {
    while (!cancelled) {
      const state = await api("GET", `/api/vod/scan/${encodeURIComponent(scanId)}`);
      if (cancelled) return;
      if (state.error) throw new Error(state.error);
      showAnalysis(state.done ? "Clips ready in My clips." : state.progress, state, !state.done);
      if (state.done) { await refreshClips(); return; }
      await new Promise(resolve => setTimeout(resolve, 900));
    }
  }
  const errBox = h("p", { class: "err", style: "display:none" });
  const resWrap = h("div", { class: "vod-results" });

  let cancelled = false;
  dlg.addEventListener("close", () => { cancelled = true; source.clear(); dlg.remove(); });

  const queueMoments = async (url, chVal, moments, btn) => {
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = "Queuing…";
    try {
      const { scan_id } = await api("POST", "/api/clip-url", {
        url,
        channel: chVal,
        brief: briefInp.value.trim(),
        moments,
        scan_ai: false,
      });
      btn.textContent = "✓ Queued";
      if (isYouTube(url)) {
        showAnalysis("Making clips from the selected moments…");
        analysisView.scrollIntoView({ block: "nearest" });
        await waitForYouTubeClips(scan_id);
        if (!cancelled) btn.textContent = "✓ Ready";
        return;
      }
      if (moments.length === 1) source.show(url, moments[0].start);
      toast(`Queued ${moments.length} viral Short${moments.length > 1 ? "s" : ""} — rendering in Live Activity / My clips.`);
    } catch (e) {
      btn.disabled = false;
      btn.textContent = orig;
      if (isYouTube(url)) showAnalysis(e.message, {}, false);
      toast(e.message, true);
    }
  };

  const renderResults = (res) => {
    resWrap.replaceChildren();
    const moments = res.moments || [];
    const youtube = isYouTube(res.url);
    const chVal = chInp.value.trim() || res.channel || "";
    const topCount = Math.min(moments.length, Number(cntSel.value) || 2);

    const preview = h("div", { class: "vod-preview" },
      res.thumbnail ? h("img", { class: "vod-thumb", src: res.thumbnail, alt: "" }) : null,
      h("div", { class: "vod-meta" },
        h("div", { class: "badges", style: "margin:0 0 .25rem" },
          h("span", { class: "badge good" }, `${moments.length} viral moment${moments.length === 1 ? "" : "s"}`),
          h("span", { class: "badge" }, ({ captions: "Video captions", whisper: "Whisper transcript", audio_peaks: "Audio energy peaks" })[res.source] || "Video"),
          res.duration ? h("span", { class: "badge" }, fmtVodSec(res.duration)) : null),
        h("h3", { style: "margin:.15rem 0;font-size:1.05rem" }, res.title || res.url),
        res.note ? h("p", { class: "hint", style: "margin:.2rem 0 0" }, res.note) : null),
      youtube ? null : h("button", { class: "act small", type: "button", onclick: () => source.show(res.url) }, "Watch full video"),
      moments.length ? h("button", { class: "act go", type: "button", style: "margin-left:auto", onclick: e =>
        queueMoments(res.url, chVal, moments.slice(0, topCount), e.currentTarget)
      }, `⚡ Make Top ${topCount} Short${topCount > 1 ? "s" : ""}`) : null);

    const list = h("div", { class: "moment-list" });
    moments.forEach((m, i) => {
      const sc = Number(m.score) || 0;
      const cls = sc >= 8 ? "good" : (sc >= 6 ? "mid" : "low");
      const cardEl = h("div", { class: "moment-card", style: `animation-delay:${i * 45}ms` },
        h("div", { class: "moment-top" },
          h("div", { class: "badges", style: "margin:0" },
            h("span", { class: "badge " + cls }, `AI ${sc}/10`),
            h("span", { class: "badge" }, `${fmtVodSec(m.start)} → ${fmtVodSec(m.end)} (${Math.round(m.duration || (m.end - m.start))}s)`),
            m.funny ? h("span", { class: "badge good" }, "😂 Funny") : null),
          youtube ? null : h("button", { class: "act small", type: "button", onclick: () => {
            source.show(res.url, m.start);
            source.element.scrollIntoView({ block: "nearest" });
          } }, "Watch moment"),
          h("button", { class: "act small go", type: "button", onclick: e =>
            queueMoments(res.url, chVal, [m], e.currentTarget)
          }, "✂ Make Short")),
        h("div", { class: "moment-title" }, m.title || `Moment ${i + 1}`),
        m.summary ? h("p", { class: "hint", style: "margin:.15rem 0 0" }, m.summary) : null,
        m.reason ? h("p", { class: "moment-why" }, m.reason) : null);
      list.append(cardEl);
    });
    resWrap.append(preview, list);
  };

  const scanBtn = h("button", { class: "act go", type: "button", onclick: async () => {
    const url = urlInp.value.trim();
    if (!url) return toast("Paste a YouTube or Twitch link first.", true);
    const youtube = isYouTube(url);
    scanBtn.disabled = true;
    autoBtn.disabled = true;
    errBox.style.display = "none";
    progWrap.style.display = youtube ? "none" : "block";
    progTxt.textContent = "Starting AI viral scan…";
    resWrap.replaceChildren();
    analysisView.hidden = !youtube;
    analysisImage.hidden = true;
    analysisTitle.textContent = "YouTube analysis";
    if (youtube) showAnalysis("Starting the video scan…");
    else source.show(url);
    try {
      const { scan_id } = await api("POST", "/api/vod/scan", {
        url,
        channel: chInp.value.trim(),
        start: startInp.value.trim(),
        end: endInp.value.trim(),
        brief: briefInp.value.trim(),
        max_moments: 6,
      });
      while (!cancelled && dlg.isConnected) {
        await new Promise(r => setTimeout(r, 900));
        if (cancelled || !dlg.isConnected) return;
        const st = await api("GET", `/api/vod/scan/${encodeURIComponent(scan_id)}`);
        if (youtube) showAnalysis(st.done
          ? (st.error || `Found ${st.result?.moments?.length || 0} suggested moments.`)
          : st.progress, st.result || st, !st.done);
        if (st.progress) progTxt.textContent = st.progress;
        if (st.done) {
          progWrap.style.display = "none";
          if (st.error || !st.result || !st.result.ok) {
            errBox.textContent = st.error || (st.result && st.result.note) || "Scan failed.";
            errBox.style.display = "block";
          } else {
            renderResults(st.result);
          }
          break;
        }
      }
    } catch (e) {
      progWrap.style.display = "none";
      errBox.textContent = e.message;
      errBox.style.display = "block";
      if (youtube) showAnalysis(e.message, {}, false);
    } finally {
      scanBtn.disabled = false;
      autoBtn.disabled = false;
    }
  } }, "🔍 Find Viral Moments");

  const autoBtn = h("button", { class: "act", type: "button", onclick: async () => {
    const url = urlInp.value.trim();
    if (!url) return toast("Paste a YouTube or Twitch link first.", true);
    const youtube = isYouTube(url);
    autoBtn.disabled = true;
    scanBtn.disabled = true;
    analysisView.hidden = !youtube;
    analysisImage.hidden = true;
    analysisTitle.textContent = "YouTube analysis";
    if (youtube) showAnalysis("Queuing the video for analysis…");
    else source.show(url);
    try {
      const { scan_id } = await api("POST", "/api/clip-url", {
        url,
        channel: chInp.value.trim(),
        start: startInp.value.trim(),
        end: endInp.value.trim(),
        brief: briefInp.value.trim(),
        duration: 60,
        count: Number(cntSel.value) || 2,
        scan_ai: true,
      });
      if (youtube) {
        await waitForYouTubeClips(scan_id);
        autoBtn.textContent = "Auto-Scan & Clip Now";
        return;
      }
      toast("Auto-scanning URL & rendering viral Shorts… watch Live Activity or My clips.");
      autoBtn.textContent = "✓ Queued";
      scanBtn.disabled = false;
    } catch (e) {
      if (youtube) showAnalysis(e.message, {}, false);
      toast(e.message, true);
      autoBtn.disabled = false;
      scanBtn.disabled = false;
    } finally {
      if (youtube) autoBtn.disabled = scanBtn.disabled = false;
    }
  } }, "⚡ Auto-Scan & Clip Now");

  const fileInp = h("input", { type: "file", id: "local-mp4", accept: ".mp4,video/mp4" });
  const fileBtn = h("button", { class: "act", type: "button", disabled: true, onclick: async () => {
    const file = fileInp.files[0];
    if (!file) return;
    fileBtn.disabled = fileInp.disabled = true;
    progWrap.style.display = "block";
    progTxt.textContent = "Importing MP4…";
    errBox.style.display = "none";
    try {
      const params = new URLSearchParams({ channel: chInp.value.trim() || file.name.replace(/\.mp4$/i, ""),
        start: startInp.value.trim(), end: endInp.value.trim(), count: cntSel.value });
      const response = await fetch(`/api/clip-file?${params}`, {
        method: "POST", headers: { "Content-Type": "video/mp4" }, body: file,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "MP4 import failed.");
      progTxt.textContent = "Finding and rendering clips… You can close this window.";
      while (!cancelled) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (cancelled) return;
        const st = await api("GET", `/api/vod/scan/${encodeURIComponent(result.scan_id)}`);
        if (st.error) throw new Error(st.error);
        if (st.done) {
          await refreshClips();
          toast(`Created ${st.result.clips.length} clip(s) from the MP4.`);
          progTxt.textContent = "Clips ready in My clips.";
          break;
        }
      }
    } catch (e) {
      errBox.textContent = e.message;
      errBox.style.display = "block";
    } finally {
      fileBtn.disabled = fileInp.disabled = false;
      progWrap.style.display = "none";
    }
  } }, "Create clips from MP4");
  fileInp.addEventListener("change", () => {
    fileBtn.disabled = !fileInp.files.length;
    if (fileInp.files[0]) source.show(fileInp.files[0], 0, true);
    else source.clear();
  });
  const watchLink = h("button", { class: "act small", type: "button", onclick: () => {
    if (!urlInp.value.trim()) return toast("Paste a video link first.", true);
    source.show(urlInp.value.trim());
  } }, "Watch");
  urlInp.addEventListener("input", () => { watchLink.hidden = isYouTube(urlInp.value.trim()); });

  dlg.append(
    h("div", { class: "clip-modal-head" },
      h("div", {},
        h("h2", { style: "margin:0" }, "Create clips from a recording")),
      h("button", { class: "act small", type: "button", onclick: () => dlg.close() }, "✕ Close")),
    h("p", { class: "hint" }, "Paste any YouTube video or Twitch VOD/clip. AI reads the transcript & energy peaks to surface ranked Shorts moments — preview them first or auto-clip in 1 click."),
    h("div", { class: "ctrl-grid", style: "margin:.85rem 0" },
      h("div", { class: "ctrl-row" }, h("label", { for: "source-video-url" }, "Video / VOD URL"),
        h("div", { class: "row source-url-row" }, urlInp, watchLink)),
      h("div", { class: "ctrl-row" }, h("label", { for: "local-mp4" }, "Or choose an MP4"), fileInp),
      h("div", { class: "ctrl-row" },
        h("label", {}, "Time Range"),
        h("div", { class: "row" }, startInp, h("span", { class: "hint" }, "to"), endInp)),
      h("div", { class: "ctrl-row" },
        h("label", {}, "Streamer / Batch"),
        h("div", { class: "row", style: "flex:1" }, h("div", { style: "flex:1;min-width:160px" }, chInp), cntSel)),
      h("div", { class: "ctrl-row", style: "align-items:start" },
        h("label", { style: "padding-top:.4rem" }, "AI Brief"),
        h("div", {}, briefInp, briefPills))),
    h("div", { class: "row", style: "margin-bottom:.35rem" },
      scanBtn, autoBtn, fileBtn,
      h("button", { class: "act", type: "button", style: "margin-left:auto", onclick: () => dlg.close() }, "Cancel")),
    progWrap,
    errBox,
    analysisView,
    source.element,
    resWrap);
  document.body.append(dlg);
  dlg.showModal();
  urlInp.focus();
}

document.getElementById("clip-url-top").addEventListener("click", () => openUrlClipModal());
document.getElementById("clip-now-top").addEventListener("click", e => {
  e.preventDefault();
  if (S.viewName === "live" && S.view && S.view.clipNow) S.view.clipNow();
  else location.hash = "#live";
});
window.addEventListener("hashchange", route);
route();
refreshClips(); refreshLive();
setInterval(refreshLive, 2000);
