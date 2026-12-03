// Shared helpers. No credentials are stored here; only a short-lived session token (sessionStorage).
const API = '';
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function getToken() { return sessionStorage.getItem('vg_token'); }
function setSession(token, user) { sessionStorage.setItem('vg_token', token); sessionStorage.setItem('vg_user', JSON.stringify(user)); }
function clearSession() { sessionStorage.removeItem('vg_token'); sessionStorage.removeItem('vg_user'); }
async function api(path, opts = {}) {
  const headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
  const t = getToken();
  if (t) headers.Authorization = 'Bearer ' + t;
  const res = await fetch(API + '/api' + path, { ...opts, headers, body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (res.status === 401 && !path.startsWith('/auth/')) { clearSession(); location.href = 'login.html'; throw new Error('Session expired'); }
  if (res.status === 204) return null;
  let data = null;
  try { data = await res.json(); } catch (_) {}
  if (!res.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map(d => (d.loc || []).slice(-1)[0] + ': ' + d.msg).join('; ');
    throw new Error(msg || ('Request failed (' + res.status + ')'));
  }
  return data;
}
