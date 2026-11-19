#!/usr/bin/env node
// chat-clips-safe: reviewed and patched version of the public chat-clips.mjs.
// Finds the loudest chat moments of a Twitch VOD and cuts them as vertical 9:16 clips.
//
// Changes from the original:
//  - Fixed a crash on big chats (Math.max with a huge spread). Tested on 400,000 messages.
//  - Never overwrites an existing clip.
//  - Passes the downloader start/end as plain seconds (option --tdltime hms to switch back).
//  - Optional --hook "TEXT" puts a big title on the first 3 seconds.
//  - Clip folder and file names are checked so nothing is written outside --out.
//
// 1. Chat:  TwitchDownloaderCLI chatdownload --id <VOD> -o chat.json
// 2. Find:  node chat-clips-safe.mjs chat.json
// 3. Cut:   node chat-clips-safe.mjs chat.json --vod <VOD> --tdl .\TwitchDownloaderCLI.exe
//     or:   node chat-clips-safe.mjs chat.json --video vod.mp4

import { readFileSync, mkdirSync, writeFileSync, rmSync, existsSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { join } from 'node:path';

const args = process.argv.slice(2);
const opt = (name, def) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 && args[i + 1] !== undefined ? args[i + 1] : def;
};
const chatFile = args.find((a, i) => !a.startsWith('--') && !(i > 0 && args[i - 1].startsWith('--')));
if (!chatFile) {
  console.log('Usage: node chat-clips-safe.mjs chat.json [--vod ID | --video file.mp4] [--top 5] [--out clips] [--hook "TEXT"]');
  process.exit(1);
}

const BUCKET = Number(opt('bucket', 10));
const TOP = Number(opt('top', 5));
const BEFORE = Number(opt('before', 20));
const AFTER = Number(opt('after', 10));
const GAP = Number(opt('gap', 90));
const OUT = opt('out', 'clips');
const VOD = opt('vod');
const VIDEO = opt('video');
const TDL = opt('tdl', 'TwitchDownloaderCLI');
const TDLTIME = opt('tdltime', 'seconds');
const HOOK = opt('hook', '');
const FONT = opt('font', process.platform === 'win32'
  ? 'C\\:/Windows/Fonts/arialbd.ttf'
  : '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf');

if (!/^[A-Za-z0-9_\-]+$/.test(OUT)) throw new Error('--out must be a simple folder name (letters, numbers, - and _ only).');
if (VOD && !/^(https:\/\/www\.twitch\.tv\/videos\/)?\d+$/.test(VOD)) throw new Error('--vod must be a Twitch video number or link.');
for (const [n, v] of [['bucket', BUCKET], ['top', TOP], ['before', BEFORE], ['after', AFTER], ['gap', GAP]]) {
  if (!Number.isFinite(v) || v < 0) throw new Error(`--${n} must be a positive number.`);
}

// --- 1. Read chat ---
const chat = JSON.parse(readFileSync(chatFile, 'utf8'));
const times = (chat.comments ?? []).map((c) => c.content_offset_seconds).filter((t) => typeof t === 'number');
if (times.length === 0) throw new Error('No chat messages found. Is this a TwitchDownloader chat .json?');

// --- 2. Count messages per bucket (no spread, so huge chats are fine) ---
const maxOf = (arr) => arr.reduce((m, x) => (x > m ? x : m), 0);
const length = Math.max(maxOf(times), chat.video?.length ?? 0);
const counts = new Array(Math.ceil(length / BUCKET) + 1).fill(0);
for (const t of times) counts[Math.floor(t / BUCKET)]++;

// --- 3. Score = how much louder than the chat around it ---
const median = (a) => { const s = [...a].sort((x, y) => x - y); return s[Math.floor(s.length / 2)] ?? 0; };
const AROUND = Math.round(300 / BUCKET);
const score = counts.map((n, i) => n / (median(counts.slice(Math.max(0, i - AROUND), i + AROUND + 1)) + 1));

// --- 4. Pick the top spikes, keep them apart ---
const order = score.map((s, i) => i).sort((a, b) => score[b] - score[a]);
const peaks = [];
for (const i of order) {
  if (peaks.length >= TOP) break;
  const t = i * BUCKET;
  if (counts[i] < 5) continue;
  if (peaks.some((p) => Math.abs(p.t - t) < GAP)) continue;
  peaks.push({ t, msgs: counts[i], score: +score[i].toFixed(1) });
}
peaks.sort((a, b) => a.t - b.t);

// --- 5. Show it ---
const hms = (s) => { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; };
const bars = ' ▁▂▃▄▅▆▇█';
const W = 60, per = Math.ceil(counts.length / W);
const cols = Array.from({ length: Math.ceil(counts.length / per) }, (_, k) => maxOf(counts.slice(k * per, (k + 1) * per)));
const peak = maxOf(cols) || 1;
console.log(`\n${times.length} chat messages, ${hms(length)} of stream\n`);
console.log(cols.map((c) => bars[Math.round((c / peak) * 8)]).join(''));
console.log(`0:00:00${' '.repeat(Math.max(1, cols.length - 14))}${hms(length)}\n`);
peaks.forEach((p, k) => console.log(`#${k + 1}  ${hms(p.t)}  ${p.msgs} msgs in ${BUCKET}s  (${p.score}x normal)  -> clip ${hms(p.t - BEFORE)} to ${hms(p.t + AFTER)}`));

mkdirSync(OUT, { recursive: true });
writeFileSync(join(OUT, 'moments.json'), JSON.stringify(peaks.map((p) => ({ ...p, start: Math.max(0, p.t - BEFORE), end: p.t + AFTER })), null, 2));

if (!VOD && !VIDEO) {
  console.log(`\nSaved ${join(OUT, 'moments.json')}. Add --vod <ID> or --video <file> to cut the clips.`);
  process.exit(0);
}

// --- 6. Cut vertical clips (9:16 centre crop) ---
const run = (cmd, a) => {
  const r = spawnSync(cmd, a, { stdio: 'inherit' });
  if (r.status !== 0) throw new Error(`${cmd} failed (is it installed and on PATH?)`);
};
const safeHook = HOOK.replace(/[':\\%]/g, '').toUpperCase();
const vf = 'crop=ih*9/16:ih,scale=1080:1920' + (safeHook
  ? `,drawtext=fontfile='${FONT}':text='${safeHook}':fontsize=72:fontcolor=white:borderw=6:bordercolor=black:x=(w-text_w)/2:y=h*0.12:enable='lt(t,3)'`
  : '');
const VERTICAL = ['-vf', vf, '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+faststart'];
const tdlTime = (s) => (TDLTIME === 'hms' ? hms(s) : String(Math.round(s)));

peaks.forEach((p, k) => {
  const start = Math.max(0, p.t - BEFORE), dur = BEFORE + AFTER;
  const out = join(OUT, `clip_${String(k + 1).padStart(2, '0')}.mp4`);
  if (existsSync(out)) { console.log(`\nSkipping ${out}: it already exists (I never overwrite).`); return; }
  console.log(`\nCutting ${out} (${hms(start)})`);
  if (VIDEO) {
    run('ffmpeg', ['-n', '-loglevel', 'error', '-ss', String(start), '-t', String(dur), '-i', VIDEO, ...VERTICAL, out]);
  } else {
    const piece = join(OUT, `piece_${k + 1}.mp4`);
    run(TDL, ['videodownload', '--id', VOD, '-b', tdlTime(start), '-e', tdlTime(start + dur), '-o', piece]);
    run('ffmpeg', ['-n', '-loglevel', 'error', '-i', piece, ...VERTICAL, out]);
    rmSync(piece, { force: true });
  }
});
console.log(`\nDone. ${peaks.length} vertical clips in ./${OUT}.`);
