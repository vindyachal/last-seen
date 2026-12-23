'use strict';
const $ = id => document.getElementById(id);
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const icon = name => { const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), u = document.createElementNS('http://www.w3.org/2000/svg', 'use'); u.setAttribute('href', '#i-' + name); s.append(u); return s; };
const label = (id, text) => { $(id).querySelector('span').textContent = text; };
const remote = location.protocol === 'https:';           // on a phone: the app itself runs on the Mac
const AWAY = remote ? 'I can\'t reach your Mac. Check that it\'s awake, on the same Wi-Fi, and that Last Seen is running.' : 'The app has stopped. Start it again with ./run.sh';
const paired = r => { if (remote && r.status === 401) { location.reload(); throw Error('Pair this phone first.'); } return r; };
const post = async (url, body) => {
  let r; try { r = paired(await fetch(url, { method: 'POST', body: body instanceof Blob ? body : JSON.stringify(body) })); } catch { throw Error(AWAY); }
  const d = await r.json(); if (!r.ok) throw Error(d.error || 'Something went wrong.'); return d;
};

// ---- status and memories
let shown = null;
function state(text, kind = '') { $('state').textContent = text; $('state').className = kind; }
async function refresh() {
  let s; try { s = await paired(await fetch('/api/status')).json(); } catch { return state(remote ? 'Can\'t reach your Mac' : 'Stopped. Start again with ./run.sh', 'off'); }
  s.ready ? s.waiting ? state('Looking…', 'busy') : state('Ready') : state('Waking up…', 'busy');
  $('keep').textContent = s.keep_days ? `Camera memories are deleted after ${s.keep_days} days. Videos and photos stay until you delete them.` : 'Memories stay until you delete them.';
  const i = s.imports[s.imports.length - 1];
  if (i) {
    $('job').hidden = false; $('bar').parentElement.hidden = !!(i.done || i.error); $('bar').style.width = (i.done ? 100 : Math.min(96, 100 * i.at / (i.length || 1))) + '%';
    $('import').textContent = i.error ? `${i.title}: stopped. ${i.error}` : i.done ? `${i.title} is ready. ${i.story}` : `Looking at ${i.title}. You can ask when it's finished.`;
    $('open').hidden = !i.done; $('open').onclick = () => openMemory(i.memory, i.story);
  }
  const now = s.memories.map(m => m.id + m.day).join();
  if (now === shown) return; shown = now;
  const days = new Map(); for (const m of s.memories) days.set(m.day, [...(days.get(m.day) || []), m]);
  $('list').replaceChildren(...(days.size ? [...days].flatMap(([d, ms]) => [el('h3', { textContent: d }), el('div', { className: 'grid' }, ...ms.map(memo))]) : [el('p', { id: 'none', textContent: 'Nothing yet. What I see will appear here.' })]));
}
function openMemory(m, text) { show({ question: '', answer: text, memory: m, still: true }, false); setFocus(true); scrollTo({ top: 0, behavior: 'smooth' }); }
function memo(m) {
  const open = el('button', { type: 'button', onclick: () => openMemory(m, m.summary) },
    el('img', { src: m.video || m.kind === 'photo' ? m.picture : m.closeup || m.picture, loading: 'lazy', alt: '' }), el('b', { textContent: m.time }), el('span', { textContent: m.summary }));
  const del = el('button', { type: 'button', className: 'round', ariaLabel: 'Delete this memory', onclick: async () => { await post('/api/delete', { id: m.id }); refresh(); } }, icon('x'));
  return el('div', { className: 'memo' }, open, del);
}
setInterval(refresh, 1500); refresh();
$('wipe').onclick = async e => {            // needs two clicks
  const b = e.target;
  if (!b.classList.toggle('sure')) { await post('/api/delete', { all: true }); b.textContent = 'Delete everything'; $('job').hidden = true; clear(); return refresh(); }
  b.textContent = 'Click again to delete all pictures and videos';
  setTimeout(() => { b.classList.remove('sure'); b.textContent = 'Delete everything'; }, 5000);
};
$('tips').append(...['Where are my keys?', 'Describe the video', 'Where was the photo taken?'].map(t => el('button', { type: 'button', textContent: t, onclick: () => { $('q').value = t; $('ask').requestSubmit(); } })));

// ---- asking and answering
const view = document.body.classList;
let seen = null, focused = false;            // the memory on screen, and whether questions are only about it
function setFocus(on) {
  focused = !!(on && seen); $('focus').setAttribute('aria-pressed', focused);
  $('q').placeholder = !focused ? 'Ask me anything' : seen.video ? 'Ask about this moment' : 'Ask about this picture';
  const v = $('proof').querySelector('video'); if (focused && v) v.pause();
}
function about() {                           // sent with a question: the picture, or the exact second of the video
  if (!focused) return {};
  const v = $('proof').querySelector('video'); return { about: seen.id, ...(v ? { at: +v.currentTime.toFixed(2) } : {}) };
}
function clear() { $('answer').hidden = true; view.remove('answered', 'thinking'); $('proof').replaceChildren(); seen = null; setFocus(false); speechSynthesis.cancel(); }
$('close').onclick = clear;
function show(a, aloud = true) {
  const m = a.memory, p = $('proof'); view.add('answered'); view.remove('thinking');
  $('answer').hidden = false; $('answer').className = m ? '' : 'plain';
  $('heard').textContent = a.question ? `“${a.question}”` : ''; $('said').textContent = a.answer; $('where').textContent = m ? m.when[0].toUpperCase() + m.when.slice(1) : '';
  const same = a.still && m && seen && seen.id === m.id && p.firstChild; seen = m || null; $('more').hidden = !m;
  if (m) { $('focus').textContent = m.video ? 'Ask about this moment' : 'Ask about this picture'; $('tell').textContent = m.video ? 'Describe this moment' : 'Describe it'; $('whole').hidden = !m.video; }
  $('gps').hidden = !(m && m.gps);
  if (m && m.gps) $('gps').replaceChildren(`${m.place} · ${m.gps} `, el('a', { href: `https://maps.apple.com/?ll=${m.lat},${m.lon}&q=${m.lat},${m.lon}`, target: '_blank', rel: 'noreferrer', textContent: 'Open in Apple Maps (online)' }));
  if (!m || !a.still) setFocus(false);
  if (same) { if (aloud) say(a.answer); return; }
  p.replaceChildren();
  if (m && m.video) { const v = el('video', { src: m.video, controls: true, muted: true, playsInline: true, poster: m.picture }); v.onloadedmetadata = () => { v.currentTime = a.still ? m.at : Math.max(0, m.at - 1); if (!a.still) v.play().catch(() => {}); }; v.onseeked = v.ontimeupdate = () => { if (seen === m && focused) $('where').textContent = clock(v.currentTime) + ' into the video'; }; p.append(v); }
  else if (m) { p.append(el('img', { src: m.picture, alt: m.summary })); if (m.closeup) p.append(el('img', { src: m.closeup, alt: 'Close-up', className: 'close' })); }
  if (aloud) say(a.answer);
}
const clock = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
function wait(text) {                        // keeps the picture on screen when the question is about it
  if (!focused) show({ question: '', answer: '' }, false);
  $('heard').textContent = text ? `“${text}”` : ''; $('said').textContent = 'Let me think…'; view.add('thinking');
}
function fail(e) { if (!focused) return show({ question: '', answer: e.message }, false); view.remove('thinking'); $('said').textContent = e.message; }
async function send(q) { const where = about(); wait(q); try { const a = await post('/api/ask', { question: q, ...where }); show(a); if (where.about) setFocus(!!a.memory); } catch (x) { fail(x); } }
$('focus').onclick = () => { setFocus(!focused); if (focused) $('q').focus(); };
$('tell').onclick = () => { setFocus(true); send('Describe what is happening here.'); };
$('whole').onclick = () => { setFocus(true); send('Describe the whole video.'); };
$('ask').onsubmit = async e => { e.preventDefault(); const q = $('q').value.trim(); if (!q) return $('q').focus(); $('q').value = ''; send(q); };

let talking = false;
function say(text) {
  if (!$('speak').checked || !window.speechSynthesis) return;
  const local = speechSynthesis.getVoices().filter(v => v.localService && v.lang.startsWith('en'));   // voices on this computer only
  if (!local.length) return;
  const u = new SpeechSynthesisUtterance(text); u.voice = local.find(v => v.default) || local.find(v => /Samantha/.test(v.name)) || local[0]; u.lang = u.voice.lang;
  u.onstart = () => { talking = true; }; u.onend = u.onerror = () => { setTimeout(() => { talking = false; }, 400); };
  speechSynthesis.cancel(); speechSynthesis.speak(u);
}

// ---- microphone: sound goes only to this computer and is not saved
const HINT = 'Tap the microphone and speak, or hold it down.';
const loudness = c => Math.sqrt(c.reduce((s, x) => s + x * x, 0) / c.length);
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
const micFail = () => fail(Error('I need the microphone. Allow it in your browser, then try again.'));
function talkLook(on) { $('talk').classList.toggle('on', on); $('talk').style.setProperty('--loud', 0); $('hint').textContent = on ? 'Listening… I stop when you stop speaking.' : $('hands').checked ? 'Say “Hey, where are my keys?”' : HINT; }
async function talkStart() {
  const t = take = { chunks: [], held: true, spoke: 0, quiet: 0, since: Date.now() }; talkLook(true); speechSynthesis.cancel(); talking = false;
  try {
    const m = await openMic(); if (take !== t) return closeMic();
    m.on = c => {
      if (take !== t) return;
      const loud = loudness(c), sec = c.length / m.ctx.sampleRate; t.chunks.push(c); $('talk').style.setProperty('--loud', Math.min(1, loud * 8).toFixed(2));
      if (loud > 0.012) { t.spoke += sec; t.quiet = 0; } else t.quiet += sec;
      if (!t.held && ((t.spoke > 0.3 && t.quiet > 1.2) || t.quiet > 6 || t.chunks.length * sec > 20)) talkEnd();      // tapped: stop by itself
    };
  } catch { take = null; talkLook(false); micFail(); }
}
async function talkEnd() {
  if (!take) return; const { chunks } = take; take = null; talkLook(false); if (!mic) return;
  const rate = mic.ctx.sampleRate; $('hands').checked ? handsFree() : closeMic();
  if (!chunks.length) return; const where = about(); wait(); try { const a = await post('/api/voice?' + new URLSearchParams(where), await wav(chunks, rate)); show(a); if (where.about) setFocus(!!a.memory); } catch (x) { fail(x); }
}
$('talk').onpointerdown = e => { $('talk').setPointerCapture(e.pointerId); if (take) talkEnd(); else talkStart(); };
$('talk').onpointerup = $('talk').onpointercancel = () => { if (!take) return; if (Date.now() - take.since > 500) talkEnd(); else take.held = false; };
$('talk').onkeydown = e => { if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) { e.preventDefault(); if (take) talkEnd(); else { talkStart(); take.held = false; } } };

function handsFree() {          // cut speech out of the sound, then ask the local model whether it began with "hey"
  let clip = [], quiet = 0, loud = 0, sending = false;
  mic.on = async c => {
    if (talking || sending || take) { clip = []; loud = quiet = 0; return; }
    const sec = c.length / mic.ctx.sampleRate;
    clip.push(c); loudness(c) > 0.012 ? (loud += sec, quiet = 0) : quiet += sec;
    if (!loud) { clip = clip.slice(-4); return; }
    if (quiet < 0.9 && clip.length * sec < 12) return;
    const send = clip, long = loud; clip = []; loud = quiet = 0; if (long < 0.5) return;
    sending = true;
    try { const a = await post('/api/voice?' + new URLSearchParams({ wake: 1, ...about() }), await wav(send, mic.ctx.sampleRate)); if (!a.ignored) show(a); } catch (x) { fail(x); }
    sending = false;
  };
}
$('hands').onchange = async e => { if (!e.target.checked) { if (mic) mic.on = null; talkLook(false); return closeMic(); } try { await openMic(); handsFree(); talkLook(false); } catch { e.target.checked = false; micFail(); } };

// ---- camera
let cam = null, timer = 0, rec = null, awake = null;
async function stayAwake() { try { awake = await navigator.wakeLock.request('screen'); } catch {} }     // a phone stops filming when its screen goes off
document.addEventListener('visibilitychange', () => { if (!document.hidden && cam) stayAwake(); });
const live = text => { $('live').hidden = !text; $('live').textContent = text || ''; };
async function openCam(id) {
  stopCam(); cam = await navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720, ...(id ? { deviceId: { exact: id } } : { facingMode: 'environment' }) } });
  const v = $('cam'); v.srcObject = cam; await v.play(); v.hidden = false; clear(); view.add('watching'); stayAwake(); scrollTo({ top: 0, behavior: 'smooth' });
  const track = cam.getVideoTracks()[0], list = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput');
  $('which').replaceChildren(...list.map(d => el('option', { value: d.deviceId, textContent: d.label, selected: d.label === track.label }))); $('which').hidden = list.length < 2;
  return track;
}
function stopCam() {
  clearInterval(timer); if (awake) awake.release().catch(() => {}); awake = null; if (cam) cam.getTracks().forEach(t => t.stop()); cam = null; $('cam').hidden = true; view.remove('watching'); live('');
  $('start').disabled = $('rec').disabled = false; $('start').classList.remove('on'); $('rec').classList.remove('on'); label('start', 'Watch with camera'); label('rec', 'Record a video');
}
const camFail = () => { stopCam(); fail(Error('I need the camera. Allow it in your browser, then try again.')); };
async function startCam(id) {               // keeps watching: one picture a second goes to this computer
  const track = await openCam(id), v = $('cam'), c = el('canvas'); let busy = false;
  timer = setInterval(() => { if (busy) return; busy = true; c.width = v.videoWidth; c.height = v.videoHeight; c.getContext('2d').drawImage(v, 0, 0);
    c.toBlob(async b => { try { await fetch('/api/frame?camera=' + encodeURIComponent(track.label || 'Camera'), { method: 'POST', body: b }); } catch {} busy = false; }, 'image/jpeg', 0.9); }, 1000);
  label('start', 'Stop watching'); $('start').classList.add('on'); $('rec').disabled = true; live(remote ? 'Watching. Keep this page open.' : 'Watching. Keep this tab open.');
}
async function record() {                   // a whole video, handed over when you press stop
  if (rec) return rec.stop();
  const track = await openCam($('which').value), type = ['video/mp4', 'video/webm'].find(t => MediaRecorder.isTypeSupported(t)), parts = [], began = Date.now();
  rec = new MediaRecorder(cam, { mimeType: type, videoBitsPerSecond: 4e6 });
  rec.ondataavailable = e => e.data.size && parts.push(e.data);
  const tick = setInterval(() => { const s = Math.round((Date.now() - began) / 1000); live(`${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}  Show each thing for 3 seconds or more.`); }, 500);
  rec.onstop = async () => { clearInterval(tick); rec = null; stopCam(); await sendVideo(new Blob(parts), `Recording ${new Date(began).toTimeString().slice(0, 5).replace(':', '.')}.${type.slice(6)}`, began); };
  track.onended = () => rec && rec.stop(); rec.start(1000);
  $('which').hidden = true; $('start').disabled = true; label('rec', 'Stop and save'); $('rec').classList.add('on');
}
$('start').onclick = () => cam ? stopCam() : startCam().catch(camFail);
$('rec').onclick = () => record().catch(() => { rec = null; camFail(); });
$('which').onchange = e => startCam(e.target.value).catch(camFail);

// ---- videos
async function sendVideo(blob, name, taken, photo) {
  $('open').hidden = true;
  $('job').hidden = false; $('bar').parentElement.hidden = false; $('bar').style.width = '2%'; $('import').textContent = `Saving ${name}…`;
  try { await post(`/api/${photo ? 'photo' : 'video'}?name=${encodeURIComponent(name)}&taken=${taken}`, blob); refresh(); } catch (x) { $('import').textContent = x.message; }
}
$('file').onchange = async e => { const f = e.target.files[0]; if (f) await sendVideo(f, f.name, f.lastModified, f.type.startsWith('image/') || /\.(heic|heif)$/i.test(f.name)); e.target.value = ''; };

// ---- on a phone, and connecting one
if (remote) {
  $('private').textContent = 'Everything stays on your phone and your Mac.';
  const ios = /iPhone|iPad|Macintosh/.test(navigator.userAgent); $('home').hidden = matchMedia('(display-mode: standalone)').matches;
  $('home').querySelector(ios ? '.android' : '.ios').remove();
  addEventListener('pointerup', () => { if (window.speechSynthesis) speechSynthesis.speak(new SpeechSynthesisUtterance('')); }, { once: true });   // iPhones only speak after a first touch
} else $('usephone').hidden = false;
let phoneTimer = 0;
function phoneShow(p) {
  $('pairing').hidden = !p.code; if (p.code && $('qr').src !== p.qr) $('qr').src = p.qr;
  $('bycode').replaceChildren(...(p.code ? ['Or open ', el('b', { textContent: p.url }), ' and type ', el('b', { textContent: p.code.slice(0, 3) + ' ' + p.code.slice(3) }), ...(p.other ? [`. If that address doesn't open, use ${p.other}`] : []), '.'] : []));
  $('knock').className = p.knock ? 'yes' : ''; $('knock').hidden = !p.code;
  $('knock').textContent = p.wifi === false ? 'This Mac isn\'t on a Wi-Fi network. Connect it first.' : p.knock ? `A phone reached this Mac (${p.knock}). Accept the warning on the phone to go on.` : 'Waiting for your phone. If its page doesn\'t load, check that it is on this Mac\'s Wi-Fi, not mobile data or a guest network, and that any VPN is off.';
  $('newcode').hidden = !!p.code; $('newcode').textContent = p.devices.length ? 'Connect another phone' : 'Show a new code';
  $('devices').replaceChildren(...p.devices.map(d => el('p', {}, el('span', { textContent: `✓ ${d.name}, connected ${d.added}` }), el('button', { type: 'button', textContent: 'Remove', onclick: () => phoneDo('forget', d.id) }))));
}
async function phoneDo(what, id) { try { phoneShow(await post('/api/phone', { do: what, id })); } catch (x) { $('pairing').hidden = true; $('bycode').textContent = x.message; } }
$('usephone').onclick = async () => { $('phone').showModal(); await phoneDo('on'); phoneTimer = setInterval(async () => { try { phoneShow(await (await fetch('/api/phone')).json()); } catch {} }, 1500); };
$('phone').onclose = () => clearInterval(phoneTimer);
$('phoneclose').onclick = () => $('phone').close();
$('newcode').onclick = () => phoneDo('on');
$('phoneoff').onclick = async () => { await phoneDo('off'); $('phone').close(); };
