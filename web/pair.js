'use strict';
const code = document.getElementById('code'), msg = document.getElementById('msg');
async function pair(c) {
  msg.textContent = 'Connecting…';
  try {
    const r = await fetch('/api/pair', { method: 'POST', body: JSON.stringify({ code: c }) });
    if (r.ok) return location.replace('/');
    msg.textContent = (await r.json()).error;
  } catch { msg.textContent = 'I can\'t reach your Mac. Check that it\'s awake and on the same Wi-Fi.'; }
}
document.getElementById('f').onsubmit = e => { e.preventDefault(); if (code.value.trim()) pair(code.value); };
const scanned = location.hash.slice(1);          // the QR code carries the numbers
if (/^\d{6}$/.test(scanned)) { history.replaceState(null, '', '/'); pair(scanned); }
