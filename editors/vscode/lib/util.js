'use strict';
// Pure helpers for the extension (tested with node:test).

const MAX_CONTEXT = 24000;

/** A path from the server that is safe to write under a folder the user picked. */
function safeRelative(p) {
  if (typeof p !== 'string' || !p || p.length > 400 || p.includes('\0')) return null;
  const norm = p.replace(/\\/g, '/');
  if (norm.startsWith('/') || /^[a-zA-Z]:/.test(norm)) return null;
  const parts = norm.split('/').filter((x) => x && x !== '.');
  if (!parts.length || parts.some((x) => x === '..' || x === '.git')) return null;
  return parts.join('/');
}

/** One line for the progress notification from a pipeline event. */
function eventLine(ev) {
  if (!ev || typeof ev !== 'object' || ev.status === 'dialogue') return '';
  const who = ev.agent || 'APEX';
  const model = ev.model ? ` (${String(ev.model).replace(/^[^/]+\//, '')})` : '';
  const msg = String(ev.msg || '').replace(/\s+/g, ' ').trim().slice(0, 120);
  return msg ? `${who}${model}: ${msg}` : '';
}

/** The question plus the code it's about, cut to fit a small local model. */
function askMessages(question, { code = '', fileName = '', language = '' } = {}) {
  let body = question.trim();
  if (code.trim()) {
    const cut = code.length > MAX_CONTEXT ? code.slice(0, MAX_CONTEXT) + '\n# … (cut)' : code;
    body += `\n\n${fileName ? `From ${fileName}:` : 'Code:'}\n\`\`\`${language}\n${cut}\n\`\`\``;
  }
  return [{ role: 'user', content: body }];
}

/** A short Markdown report of a proposed repo change. */
function jobReport(r) {
  const lines = [`# APEX: ${r.instruction || 'proposed change'}`, ''];
  if (r.summary) lines.push(r.summary, '');
  if (r.steps && r.steps.length) lines.push('## Plan', ...r.steps.map((s) => `- ${s}`), '');
  if (r.files && r.files.length) {
    lines.push('## Files', ...r.files.map((f) => `- \`${f}\`${(r.created || []).includes(f) ? ' (new)' : ''}`), '');
  }
  if (r.review && r.review.length) lines.push('## Reviewer', ...r.review.map((n) => `- ${n}`), '');
  if (r.held && r.held.length) lines.push(`Left out because they hold a secret: ${r.held.join(', ')}`, '');
  if (r.models && Object.keys(r.models).length) {
    lines.push('## Models', ...Object.entries(r.models).map(([k, v]) => `- ${k}: ${v}`), '');
  }
  return lines.join('\n');
}

function isFinished(status) {
  return ['done', 'error', 'rejected', 'cancelled'].includes(status);
}

module.exports = { safeRelative, eventLine, askMessages, jobReport, isFinished, MAX_CONTEXT };
