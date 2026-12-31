#!/usr/bin/env node
// Renders data.json into a 1920x1080, 30 fps wrapped video.
//   node render.mjs qa      one still per scene            (--qa-dir output/qa-frames)
//   node render.mjs still 19.3 20.1                        any moments, into --qa-dir
//   node render.mjs full    soundtrack + frames + mp4      (--out output/ai-wrapped-2026.mp4)
// Options: --data file.json  --theme editorial|acid|solar|synth  --out-dir output  --workers 6  --keep-frames
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { parseArgs } from 'node:util';

const dir = import.meta.dirname;
const FPS = 30;

const { values: o, positionals: [mode = 'qa', ...rest] } = parseArgs({
  allowPositionals: true,
  options: {
    data: { type: 'string', default: path.join(dir, '..', 'output', 'data.json') },
    theme: { type: 'string', default: 'editorial' },
    'out-dir': { type: 'string', default: path.join(dir, '..', 'output') },
    out: { type: 'string', default: '' },
    'qa-dir': { type: 'string', default: '' },
    workers: { type: 'string', default: '6' },
    'keep-frames': { type: 'boolean', default: false },
  },
});

if (!['qa', 'still', 'full'].includes(mode)) {
  console.error(`Unknown mode "${mode}". Use qa, still or full.`);
  process.exit(2);
}

const outDir = path.resolve(o['out-dir']);
fs.mkdirSync(outDir, { recursive: true });
const data = JSON.parse(fs.readFileSync(o.data, 'utf8'));
const outMp4 = o.out ? path.resolve(o.out) : path.join(outDir, `ai-wrapped-${data.year || 2026}.mp4`);
const qaDir = o['qa-dir'] ? path.resolve(o['qa-dir']) : path.join(outDir, 'qa-frames');

// Check that parts reconcile with headline total_sessions
const H = data.headline_stats;
const sum = (a, f) => a.reduce((s, x) => s + f(x), 0);
for (const [what, v] of [
  ['tools', sum(data.tools, (t) => t.sessions)],
  ['monthly totals', sum(data.monthly, (m) => m.total ?? (m.web || 0) + (m.cli_all || 0))],
  ['main + subagent', H.main_sessions + H.subagent_sessions],
]) {
  if (v !== H.total_sessions) {
    console.warn(`WARNING: ${what} = ${v}, but total_sessions = ${H.total_sessions}`);
  }
}

const run = (cmd, args, opt = {}) => {
  const r = spawnSync(cmd, args.map(String), { encoding: 'utf8', maxBuffer: 1 << 26, ...opt });
  if (r.error || r.status) {
    console.error(`${cmd} failed\n${r.error || ''}${r.stderr || ''}`);
    process.exit(1);
  }
  return r;
};

function findBrowserLaunchOptions() {
  if (process.env.CHROME_PATH && fs.existsSync(process.env.CHROME_PATH)) {
    return { executablePath: process.env.CHROME_PATH };
  }
  const candidates = [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
    '/Applications/Brave Browser.app/Contents/MacOS/Brave Browser',
    '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ];
  for (const p of candidates) {
    if (fs.existsSync(p)) return { executablePath: p };
  }
  return { channel: 'chrome' };
}

const br = await chromium.launch({
  ...findBrowserLaunchOptions(),
  headless: true,
  args: ['--force-color-profile=srgb'],
});

const open = async () => {
  const p = await br.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
  p.on('pageerror', (e) => {
    console.error('Scene error:', e.message);
    process.exit(1);
  });
  await p.addInitScript(([d, t]) => {
    window.DATA = d;
    window.THEME_NAME = t;
  }, [data, o.theme]);
  await p.goto('file://' + path.join(dir, 'scene.html'));
  await p.evaluate(() => document.fonts.ready);
  return p;
};

const shot = async (p, t, f) => {
  await p.evaluate((ts) => renderAt(ts), t);
  await p.screenshot({ path: f, type: 'png' });
};

const p0 = await open();
if (mode !== 'full') {
  fs.mkdirSync(qaDir, { recursive: true });
  const list = mode === 'still' ? rest.map((t) => ['t' + (+t).toFixed(2), +t]) : await p0.evaluate(() => STILLS);
  for (const [n, t] of list) {
    await shot(p0, t, path.join(qaDir, n + '.png'));
  }
  console.log('wrote QA stills to', qaDir);
} else {
  const cues = await p0.evaluate(() => CUES);
  // Everything temporary goes in our own folder; never touch files already in --out-dir
  const tmp = fs.mkdtempSync(path.join(outDir, '.render-'));
  process.on('exit', () => {
    if (!o['keep-frames']) fs.rmSync(tmp, { recursive: true, force: true });
  });
  const cuesPath = path.join(tmp, 'cues.json');
  fs.writeFileSync(cuesPath, JSON.stringify(cues));

  // Synthesize soundtrack (gracefully falls back to silent track if numpy is missing)
  const raw = path.join(tmp, 'audio_raw.wav');
  const wav = path.join(tmp, 'audio.wav');
  const audioRun = spawnSync('python3', [path.join(dir, 'audio.py'), '--cues', cuesPath, '--out', raw], { encoding: 'utf8' });
  let hasAudio = false;
  if (!audioRun.error && audioRun.status === 0 && fs.existsSync(raw)) {
    const LN = 'loudnorm=I=-16:TP=-1.5:LRA=11';
    const probe = run('ffmpeg', ['-hide_banner', '-i', raw, '-af', LN + ':print_format=json', '-f', 'null', '-']).stderr;
    const match = probe.match(/\{[^{}]*"input_i"[^{}]*\}/);
    if (match) {
      const m = JSON.parse(match[0]);
      run('ffmpeg', [
        '-y', '-v', 'error', '-i', raw,
        '-af', `${LN}:measured_I=${m.input_i}:measured_TP=${m.input_tp}:measured_LRA=${m.input_lra}:measured_thresh=${m.input_thresh}:offset=${m.target_offset}:linear=true`,
        '-ar', 48000, wav,
      ]);
      hasAudio = true;
    }
  } else {
    console.warn('Note: soundtrack skipped (install numpy for synthesized audio). Rendering silent video.');
    if (audioRun.stderr) console.warn(audioRun.stderr.trim());
  }

  const fr = path.join(tmp, 'frames');
  fs.mkdirSync(fr);
  const total = Math.round(cues.duration * FPS);
  let next = 0;
  await Promise.all(
    Array.from({ length: +o.workers }, async (_, w) => {
      const p = w ? await open() : p0;
      while (next < total) {
        const i = next++;
        await shot(p, i / FPS, path.join(fr, String(i).padStart(5, '0') + '.png'));
        if (i % 150 === 0) console.log(`frame ${i}/${total}`);
      }
    }),
  );

  const ffArgs = ['-y', '-v', 'error', '-framerate', FPS, '-i', path.join(fr, '%05d.png')];
  if (hasAudio) {
    ffArgs.push('-i', wav);
  }
  ffArgs.push(
    '-vf', 'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p',
    '-c:v', 'libx264', '-preset', 'slow', '-profile:v', 'high', '-level', '4.1',
    '-pix_fmt', 'yuv420p', '-crf', 18, '-maxrate', '20M', '-bufsize', '25M',
    '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv',
  );
  if (hasAudio) {
    ffArgs.push('-c:a', 'aac', '-ar', 48000, '-ac', 2, '-b:a', '192k');
  }
  ffArgs.push('-t', cues.duration, '-movflags', '+faststart', outMp4);
  run('ffmpeg', ffArgs);

  if (o['keep-frames']) console.log('kept frames in', fr);
  console.log('wrote', outMp4);
}
await br.close();
