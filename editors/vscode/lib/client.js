'use strict';
// A small client for a running `apex serve`. No VS Code imports, so it can be tested with node:test.

class ApexError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

function friendly(status, body, base) {
  if (status === 0) return `APEX isn't running at ${base}. Start it with \`apex serve\` or the USB launcher.`;
  if (status === 401) return 'APEX asked for its API token. Run "APEX: Set API token".';
  if (status === 403 && /outside the folders you allowed/i.test(body)) {
    return `${body}. On the USB stick, "Let APEX read my files" does the same.`;
  }
  if (status === 429) return 'APEX is busy with other jobs. Try again in a moment.';
  return body || `APEX answered ${status}.`;
}

class ApexClient {
  constructor({ baseUrl = 'http://127.0.0.1:8000', token = '', fetchImpl } = {}) {
    this.base = String(baseUrl).replace(/\/+$/, '');
    this.token = token;
    this.fetch = fetchImpl || globalThis.fetch;
  }

  async request(method, path, body, { timeoutMs = 600000 } = {}) {
    const headers = { Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeoutMs);
    let res;
    try {
      res = await this.fetch(this.base + path, {
        method, headers, signal: ctl.signal,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (e) {
      throw new ApexError(e && e.name === 'AbortError' ? 'APEX took too long to answer.' : friendly(0, '', this.base), 0);
    } finally {
      clearTimeout(timer);
    }
    const text = await res.text();
    let data;
    try { data = text ? JSON.parse(text) : {}; } catch { data = { error: text }; }
    if (!res.ok) {
      const msg = typeof data.error === 'string' ? data.error : (data.detail || text);
      throw new ApexError(friendly(res.status, String(msg || '').slice(0, 500), this.base), res.status);
    }
    return data;
  }

  health() { return this.request('GET', '/api/health', undefined, { timeoutMs: 4000 }); }
  explain(path) { return this.request('POST', '/api/workspace/explain', { path }); }
  review(repo, staged = false) { return this.request('POST', '/api/workspace/review', { repo, staged }); }
  commitMessage(repo) { return this.request('POST', '/api/workspace/commit-message', { repo }); }
  job(instruction, repo) { return this.request('POST', '/api/workspace/job', { instruction, repo }); }
  startRun(task) { return this.request('POST', '/api/runs', { task }); }
  session(id) { return this.request('GET', `/api/sessions/${encodeURIComponent(id)}`); }
  files(id) { return this.request('GET', `/api/sessions/${encodeURIComponent(id)}/files`); }
  file(id, path) {
    return this.request('GET', `/api/sessions/${encodeURIComponent(id)}/file?path=${encodeURIComponent(path)}`);
  }

  async chat(model, messages) {
    const out = await this.request('POST', '/v1/chat/completions', { model, messages, stream: false });
    const choice = out.choices && out.choices[0];
    return { text: (choice && choice.message && choice.message.content) || '', model: out.model || model };
  }
}

module.exports = { ApexClient, ApexError, friendly };
