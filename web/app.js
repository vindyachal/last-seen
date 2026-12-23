'use strict';
const $ = id => document.getElementById(id);
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const post = async (url, body) => {
  const r = await fetch(url, { method: 'POST', body: body instanceof Blob ? body : JSON.stringify(body) });
  const d = await r.json(); if (!r.ok) throw Error(d.error || 'Something went wrong.'); return d;
};

// ---- status and memories
let shown = '';
async function refresh() {
  try {
    const s = await (await fetch('/api/status')).json();
    $('state').textContent = !s.ready ? 'Loading the AI model…' : s.waiting ? `Looking at ${s.waiting} moment${s.waiting > 1 ? 's' : ''}…` : 'Ready';
    $('keep').textContent = s.keep_days ? `Camera memories are deleted after ${s.keep_days} days. Imported videos stay until you delete them.` : 'Memories stay until you delete them.';
    const i = s.imports[s.imports.length - 1];
    if (i) $('import').textContent = i.done ? `${i.title}: ready. ${i.moments} moments remembered.` : `${i.title}: ${i.moments} moments remembered so far…`;
    const now = s.memories.map(m => m.id).join();
    if (now !== shown) { shown = now; $('list').replaceChildren(...(s.memories.length ? s.memories.map(card) : [el('p', { textContent: 'Nothing yet. Start the camera or add a video.' })])); }
  } catch { $('state').textContent = 'The app has stopped. Start it again with ./run.sh'; }
}
const card = m => el('figure', {}, el('img', { src: m.picture, loading: 'lazy', alt: m.summary }),
  el('figcaption', {}, el('b', { textContent: `${m.when}, ${m.camera}` }), m.summary),
  el('button', { textContent: 'Delete', onclick: async () => { await post('/api/delete', { id: m.id }); refresh(); } }));
setInterval(refresh, 2000); refresh();
$('wipe').onclick = async e => {            // needs two clicks
  const b = e.target;
  if (!b.classList.toggle('live')) { await post('/api/delete', { all: true }); b.textContent = 'Delete everything'; $('answer').hidden = true; return refresh(); }
  b.textContent = 'Click again to delete all pictures and videos';
  setTimeout(() => { b.classList.remove('live'); b.textContent = 'Delete everything'; }, 5000);
};

// ---- asking and answering
function show(a) {
  $('answer').hidden = false; $('heard').textContent = a.question ? `“${a.question}”` : ''; $('said').textContent = a.answer;
  const m = a.memory, p = $('proof'); p.replaceChildren(); p.className = m && m.closeup ? '' : 'one';
  if (m) {
    if (m.video) { const v = el('video', { src: m.video, controls: true, muted: true }); v.onloadedmetadata = () => { v.currentTime = Math.max(0, m.at - 1); v.play().catch(() => {}); }; p.append(v); }
    else p.append(el('img', { src: m.picture, alt: m.summary }));
    if (m.closeup) p.append(el('img', { src: m.closeup, alt: 'Close-up' }));
    p.append(el('p', { textContent: `${m.when}, ${m.camera}` }));
  }
  say(a.answer);
}
let talking = false;
function say(text) {
  if (!$('speak').checked || !window.speechSynthesis) return;
  const u = new SpeechSynthesisUtterance(text), lang = /[\u0900-\u097F]/.test(text) ? 'hi' : 'en';
  const local = speechSynthesis.getVoices().filter(v => v.localService && v.lang.startsWith(lang));   // voices on this computer only
  if (!local.length) return;
  u.voice = local.find(v => v.default) || local.find(v => /Samantha|Rishi|Lekha/.test(v.name)) || local[0]; u.lang = u.voice.lang;
  u.onstart = () => { talking = true; }; u.onend = u.onerror = () => { setTimeout(() => { talking = false; }, 400); };
  speechSynthesis.cancel(); speechSynthesis.speak(u);
}
const wait = () => { $('answer').hidden = false; $('heard').textContent = ''; $('said').textContent = 'Looking…'; $('proof').replaceChildren(); };
const fail = e => { $('answer').hidden = false; $('said').textContent = e.message; };
$('ask').onsubmit = async e => { e.preventDefault(); const q = $('q').value.trim(); if (!q) return; wait(); try { show(await post('/api/ask', { question: q })); } catch (x) { fail(x); } };

// ---- microphone: sound goes only to this computer and is not saved
let mic = null, take = null;
async function openMic() {
  if (mic) return mic;
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  const ctx = new AudioContext(), src = ctx.createMediaStreamSource(stream), node = ctx.createScriptProcessor(4096, 1, 1);
  mic = { ctx, stream, on: null }; node.onaudioprocess = e => mic && mic.on && mic.on(new Float32Array(e.inputBuffer.getChannelData(0)));
  src.connect(node); node.connect(ctx.destination); await ctx.resume(); return mic;
}
function closeMic() { if (mic && !$('hands').checked && !take) { mic.stream.getTracks().forEach(t => t.stop()); mic.ctx.close(); mic = null; } }
async function wav(chunks, rate) {
  const all = new Float32Array(chunks.reduce((n, c) => n + c.length, 0)); let o = 0; for (const c of chunks) { all.set(c, o); o += c.length; }
  const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(all.length / rate * 16000)), 16000), b = off.createBuffer(1, all.length, rate);
  b.copyToChannel(all, 0); const s = off.createBufferSource(); s.buffer = b; s.connect(off.destination); s.start();
  const pcm = (await off.startRendering()).getChannelData(0), v = new DataView(new ArrayBuffer(44 + pcm.length * 2));
  const str = (p, t) => [...t].forEach((c, i) => v.setUint8(p + i, c.charCodeAt(0)));
  str(0, 'RIFF'); v.setUint32(4, 36 + pcm.length * 2, true); str(8, 'WAVEfmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, 'data'); v.setUint32(40, pcm.length * 2, true);
  pcm.forEach((x, i) => v.setInt16(44 + i * 2, Math.max(-1, Math.min(1, x)) * 32767, true));
  return new Blob([v]);
}
const micFail = () => fail(Error('Chrome needs permission to use the microphone.'));
async function talkStart() {
  if (take) return; take = []; $('talk').classList.add('live'); $('talk').textContent = 'Listening… let go to ask'; speechSynthesis.cancel();
  try { const m = await openMic(); if (take) m.on = c => take && take.push(c); } catch { take = null; talkLook(); micFail(); }
}
const talkLook = () => { $('talk').classList.remove('live'); $('talk').textContent = 'Hold to talk'; };
async function talkEnd() {
  if (!take) return; const chunks = take; take = null; talkLook(); if (!mic) return;
  const rate = mic.ctx.sampleRate; $('hands').checked ? handsFree() : closeMic();
  if (!chunks.length) return; wait(); try { show(await post('/api/voice', await wav(chunks, rate))); } catch (x) { fail(x); }
}
$('talk').onpointerdown = e => { $('talk').setPointerCapture(e.pointerId); talkStart(); }; $('talk').onpointerup = $('talk').onpointercancel = talkEnd;
$('talk').onkeydown = e => { if (e.key === ' ' && !e.repeat) { e.preventDefault(); talkStart(); } }; $('talk').onkeyup = e => { if (e.key === ' ') talkEnd(); };

function handsFree() {          // cut speech out of the sound, then ask the local model whether it began with "hey"
  let clip = [], quiet = 0, loud = 0, sending = false;
  mic.on = async c => {
    if (talking || sending || take) { clip = []; loud = quiet = 0; return; }
    const rms = Math.sqrt(c.reduce((s, x) => s + x * x, 0) / c.length), sec = c.length / mic.ctx.sampleRate;
    clip.push(c); rms > 0.012 ? (loud += sec, quiet = 0) : quiet += sec;
    if (!loud) { clip = clip.slice(-4); return; }
    if (quiet < 0.9 && clip.length * sec < 12) return;
    const send = clip, long = loud; clip = []; loud = quiet = 0; if (long < 0.5) return;
    sending = true;
    try { const a = await post('/api/voice?wake=1', await wav(send, mic.ctx.sampleRate)); if (!a.ignored) show(a); } catch (x) { fail(x); }
    sending = false;
  };
}
$('hands').onchange = async e => { if (!e.target.checked) { if (mic) mic.on = null; return closeMic(); } try { await openMic(); handsFree(); } catch { e.target.checked = false; micFail(); } };

// ---- camera: one picture a second goes to this computer
let cam = null, timer = 0;
async function startCam(id) {
  stopCam(); cam = await navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720, ...(id ? { deviceId: { exact: id } } : {}) } });
  const v = $('cam'), c = el('canvas'); v.srcObject = cam; await v.play(); v.hidden = false;
  const track = cam.getVideoTracks()[0], list = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput');
  $('which').replaceChildren(...list.map(d => el('option', { value: d.deviceId, textContent: d.label, selected: d.label === track.label }))); $('which').hidden = list.length < 2;
  let busy = false;
  timer = setInterval(() => { if (busy) return; busy = true; c.width = v.videoWidth; c.height = v.videoHeight; c.getContext('2d').drawImage(v, 0, 0);
    c.toBlob(async b => { try { await fetch('/api/frame?camera=' + encodeURIComponent(track.label || 'Camera'), { method: 'POST', body: b }); } catch {} busy = false; }, 'image/jpeg', 0.9); }, 1000);
  $('start').textContent = 'Stop camera'; $('start').classList.add('live'); $('camnote').textContent = 'The camera is on. Pictures stay on this computer. Keep this tab open.';
}
function stopCam() { clearInterval(timer); if (cam) cam.getTracks().forEach(t => t.stop()); cam = null; $('cam').hidden = true; $('start').textContent = 'Start camera'; $('start').classList.remove('live'); $('camnote').textContent = 'The camera is off. Nothing is being recorded.'; }
const camFail = () => { stopCam(); $('camnote').textContent = 'Chrome needs permission to use the camera.'; };
$('start').onclick = () => cam ? stopCam() : startCam().catch(camFail); $('which').onchange = e => startCam(e.target.value).catch(camFail);

// ---- recorded videos
$('file').onchange = async e => {
  const f = e.target.files[0]; if (!f) return; $('import').textContent = `Copying ${f.name}…`;
  try { await post(`/api/video?name=${encodeURIComponent(f.name)}&taken=${f.lastModified}`, f); refresh(); } catch (x) { $('import').textContent = x.message; }
  e.target.value = '';
};
