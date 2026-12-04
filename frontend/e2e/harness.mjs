// QA-3: testopsætning til Playwright-røgtestene — starter mock-PLC og en rigtig SCADA-backend lokalt, lægger testdata ind
// gennem API'et og rydder op bagefter. Rører aldrig en rigtig PLC eller en rigtig database: alt ligger i en midlertidig mappe.
//
//   const env = await startEnv();   // { base, adminUser, adminPass, stop() }
//
// Forudsætninger: backend/.venv (eller SCADA_E2E_PYTHON) og bygget frontend (`npm run build` → frontend/dist).
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND = path.resolve(here, '..');
const BACKEND = path.resolve(FRONTEND, '..', 'backend');

export const ADMIN_USER = 'admin';
export const ADMIN_PASS = 'e2e-admin-pw-1';
export const DRAWING_NAME = 'E2E Tank';
export const TAG_LEVEL = 'e2e_niveau';
// mock-PLC'ens HR 5 sættes til 1234 → skala 0,1 giver 123,4 (over alarmgrænsen H = 100)
export const LEVEL_TEXT = /123[.,]4/;

const SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200">'
  + '<rect id="tank" x="20" y="20" width="120" height="160" fill="#cde" stroke="#345" stroke-width="3"/>'
  + '<text id="niveau_txt" x="160" y="100" font-size="28" fill="#123">---</text>'
  + '</svg>';

function pythonExe() {
  if (process.env.SCADA_E2E_PYTHON) return process.env.SCADA_E2E_PYTHON;
  const win = path.join(BACKEND, '.venv', 'Scripts', 'python.exe');
  const nix = path.join(BACKEND, '.venv', 'bin', 'python');
  if (fs.existsSync(win)) return win;
  if (fs.existsSync(nix)) return nix;
  return process.platform === 'win32' ? 'python' : 'python3';
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

async function waitFor(fn, what, timeoutMs = 30000) {
  const end = Date.now() + timeoutMs;
  let last;
  while (Date.now() < end) {
    try {
      const v = await fn();
      if (v) return v;
    } catch (e) { last = e; }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`Timeout: ${what}${last ? ` (${last.message})` : ''}`);
}

function launch(name, args, env, logs) {
  const child = spawn(pythonExe(), args, {
    cwd: BACKEND, env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1', ...env }, stdio: ['ignore', 'pipe', 'pipe'],
  });
  const buf = [];
  const keep = (d) => { buf.push(String(d)); if (buf.length > 200) buf.shift(); };
  child.stdout.on('data', keep);
  child.stderr.on('data', keep);
  child.exitedEarly = null;
  child.on('exit', (code) => { child.exitedEarly = code; });
  logs[name] = buf;
  return child;
}

async function killTree(child) {
  if (!child || child.exitCode !== null || child.killed) return;
  child.kill();
  await new Promise((r) => { child.once('exit', r); setTimeout(r, 4000); });
}

/** Klient mod SCADA-API'et med cookie-session — kun til testdata. */
class Api {
  constructor(base) { this.base = base; this.cookie = ''; }
  async call(method, url, body) {
    const res = await fetch(this.base + url, {
      method,
      headers: { 'Content-Type': 'application/json', ...(this.cookie ? { Cookie: this.cookie } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const set = res.headers.getSetCookie?.() ?? [];
    if (set.length) this.cookie = set.map((c) => c.split(';')[0]).join('; ');
    const text = await res.text();
    let json = null;
    try { json = JSON.parse(text); } catch { /* ikke JSON */ }
    if (!res.ok) throw new Error(`${method} ${url} → ${res.status}: ${text.slice(0, 300)}`);
    return json;
  }
}

/** Windows kan holde en frisk lukket mappe låst et øjeblik (virusscanner): rester fra tidligere kørsler fjernes ved næste start. */
function sweepStale() {
  for (const name of fs.readdirSync(os.tmpdir())) {
    if (!name.startsWith('scada-e2e-')) continue;
    const p = path.join(os.tmpdir(), name);
    try {
      if (Date.now() - fs.statSync(p).mtimeMs > 60_000) fs.rmSync(p, { recursive: true, force: true });
    } catch { /* stadig låst: næste gang */ }
  }
}

/** `prepare({ dataDir, python, backend })`: valgfri hook, der køres, før backend'en startes (fx for at lægge historik i trends.db). */
export async function startEnv({ prepare } = {}) {
  sweepStale();
  if (!fs.existsSync(path.join(FRONTEND, 'dist', 'index.html'))) {
    throw new Error('frontend/dist findes ikke — kør `npm run build` først');
  }
  const logs = {};
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'scada-e2e-'));
  const plcPort = await freePort();
  const appPort = await freePort();
  const children = [];
  const stop = async () => {
    for (const c of children.reverse()) await killTree(c);
    try { fs.rmSync(tmp, { recursive: true, force: true, maxRetries: 25, retryDelay: 300 }); } catch (e) { console.error(`(info) ${tmp} kunne ikke fjernes nu (${e.code}) — ryddes ved næste kørsel`); }
  };
  try {
    const plc = launch('plc', ['-m', 'mock_plc', '--port', String(plcPort)], {}, logs);
    children.push(plc);
    await waitFor(async () => (await fetch(`http://127.0.0.1:${plcPort}/api/ntp`)).status > 0, 'mock-PLC startede');
    // mock-PLC: log ind og sæt et kendt register (HR 5 = 1234) — mock'en simulerer kun HR 10 og 20-21
    const login = await fetch(`http://127.0.0.1:${plcPort}/api/login`, {
      method: 'POST', headers: { Authorization: 'Basic ' + Buffer.from('scada:scada123').toString('base64') },
    });
    const { token } = await login.json();
    const w = await fetch(`http://127.0.0.1:${plcPort}/api/registers/hr/5`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, body: JSON.stringify({ value: 1234 }),
    });
    if (!w.ok) throw new Error(`kunne ikke sætte HR 5 på mock-PLC'en (${w.status})`);

    if (prepare) await prepare({ dataDir: path.join(tmp, 'data'), python: pythonExe(), backend: BACKEND });
    const app = launch('app', ['-m', 'app'], {
      SCADA_DATA_DIR: path.join(tmp, 'data'), SCADA_HOST: '127.0.0.1', SCADA_PORT: String(appPort),
      SCADA_ADMIN_PASSWORD: ADMIN_PASS, SCADA_FRONTEND_DIR: path.join(FRONTEND, 'dist'),
      SCADA_POLL_FAST_S: '0.2', SCADA_POLL_SLOW_S: '0.5', SCADA_ALARM_TICK_S: '0.3', SCADA_BACKUP_HOURS: '0',
      SCADA_HEALTH_ALARM_WARMUP_S: '999', SCADA_TREND_FLUSH_S: '0.5', LOG_LEVEL: 'WARNING',
      SCADA_NET_STATE_DIR: path.join(tmp, 'net'), SCADA_UPDATE_STATE_DIR: path.join(tmp, 'upd'), SCADA_KEYS_DIR: path.join(tmp, 'keys'),
    }, logs);
    children.push(app);
    const base = `http://127.0.0.1:${appPort}`;
    await waitFor(async () => {
      if (app.exitedEarly !== null) throw new Error(`backend stoppede (kode ${app.exitedEarly}): ${logs.app.join('').slice(-800)}`);
      return (await fetch(`${base}/api/health`)).ok;
    }, 'backend startede', 40000);

    const api = new Api(base);
    await api.call('POST', '/api/auth/login', { username: ADMIN_USER, password: ADMIN_PASS });
    await api.call('POST', '/api/plcs', { key: 'plc1', base_url: `http://127.0.0.1:${plcPort}`, username: 'scada', password: 'scada123', sse_enabled: false });
    await api.call('POST', '/api/tags', {
      name: TAG_LEVEL, source: 'plc1:hr:5', scale: 0.1, unit: '%', decimals: 1, description: 'E2E niveau',
      alarm_h: 100, alarm_deadband: 1, trend: true, trend_interval_s: 1,
    });
    const created = await api.call('POST', '/api/drawings', { name: DRAWING_NAME, svg: SVG });
    const id = created.drawing.id;
    await api.call('PUT', `/api/drawings/${id}/bindings/niveau_txt`, { bindings: [{ tag: TAG_LEVEL, anim: 'text' }] });
    return { base, adminUser: ADMIN_USER, adminPass: ADMIN_PASS, drawingId: id, plcPort, logs, stop, api };
  } catch (e) {
    const tail = Object.entries(logs).map(([k, v]) => `--- ${k} ---\n${v.join('').slice(-600)}`).join('\n');
    await stop();
    throw new Error(`${e.message}\n${tail}`);
  }
}
