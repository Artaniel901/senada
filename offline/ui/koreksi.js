// Koreksi: the user says what a translation should have been, over the wrong words, where they stand. Loaded before app.js.
'use strict';

const SVG = 'http://www.w3.org/2000/svg';
function drawing(viewBox, cls, paths) {
  const s = document.createElementNS(SVG, 'svg');
  s.setAttribute('viewBox', viewBox);
  s.setAttribute('class', cls);
  s.setAttribute('aria-hidden', 'true');
  for (const [d, c] of paths) {
    const p = document.createElementNS(SVG, 'path');
    p.setAttribute('d', d);
    p.setAttribute('pathLength', '100');
    if (c) p.setAttribute('class', c);
    s.append(p);
  }
  return s;
}
// A pencil. Under it runs the logo's pink voice line, drawn only once the user's own words are kept.
const pencil = () => drawing('0 0 24 24', 'ico', [
  ['M4 19.2 5.1 15 15.6 4.5a2.26 2.26 0 0 1 3.2 3.2L8.3 18.2Z'], ['m13.6 6.5 3.2 3.2'],
  ['M12 20.8c1.5 0 1.6-2.6 3.2-2.6s1.7 2.6 3.3 2.6 1.6-1.2 2.7-1.2', 'voice'],
]);
// The logo's two voices, crossing once and going on as one line: a translation is on its way.
function voices() {
  const s = drawing('10 18 40 24', 'voices', [['M12 40C19 40 20 24 27 24S34 30 40 30', 'pink'], ['M12 20C19 20 20 36 27 36S34 30 40 30H48']]);
  s.removeAttribute('aria-hidden');
  s.setAttribute('role', 'img');
  s.setAttribute('aria-label', t('Menerjemahkan…'));
  return s;
}

// In the app's own language, which the user reads, "what I meant" and "the right translation" are the same words.
const twoWays = (tgt) => tgt !== UI_LANG;
// As Corrections.find in store.py: a line that was misheard counts under what was really said, too.
const fixFor = (text, tgt) => state.fixes.find((f) => f.tgt === tgt && f.src !== tgt && (f.said || f.text) === (text || '').trim());
const loadFixes = async () => { state.fixes = await api.corrections(); markFix($('fixDst'), !!result && !!fixFor(result.text, result.tgt)); };
// A call to Python that breaks off reads as an error like any other, or the voices would run on for good.
const tried = (call) => call.catch((e) => ({ error: `Terjemahan gagal: ${e?.message || e}` }));
// The same line can be on the page twice, in the running session and in its record, or be gone: a new session has the list.
function redraw(line) {
  const lists = [...document.querySelectorAll('.lines')].filter((list) => findLine(list, line));
  for (const list of lists) addLine(list, line, false);
  return lists.length > 0;
}
// By the time a translation is back the user may be writing somewhere else: only a focus that went nowhere comes back.
const focusIfLost = (node) => { if (document.activeElement === document.body) node?.focus({ preventScroll: true }); };

// The same text with a typing error put right: one spot, two letters at most, no number. What is written here can wait for that.
// It is still kept only for the text it was written about: one letter makes "kamu" of "kami", and one syllable "come" of "go".
function near(a, b) {
  a = a.trim(); b = b.trim();
  const most = Math.min(a.length, b.length);
  let from = 0, to = 0;
  while (from < most && a[from] === b[from]) from++;
  while (to < most - from && a.at(-1 - to) === b.at(-1 - to)) to++;
  const x = a.slice(from, a.length - to), y = b.slice(from, b.length - to), size = Math.max(x.length, y.length);
  return size <= 2 && size * 4 <= most && !/\d/.test(x + y);
}
// The last words written there and not kept: the try failed, or the box closed because Senada translated again.
let unsaved = null;

// How the button looks: `kept` marks a translation the user corrected.
function markFix(b, kept) {
  b.classList.toggle('kept', kept);
  b.title = t(kept ? 'Sudah dikoreksi' : 'Koreksi');
  b.setAttribute('aria-label', kept ? `${t('Koreksi')}, ${t('Sudah dikoreksi')}` : t('Koreksi'));
}
function lineFixButton(kept, onClick) {
  const b = el('button', { className: 'fix mini', type: 'button' }, pencil());
  markFix(b, kept);
  b.addEventListener('click', onClick);
  // Up and Down go from line to line, so a long transcript is not one Tab per sentence.
  b.addEventListener('keydown', (e) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (!step) return;
    const all = [...b.closest('ol').querySelectorAll('.fix.mini')];
    const next = all[all.indexOf(b) + step];
    if (next) { e.preventDefault(); next.focus(); }
  });
  return b;
}

// Enter does what the button says, Shift+Enter starts a new line, Esc closes. While a Korean syllable is still
// being put together, Enter only finishes the syllable.
function fixKeys(root, go, close) {
  root.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === 'Enter' && !e.shiftKey && e.target.tagName === 'TEXTAREA') { e.preventDefault(); go(e.target); }
  });
}
function smallButton(label, onClick) {
  const b = el('sakuga-button', { textContent: t(label) });
  b.setAttribute('variant', 'secondary');
  b.addEventListener('click', () => { if (!b.disabled) onClick(); });
  return b;
}

// Text page. `translation`: kept as it is, at once. `meaning`: Senada translates again with it.
// `pressed`: with the big button, which also asks for the text on the left as it is now.
async function keepText({ meaning = '', translation = '' }, pressed) {
  const before = result, words = unsaved, mine = ask, same = () => $('srcText').value === before.text;
  const fix = { text: before.text, src: before.src, tgt: before.tgt, meaning: meaning || before.meaning, translation, said: '' };
  let r;
  const send = async (n) => (r = await tried(api.correct({ ...fix, ask: n })));
  if (same()) lastAsked = askKey();  // the page need not ask for it as well
  const newest = translation ? (await send()) && ask === mine : await write(send);
  await loadFixes();
  refreshHistory();
  if (!r.error && unsaved === words) unsaved = null;
  // The user went on to another text: the correction is kept all the same, and an error in the foot would not be seen.
  if (r.error && (!newest || !same())) toast(t('Koreksi gagal'));
  if (!newest) return;
  if (r.error) {  // the old translation stands again; the next press on Koreksi opens with what was written
    lastAsked = '';
    showResult(before, before.note);
    $('timing').textContent = tMsg(r.error);
  } else showResult({ ...before, out: r.text, meaning: fix.meaning }, r.note);
  focusIfLost($('fixDst'));
  // Put right while the box was open, the text on the left gets a translation of its own, made with these words in mind.
  if (!same() && (pressed || ($('asType').checked && !typingTimer))) translateNow(pressed);
}

// A heard line, live or in a record. `said`: what was really said, when Senada misheard.
async function keepLine(list, line, { said = '', meaning = '', translation = '' }) {
  // What was meant by the words misheard says nothing about the right ones.
  const next = { ...line, src: said || line.src, meaning: meaning || (said ? '' : line.meaning || ''), note: '', fixes: [], error: '', draft: null };
  if (!translation && line.srcLang !== line.dstLang) redraw({ ...next, translating: true });
  const r = await tried(api.correct({
    text: line.src, src: line.srcLang, tgt: line.dstLang, said, meaning: next.meaning, translation, sid: line.sid, line: line.id,
  }));
  await loadFixes();
  const there = redraw(r.error ? { ...line, error: r.error } : { ...next, dst: r.text, corrected: true });
  if (r.error && !there) toast(t('Koreksi gagal'));
  focusIfLost(findLine(list, line)?.querySelector('.fix'));
  if (list.closest('#recordDetail')) loadRecords();  // the list of records shows the first line of each
}

// Model page: everything the user corrected, newest first. A deleted row stays until the page is left, so it can come back.
function renderFixes() {
  $('fixPanel').hidden = !state.fixes.length;
  $('fixList').replaceChildren(...state.fixes.map((f) => {
    const under = f.said && f.said !== f.out ? t('Yang diucapkan: {text}', { text: f.said }) : f.meaning ? t('Maksudnya: {text}', { text: f.meaning }) : '';
    const del = el('button', { className: 'plain danger', type: 'button', textContent: t('Hapus') });
    const row = el('li', {},
      el('span', { className: 'pair-tag', textContent: `${langName(f.src)} → ${langName(f.tgt)}` }),
      el('div', { className: 'from' }, el('p', { textContent: f.text }), under ? el('p', { className: 'meant', textContent: under }) : null),
      el('p', { className: 'to', textContent: f.out }),
      del);
    del.addEventListener('click', async () => {
      const gone = row.classList.toggle('gone');
      del.classList.toggle('danger', !gone);
      del.textContent = t(gone ? 'Kembalikan' : 'Hapus');
      await (gone ? api.delete_correction(f.id) : api.restore_correction(f));
      await loadFixes();
    });
    return row;
  }));
}

function setupFixes() {
  $('working').append(voices());
  $('fixDst').prepend(pencil());
  $('fixDst').addEventListener('click', () => { if ($('fixDst').getAttribute('aria-disabled') !== 'true') Koreksi.text(); });
}

// ───────── You write over the wrong words, where they stand ─────────
// One box. Senada takes what you type for the finished translation or for what you meant, shows which one on the
// switch and on the button, and lets you change it.
const Koreksi = (() => {
  let closeText = null, closeLine = null, open = null;
  let waiting = false;  // Senada wanted to translate again while the user was writing here

  // Only a clear sign makes it a translation. Taking a meaning for a translation would keep wrong words for good;
  // the other way round costs one more second, and the model gives a finished sentence back almost unchanged.
  // Into a language the user reads, only words in the language of the source count as a meaning.
  async function guess(typed, { src, tgt, out }) {
    const words = (s) => s.toLowerCase().match(/[\p{L}\p{N}]+/gu) || [];
    const now = words(typed), before = new Set(words(out));
    if (!now.length) return null;
    if (typed === out.trim()) return 'translation';
    const lang = await api.detect(typed);
    if (!twoWays(tgt)) return lang === src ? 'meaning' : 'translation';
    if (lang) return lang === tgt ? 'translation' : 'meaning';
    return now.filter((w) => before.has(w)).length * 2 >= now.length ? 'translation' : 'meaning';
  }

  // The box and the foot under it, the same on a sheet and on a line. `said` is the box with the heard words (lines only);
  // without `box` nothing was translated, and only the heard words can be wrong.
  function editor({ item, box, said, footClass, onKeep, close }) {
    let kind = item.draft?.kind || 'translation', chosen = !!item.draft?.chosen, turn = 0;
    const two = twoWays(item.tgt);
    const go = smallButton('Simpan', () => keep());
    const cancel = el('button', { className: 'plain', type: 'button', textContent: t('Batalkan') });
    cancel.addEventListener('click', () => close());
    const halves = { meaning: 'Maksud', translation: 'Terjemahan' };
    const kinds = el('div', { className: 'style-switch kinds' }, ...Object.entries(halves).map(([k, label]) => {
      const b = el('button', { type: 'button', textContent: t(label) });
      b.dataset.kind = k;
      b.addEventListener('click', () => pick(k));
      return b;
    }));
    kinds.setAttribute('role', 'group');
    kinds.setAttribute('aria-label', t('Koreksi'));
    const foot = el('div', { className: footClass }, kinds, el('div', { className: 'acts' }, cancel, go));

    const typed = () => (box ? box.value.trim() : '');
    const heard = () => { const v = said ? said.value.trim() : ''; return v && v !== item.text.trim() ? v : ''; };
    const wrote = () => !!typed() && (kind === 'meaning' ? typed() !== item.meaning : typed() !== item.out.trim());
    function draw() {
      const again = !!box && (kind === 'meaning' || (!wrote() && !!heard()));
      go.textContent = t(again ? 'Terjemahkan ulang' : 'Simpan');
      go.disabled = !(wrote() || heard());
      if (box) box.placeholder = kind === 'meaning' ? t('Dengan kata lain…') : '';
      kinds.hidden = !box || (!two && !chosen && kind === 'translation');
      for (const b of kinds.children) b.setAttribute('aria-pressed', String(b.dataset.kind === kind));
    }
    async function look() {
      const mine = ++turn;
      if (!chosen) {
        const k = await guess(typed(), item);
        if (mine !== turn) return;
        if (k) kind = k;
      }
      draw();
    }
    function pick(k) {
      chosen = true;
      turn++;
      if (k === 'meaning' && typed() === item.out.trim()) box.value = item.meaning;
      if (k === 'translation' && (!typed() || typed() === item.meaning)) box.value = item.out;
      kind = k;
      draw();
      box.focus();
      box.select();
    }
    function keep(pressed = false) {
      if (go.disabled) return;
      const fix = { said: heard() };
      if (wrote()) fix[kind] = typed();
      close(false);
      onKeep(fix, pressed);
    }
    box?.addEventListener('input', look);
    said?.addEventListener('input', draw);
    draw();
    return { foot, keep, ready: () => !go.disabled, draft: () => ({ said: heard(), kind, chosen, typed: wrote() ? typed() : undefined }) };
  }

  const boxOf = (className, value, label) => {
    const b = el('textarea', { className, value, spellcheck: false, rows: 1, maxLength: 20000 });
    b.setAttribute('aria-label', t(label));
    return b;
  };

  // The lavender sheet turns white, like the one you type in: for now it is yours.
  function text() {
    if (closeText) return closeText();
    if (typingTimer && $('srcText').value !== result.text) return translateNow();  // typed just now: its translation comes first
    const sheet = $('outSheet');
    const draft = unsaved && unsaved.tgt === result.tgt && near(unsaved.text, result.text) ? unsaved : null;
    const box = boxOf('fix-box', draft?.typed ?? result.out, 'Koreksi');
    const wrap = el('div', { className: 'fix-sheet' }, box);
    closeText = (back = true) => {
      if (back && draft) unsaved = null;
      if (!back && open.ready() && result) unsaved = { text: result.text, tgt: result.tgt, ...open.draft() };
      const again = back && waiting;
      closeText = open = null;
      waiting = false;
      sheet.classList.remove('fixing');
      wrap.remove();
      if (back) $('fixDst').focus();
      if (again) translateNow();
    };
    open = editor({ item: { ...result, draft }, box, footClass: 'cel-foot fix-foot', onKeep: keepText, close: (back) => closeText?.(back) });
    wrap.append(open.foot);
    fixKeys(wrap, () => open.keep(), () => closeText?.());
    sheet.classList.add('fixing');
    sheet.append(wrap);
    box.focus({ preventScroll: true });
    if (!draft) box.select();
  }

  // Both texts of the line open for writing: the heard words and the translation. You change the one that is wrong.
  function line(list, li, l) {
    const again = li.classList.contains('fixing');
    closeLine?.(again);
    if (again) return;
    const same = l.srcLang === l.dstLang;  // heard in the language it is shown in: only the heard words can be wrong
    const item = { text: l.src, src: l.srcLang, tgt: l.dstLang, out: l.dst || l.src, meaning: l.meaning || '', draft: l.draft };
    const box = same ? null : boxOf('line-box', l.draft?.typed ?? item.out, 'Terjemahan');
    const said = boxOf(same ? 'line-box' : 'line-box said', l.draft?.said || l.src, 'Yang diucapkan');
    const form = el('div', { className: 'line-fix' },
      same ? said : el('div', { className: 'heard' }, el('span', { className: 'lang', textContent: langName(l.srcLang) }), said), box);
    const button = () => li.querySelector('.fix');  // the engine may redraw the line meanwhile
    const { foot, keep, ready, draft } = editor({ item, box, said, footClass: 'line-foot', onKeep: (fix) => keepLine(list, l, fix), close: (back) => closeLine?.(back) });
    closeLine = (back = true) => {
      l.draft = !back && ready() ? draft() : null;  // for the next time: another line was opened, or keeping it fails
      closeLine = null;
      li.classList.remove('fixing');
      form.remove();
      button()?.setAttribute('aria-expanded', 'false');
      if (back) button()?.focus();
    };
    form.append(foot);
    fixKeys(form, () => keep(), () => closeLine?.());
    li.classList.add('fixing');
    li.append(form);
    button().setAttribute('aria-expanded', 'true');
    (box || said).focus({ preventScroll: true });
    if (!l.draft) (box || said).select();
    li.scrollIntoView({ block: 'nearest' });
    foot.scrollIntoView({ block: 'nearest' });  // a line can be taller than the list
  }

  // What is written here comes first, as long as the text on the left is the one it is about.
  // `run`: the big Terjemahkan button keeps it instead of throwing it away.
  // `holds`: Senada does not translate again on its own (after typing, or in another style) before the box is closed.
  const about = () => !!open?.ready() && near($('srcText').value, result.text);
  const run = () => { if (!about()) return false; open.keep(true); return true; };
  const holds = () => (waiting = about() && tgtBar.value === result.tgt && ['auto', result.src].includes(srcBar.value));
  return { text, line, run, holds, close: () => closeText?.(false) };
})();
