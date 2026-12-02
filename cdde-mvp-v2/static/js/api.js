/* Typed HTTP/JSON client + JWT token management + non-blocking toasts. */

export const authStore = {
  token: null,
  role: 'plant_supervisor',
  user: null,
};

export function showToast(message, tone = 'info', durationMs = 3800) {
  const stack = document.getElementById('toastStack');
  if (!stack) return;
  const el = document.createElement('div');
  el.className = `toast ${tone}`;
  el.innerHTML = `<span>${escapeHtml(message)}</span>`;
  stack.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transition = 'opacity 0.2s ease';
    setTimeout(() => el.remove(), 220);
  }, durationMs);
}

export function escapeHtml(v) {
  return String(v ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[ch]));
}

export function fmtRM(n) {
  return 'RM ' + Number(n || 0).toLocaleString('en-MY', { maximumFractionDigits: 0 });
}

export function fmtSignedRM(n) {
  const val = Number(n || 0);
  return (val >= 0 ? '+' : '−') + 'RM ' + Math.abs(val).toLocaleString('en-MY', { maximumFractionDigits: 0 });
}

export function fmtNum(n, digits = 0) {
  return Number(n || 0).toLocaleString('en-MY', { maximumFractionDigits: digits });
}

export function fmtMetricValue(value, unit) {
  if (unit === 'RM') return fmtRM(value);
  if (unit === 'm3') return `${fmtNum(value)} m³`;
  if (unit === '%') return `${fmtNum(value, 1)}%`;
  return unit ? `${fmtNum(value)} ${unit}` : fmtNum(value);
}

export async function api(url, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (!(options.body instanceof FormData) && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  if (authStore.token) {
    headers['Authorization'] = `Bearer ${authStore.token}`;
  }
  const resp = await fetch(url, { ...options, headers });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      msg = Array.isArray(data.detail)
        ? data.detail.map((d) => `${d.loc?.slice(-1)?.[0] || ''}: ${d.msg}`).join('; ')
        : (data.detail || msg);
    } catch {
      msg = await resp.text() || msg;
    }
    throw new Error(msg);
  }
  const ct = resp.headers.get('content-type') || '';
  if (ct.includes('application/json')) {
    return resp.json();
  }
  return resp.text();
}
