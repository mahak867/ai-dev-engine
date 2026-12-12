'use strict';
// APEX for VS Code: the nine-agent pipeline and your-code tools from a running `apex serve`
// (online with a key, or offline from the USB stick). APEX proposes; you apply.
const vscode = require('vscode');
const { ApexClient } = require('./lib/client');
const { safeRelative, eventLine, askMessages, jobReport, isFinished } = require('./lib/util');

const SCHEME = 'apex-proposed';
const TOKEN_KEY = 'apex.apiToken';
let out;
let status;
const proposed = new Map(); // `${jobId}/${path}` -> text, read by the diff view

function cfg() { return vscode.workspace.getConfiguration('apex'); }

async function client(ctx) {
  return new ApexClient({ baseUrl: cfg().get('serverUrl'), token: (await ctx.secrets.get(TOKEN_KEY)) || '' });
}

function repoFolder() {
  const ed = vscode.window.activeTextEditor;
  const ws = (ed && vscode.workspace.getWorkspaceFolder(ed.document.uri)) || (vscode.workspace.workspaceFolders || [])[0];
  return ws ? ws.uri : undefined;
}

async function showMarkdown(text) {
  const doc = await vscode.workspace.openTextDocument({ language: 'markdown', content: text });
  await vscode.window.showTextDocument(doc, { viewColumn: vscode.ViewColumn.Beside, preview: true });
}

function fail(e) {
  vscode.window.showErrorMessage(e && e.message ? e.message : String(e));
}

function busy(title, fn) {
  return vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title, cancellable: false }, fn);
}

// ── ask / explain / review / commit message ─────────────────────────────────
async function ask(ctx) {
  const ed = vscode.window.activeTextEditor;
  const sel = ed && !ed.selection.isEmpty ? ed.document.getText(ed.selection) : '';
  const question = await vscode.window.showInputBox({
    prompt: sel ? 'Ask APEX about the selected code' : 'Ask APEX about this file or your project',
    placeHolder: 'What does this do? Why could it fail?',
  });
  if (!question) return;
  const code = sel || (ed ? ed.document.getText() : '');
  const messages = askMessages(question, {
    code, fileName: ed ? vscode.workspace.asRelativePath(ed.document.uri) : '', language: ed ? ed.document.languageId : '',
  });
  try {
    const c = await client(ctx);
    const r = await busy('APEX is thinking…', () => c.chat(cfg().get('askModel'), messages));
    await showMarkdown(`# ${question}\n\n${r.text}\n\n_Answered by ${r.model}_\n`);
  } catch (e) { fail(e); }
}

async function explainFile(ctx, uri) {
  const target = uri || (vscode.window.activeTextEditor && vscode.window.activeTextEditor.document.uri);
  if (!target || target.scheme !== 'file') return vscode.window.showWarningMessage('Open a saved file first.');
  try {
    const c = await client(ctx);
    const r = await busy(`APEX is reading ${vscode.workspace.asRelativePath(target)}…`, () => c.explain(target.fsPath));
    await showMarkdown(`# ${vscode.workspace.asRelativePath(target)}\n\n${r.explanation || ''}\n\n_${r.model || ''}_\n`);
  } catch (e) { fail(e); }
}

async function reviewChanges(ctx) {
  const repo = repoFolder();
  if (!repo) return vscode.window.showWarningMessage('Open a folder first.');
  try {
    const c = await client(ctx);
    const r = await busy('APEX is reviewing your uncommitted changes…', () => c.review(repo.fsPath));
    const warn = (r.secrets || []).map((x) => `- \`${x.file}\` line ${x.line} adds what looks like a secret`).join('\n');
    await showMarkdown(`# Review of your changes\n\n${warn ? `**Before you commit:**\n${warn}\n\n` : ''}${r.review || ''}\n`);
  } catch (e) { fail(e); }
}

async function commitMessage(ctx) {
  const repo = repoFolder();
  if (!repo) return vscode.window.showWarningMessage('Open a folder first.');
  try {
    const c = await client(ctx);
    const r = await busy('APEX is writing a commit message…', () => c.commitMessage(repo.fsPath));
    const msg = r.message || '';
    if (!msg) return vscode.window.showInformationMessage(r.note || 'APEX had nothing to write.');
    const git = vscode.extensions.getExtension('vscode.git');
    const api = git && (git.isActive ? git.exports : await git.activate()).getAPI(1);
    const target = api && api.repositories.find((x) => repo.fsPath.startsWith(x.rootUri.fsPath));
    if (target) {
      target.inputBox.value = msg;
      vscode.commands.executeCommand('workbench.view.scm');
    } else {
      await showMarkdown(msg);
    }
  } catch (e) { fail(e); }
}

// ── one instruction across the repo: Planner → Coder → Reviewer, then you apply ──
async function proposeChange(ctx) {
  const repo = repoFolder();
  if (!repo) return vscode.window.showWarningMessage('Open a folder first.');
  const instruction = await vscode.window.showInputBox({
    prompt: 'What should APEX change in this project?',
    placeHolder: 'Add input validation to every API route and tests for it',
  });
  if (!instruction) return;
  let r;
  try {
    const c = await client(ctx);
    r = await busy('APEX: Planner → Coder → Reviewer across your project…', () => c.job(instruction, repo.fsPath));
  } catch (e) { return fail(e); }
  if (!r.contents || !Object.keys(r.contents).length) {
    return vscode.window.showInformationMessage(r.note || 'APEX found nothing to change.');
  }
  const id = Date.now().toString(36);
  for (const [p, text] of Object.entries(r.contents)) proposed.set(`${id}/${p}`, text);
  await showMarkdown(jobReport(r));
  const first = Object.keys(r.contents)[0];
  await openDiff(repo, id, first, (r.created || []).includes(first));
  await reviewLoop(repo, id, r);
}

async function openDiff(repo, id, rel, isNew) {
  const left = isNew ? vscode.Uri.parse(`${SCHEME}:/empty/${rel}`) : vscode.Uri.joinPath(repo, rel);
  const right = vscode.Uri.parse(`${SCHEME}:/${id}/${rel}`);
  await vscode.commands.executeCommand('vscode.diff', left, right, `${rel} ↔ APEX${isNew ? ' (new file)' : ''}`);
}

async function reviewLoop(repo, id, r) {
  const files = Object.keys(r.contents);
  for (;;) {
    const pick = await vscode.window.showQuickPick(
      [{ label: '$(check) Apply all', action: 'apply' }, { label: '$(close) Discard', action: 'discard' },
        ...files.map((f) => ({ label: `$(diff) ${f}`, description: (r.created || []).includes(f) ? 'new' : '', file: f }))],
      { placeHolder: `APEX proposes changes to ${files.length} file(s). Look at each, then apply or discard.`, ignoreFocusOut: true });
    if (!pick || pick.action === 'discard') break;
    if (pick.file) { await openDiff(repo, id, pick.file, (r.created || []).includes(pick.file)); continue; }
    const edit = new vscode.WorkspaceEdit();
    for (const f of files) {
      const rel = safeRelative(f);
      if (!rel) continue;
      const uri = vscode.Uri.joinPath(repo, rel);
      if ((r.created || []).includes(f)) {
        edit.createFile(uri, { ignoreIfExists: true });
        edit.insert(uri, new vscode.Position(0, 0), r.contents[f]);
      } else {
        const doc = await vscode.workspace.openTextDocument(uri);
        edit.replace(uri, new vscode.Range(0, 0, doc.lineCount, 0), r.contents[f]);
      }
    }
    const ok = await vscode.workspace.applyEdit(edit);
    vscode.window.showInformationMessage(ok
      ? `Applied to ${files.length} file(s), not saved yet. Undo or close without saving to drop it.`
      : 'VS Code could not apply the change.');
    break;
  }
  for (const k of [...proposed.keys()]) if (k.startsWith(`${id}/`)) proposed.delete(k);
}

// ── the full nine-agent pipeline ─────────────────────────────────────────────
async function buildProject(ctx) {
  const task = await vscode.window.showInputBox({
    prompt: 'Describe the project. All nine APEX agents will plan, write, review, run and document it.',
    placeHolder: 'A FastAPI todo service with JWT login, SQLite and tests',
  });
  if (!task) return;
  let c; let sid;
  try {
    c = await client(ctx);
    sid = (await c.startRun(task)).session_id;
  } catch (e) { return fail(e); }
  out.show(true);
  out.appendLine(`\n▶ ${task}`);
  const done = await vscode.window.withProgress(
    { location: vscode.ProgressLocation.Notification, title: 'APEX', cancellable: true },
    async (progress, cancel) => {
      let seen = 0;
      while (!cancel.isCancellationRequested) {
        let s;
        try { s = await c.session(sid); } catch (e) { fail(e); return null; }
        const events = s.events || [];
        for (const ev of events.slice(seen)) {
          const line = eventLine(ev);
          if (line) { out.appendLine(line); progress.report({ message: line }); }
        }
        seen = events.length;
        if (isFinished(s.status)) return s;
        await new Promise((res) => setTimeout(res, 1200));
      }
      out.appendLine('Stopped watching. The run carries on in the APEX dashboard.');
      return null;
    });
  if (!done) return;
  if (done.status !== 'done') return vscode.window.showErrorMessage(`APEX run ended: ${done.status}. See the APEX output.`);
  const choice = await vscode.window.showInformationMessage(
    `APEX finished: ${done.files || 0} file(s). Where should it save the project?`, 'Choose folder', 'Open dashboard');
  if (choice === 'Open dashboard') return openDashboard();
  if (choice !== 'Choose folder') return;
  const dest = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false, openLabel: 'Save here' });
  if (!dest || !dest[0]) return;
  try {
    const list = (await c.files(sid)).files || [];
    let written = 0;
    for (const f of list) {
      const rel = safeRelative(f.path);
      if (!rel) continue;
      const target = vscode.Uri.joinPath(dest[0], rel);
      try { await vscode.workspace.fs.stat(target); out.appendLine(`kept your existing ${rel}`); continue; } catch { /* new */ }
      const { content } = await c.file(sid, f.path);
      await vscode.workspace.fs.writeFile(target, Buffer.from(content, 'utf8'));
      written += 1;
    }
    const open = await vscode.window.showInformationMessage(`Saved ${written} file(s).`, 'Open folder');
    if (open) vscode.commands.executeCommand('vscode.openFolder', dest[0], { forceNewWindow: true });
  } catch (e) { fail(e); }
}

// ── dashboard, token, status bar ────────────────────────────────────────────
function openDashboard() {
  vscode.env.openExternal(vscode.Uri.parse(cfg().get('serverUrl')));
}

async function setToken(ctx) {
  const v = await vscode.window.showInputBox({ prompt: 'APEX_API_TOKEN (leave empty to remove)', password: true });
  if (v === undefined) return;
  if (v) await ctx.secrets.store(TOKEN_KEY, v); else await ctx.secrets.delete(TOKEN_KEY);
  refreshStatus(ctx);
}

async function refreshStatus(ctx) {
  try {
    const h = await (await client(ctx)).health();
    const rt = h.runtime || {};
    const label = { online: 'online', offline: 'offline', local: 'local' }[rt.mode] || 'no model';
    status.text = `$(hubot) APEX ${label}`;
    status.tooltip = rt.local_model ? `Local model: ${rt.local_model}` : (rt.cloud || []).join(', ') || 'APEX';
  } catch {
    status.text = '$(debug-disconnect) APEX';
    status.tooltip = 'APEX is not running. Click to open the dashboard address.';
  }
  status.show();
}

function activate(ctx) {
  out = vscode.window.createOutputChannel('APEX');
  status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  status.command = 'apex.openDashboard';
  ctx.subscriptions.push(out, status, vscode.workspace.registerTextDocumentContentProvider(SCHEME, {
    provideTextDocumentContent(uri) {
      const key = uri.path.replace(/^\//, '');
      return key.startsWith('empty/') ? '' : (proposed.get(key) || '');
    },
  }));
  const reg = (id, fn) => ctx.subscriptions.push(vscode.commands.registerCommand(id, (...a) => fn(ctx, ...a)));
  reg('apex.ask', ask);
  reg('apex.explainFile', explainFile);
  reg('apex.reviewChanges', reviewChanges);
  reg('apex.commitMessage', commitMessage);
  reg('apex.proposeChange', proposeChange);
  reg('apex.buildProject', buildProject);
  reg('apex.openDashboard', openDashboard);
  reg('apex.setToken', setToken);
  refreshStatus(ctx);
  const timer = setInterval(() => refreshStatus(ctx), 30000);
  ctx.subscriptions.push({ dispose: () => clearInterval(timer) });
}

function deactivate() {}

module.exports = { activate, deactivate };
