"""Owen's Apple Notes and Reminders into the Inbox (they only live on his Mac).

Run by launchd every minute with Moon's snippets venv Python (~/Library/LaunchAgents/com.owen.inbox-macsync.plist).
Every minute: carries out what Owen did on the page (inbox_mac_actions: tick a reminder,
add one, open a note) and re-reads open reminders, so one ticked on his phone leaves the
page within a minute. Every 5 minutes: every note (only changed ones are written). Writes only on change. Uses Moon's database helper, so no keys live here.
"""
import datetime, glob, hashlib, json, os, re, subprocess, sys, time
sys.path.insert(0, os.path.expanduser('~/moon-dashboard/tools/snippets'))
import moon

def _retry(fn, sql):
    # Train and cafe wifi drop connections; try a few times before giving up.
    for i in range(4):
        try: return fn(sql)
        except Exception:
            if i == 3: raise
            time.sleep(2 + i * 3)
def q(sql): return _retry(moon.q, sql)
def x(sql): return _retry(moon.x, sql)
STATE = os.path.expanduser('~/.moon-snippets/inbox_mac_state.json')
state_force_notes = [False]

def esc(s):
    return str(s if s is not None else '').replace("'", "''")

def osa(script, timeout=600):
    r = subprocess.run(['osascript', '-l', 'JavaScript', '-e', script], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:300])
    return json.loads(r.stdout or 'null')

# All notes in one go (Notes answers a whole column at once: 800 notes in under a second), so
# the page can search every note, not just the latest. Folders come per folder, the same way.
NOTES_JS = '''
var N = Application('Notes'), f = {};
N.folders().forEach(function (d) { var nm = d.name(); d.notes.id().forEach(function (i) { f[i] = nm; }); });
var ids = N.notes.id(), t = N.notes.name(), b = N.notes.plaintext(), m = N.notes.modificationDate(), a = N.notes.attachments.name(), out = [];
for (var i = 0; i < ids.length; i++) if (f[ids[i]] !== 'Recently Deleted') out.push({ id: ids[i], title: t[i], body: String(b[i] || '').slice(0, 8000), folder: f[ids[i]] || '', modified: m[i].toISOString(), attach: (a[i] || []).length });
JSON.stringify(out);
'''
# Reminders through Apple's EventKit (instant), not AppleScript, which times out on a big
# Reminders history. Needs PyObjC (pyobjc-framework-EventKit, in Moon's snippets venv).
import threading
def _store():
    import EventKit
    st = EventKit.EKEventStore.alloc().init(); ev = threading.Event(); res = {}
    def cb(ok, err): res['ok'] = ok; ev.set()
    try: st.requestFullAccessToRemindersWithCompletion_(cb)
    except AttributeError: st.requestAccessToEntityType_completion_(1, cb)
    ev.wait(60)
    if not res.get('ok'): raise RuntimeError('No access to Reminders')
    return st

def read_reminders():
    st = _store(); out = []; ev = threading.Event()
    def got(rs):
        for r in rs or []:
            due = None
            dc = r.dueDateComponents()
            if dc is not None:
                try:
                    import Foundation
                    d = Foundation.NSCalendar.currentCalendar().dateFromComponents_(dc)
                    if d is not None: due = __import__('datetime').datetime.fromtimestamp(d.timeIntervalSince1970(), __import__('datetime').timezone.utc).isoformat()
                except Exception: due = None
            made = None  # when he added it, for the Tasks page 'Newest first' (17 Nov 2026); kept in modified_at
            try:
                cd = r.creationDate()
                if cd is not None: made = __import__('datetime').datetime.fromtimestamp(cd.timeIntervalSince1970(), __import__('datetime').timezone.utc).isoformat()
            except Exception: made = None
            out.append({'id': r.calendarItemIdentifier(), 'title': r.title() or '', 'list': r.calendar().title(), 'due': due, 'body': r.notes() or '', 'modified': made})
        ev.set()
    st.fetchRemindersMatchingPredicate_completion_(st.predicateForIncompleteRemindersWithDueDateStarting_ending_calendars_(None, None, None), got)
    ev.wait(120)
    return out

def complete_reminder(rid):
    st = _store(); r = st.calendarItemWithIdentifier_(rid)
    if r is None: raise RuntimeError('Reminder not found')
    r.setCompleted_(True); ok, err = st.saveReminder_commit_error_(r, True, None)
    if not ok: raise RuntimeError(str(err))

def add_reminder(text, due=''):
    import EventKit, Foundation
    st = _store(); r = EventKit.EKReminder.reminderWithEventStore_(st)
    # First line is the reminder; anything after is its note, and a link opens the email it came from.
    lines = str(text).split('\n'); title, rest = lines[0], '\n'.join(lines[1:]).strip()
    r.setTitle_(title); r.setCalendar_(st.defaultCalendarForNewReminders())
    if rest:
        r.setNotes_(rest)
        m = re.search(r'https?://\S+', rest)
        if m: r.setURL_(Foundation.NSURL.URLWithString_(m.group(0)))
    if due:
        y, m, d = (int(v) for v in due.split('-'))
        dc = Foundation.NSDateComponents.alloc().init(); dc.setYear_(y); dc.setMonth_(m); dc.setDay_(d)
        r.setDueDateComponents_(dc)
    ok, err = st.saveReminder_commit_error_(r, True, None)
    if not ok: raise RuntimeError(str(err))

def set_due(rid, due=''):
    # Tasks page date chip (17 Nov 2026): '' clears the date.
    import Foundation
    st = _store(); r = st.calendarItemWithIdentifier_(rid)
    if r is None: raise RuntimeError('Reminder not found')
    if due:
        y, m, d = (int(v) for v in due.split('-'))
        dc = Foundation.NSDateComponents.alloc().init(); dc.setYear_(y); dc.setMonth_(m); dc.setDay_(d)
        r.setDueDateComponents_(dc)
    else:
        r.setDueDateComponents_(None)
    ok, err = st.saveReminder_commit_error_(r, True, None)
    if not ok: raise RuntimeError(str(err))

def rename_reminder(rid, text):
    st = _store(); r = st.calendarItemWithIdentifier_(rid)
    if r is None: raise RuntimeError('Reminder not found')
    r.setTitle_(text); ok, err = st.saveReminder_commit_error_(r, True, None)
    if not ok: raise RuntimeError(str(err))

def _html(text):
    import html
    return ''.join('<div>%s</div>' % (html.escape(l) if l.strip() else '<br>') for l in text.split('\n'))

# Finding the right note (1 Dec 2026, Owen: "I click Save, or I delete something, and it actually
# hasn't changed"). Apple Notes ids are not stable: iCloud recreates a note after it syncs and the
# id moves to another note, so an edit could land on the wrong one or on nothing. So every write
# checks the note it is about to touch still has the title and the time the tool last saw, and if
# the id has moved it finds the note by its title instead. If it cannot be sure, it refuses.
PICK_JS = """
function same(a, b) { return String(a || '').trim().slice(0, 60).toLowerCase() === String(b || '').trim().slice(0, 60).toLowerCase(); }
function fits(n, w) {
  try {
    if (w.title && !same(n.name(), w.title)) return false;
    if (w.base && Math.abs(n.modificationDate() - new Date(w.base)) > 1500) return false;
    return true;
  } catch (e) { return false; }
}
function pick(N, id, w) {
  try { var n = N.notes.byId(id); if (fits(n, w)) return n; } catch (e) {}
  if (w.title) {
    var c = [];
    try { c = N.notes.whose({ name: w.title })(); } catch (e) { c = []; }
    for (var i = 0; i < c.length; i++) if (fits(c[i], w)) return c[i];
    // Same note, edited elsewhere since: say so rather than write over it.
    for (var j = 0; j < c.length; j++) { try { if (same(c[j].name(), w.title)) throw new Error('That note changed somewhere else since. Reload and try again.'); } catch (e) { if (/changed somewhere else/.test(e.message)) throw e; } }
  }
  throw new Error('That note has moved in Apple Notes. Reload and try again.');
}
"""

# Owen's edit replaces the note's text. Refused when the note changed on the Mac since he
# opened it, or holds pictures or files (plain text would drop them).
EDIT_JS = PICK_JS + r"""
var N = Application('Notes'); var a = %s; var x = pick(N, %s, a);
var att = 0; try { att = x.attachments().length; } catch (e) {}
if (att) throw new Error('This note has pictures or files, edit it in Notes');
x.body = a.html;
delay(0.4);
var got = x.plaintext().replace(/\s+/g, ' ').trim().slice(0, 40), want = a.plain.replace(/\s+/g, ' ').trim().slice(0, 40);
if (want && got !== want) throw new Error('Apple Notes did not take the change. Try again in a moment.');
JSON.stringify({ id: x.id(), title: x.name(), modified: x.modificationDate().toISOString() });
"""

# Delete: N.delete(note) can do nothing at all and still say it worked (seen 1 Dec 2026), so the
# note deletes itself and we check it has really gone before telling him it has.
DELETE_JS = PICK_JS + r"""
var N = Application('Notes'); var w = %s; var x = pick(N, %s, w); var id = x.id();
x.delete();
delay(0.6);
var gone = true;
try { var y = N.notes.byId(id); gone = y.container().name() === 'Recently Deleted'; } catch (e) { gone = true; }
if (!gone) throw new Error('Apple Notes would not delete it. Try again in a moment.');
JSON.stringify('ok');
"""
# Saved page (28 Dec 2026): ticking one line takes only that line out of the note. The note's own HTML is kept and one
# block is cut from it, never rebuilt from plain text. A copy is kept first; if the note does not read exactly as
# expected afterwards, the copy goes straight back.
READ_JS = PICK_JS + r"""
var N = Application('Notes'); var x = pick(N, %s, %s); var att = 0; try { att = x.attachments().length; } catch (e) {}
JSON.stringify({ id: x.id(), html: x.body(), text: x.plaintext(), att: att });
"""
SWAP_JS = PICK_JS + r"""
var N = Application('Notes'); var a = %s; var x = pick(N, %s, a);
if (x.body() !== a.before) throw new Error('That note changed just now. Nothing was touched.');
x.body = a.html; delay(0.5);
JSON.stringify({ id: x.id(), title: x.name(), modified: x.modificationDate().toISOString(), text: x.plaintext(), html: x.body() });
"""
NOTE_COPIES = os.path.expanduser('~/.moon-snippets/note-copies')
BLOCK = re.compile(r'<(div|li|p|h1|h2|h3)\b[^>]*>((?:(?!<(?:div|li|p|h1|h2|h3|ul|ol|table)\b).)*?)</\1>\n?', re.S | re.I)
def _flat(h):
    import html
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', h))).strip()
def _norm(l): return re.sub(r'\s+', ' ', l).strip()
def _bare(l): return re.sub(r'^\s*([-*•◦▪]|\d+[.)]|\[[ x]\])\s+', '', _norm(l))
def _lines(t): return [_bare(l) for l in t.split('\n') if _norm(l)]
def cut_line(h, line):
    for m in BLOCK.finditer(h):
        if _flat(m.group(2)) and _bare(_flat(m.group(2))) == _bare(line): return h[:m.start()] + h[m.end():]
    raise RuntimeError('Could not find that line in the note. Nothing was touched.')
def put_line(h, lines, prev):
    import html
    new = ''.join('<div>%s</div>\n' % html.escape(_norm(l)) for l in lines)
    for m in BLOCK.finditer(h):
        if prev and _bare(_flat(m.group(2))) == _bare(prev) and m.group(1).lower() != 'li' and not re.match(r'\s*</(?!div)', h[m.end():]):
            return h[:m.end()] + new + h[m.end():] if not h[m.end():].lstrip().lower().startswith('</div>') else h + new
    return h + new
def change_lines(a):
    e = json.loads(a['text']); w = want(a['target'], '')
    n = osa(READ_JS % (json.dumps(a['target']), json.dumps(w)), 60)
    if n['att']: raise RuntimeError('This note has pictures, so it was left as it is.')
    os.makedirs(NOTE_COPIES, exist_ok=True); os.chmod(NOTE_COPIES, 0o700)
    keep = os.path.join(NOTE_COPIES, '%s-%d.json' % (datetime.date.today().isoformat(), int(a['id'])))
    with open(keep, 'w') as f: json.dump({'id': n['id'], 'title': w['title'], 'html': n['html']}, f)
    os.chmod(keep, 0o600)
    was, h = _lines(n['text']), n['html']
    if a['action'] == 'dropline':
        should = list(was)
        for l in e['lines']:
            h = cut_line(h, l); should.remove(_bare(l))
        if not should: raise RuntimeError('That is the whole note, so it was left as it is.')
    else:
        h = put_line(h, e['lines'], e.get('prev', '')); should = sorted(was + [_bare(l) for l in e['lines']])
    r = osa(SWAP_JS % (json.dumps(dict(w, before=n['html'], html=h)), json.dumps(a['target'])), 60)
    got = _lines(r['text'])
    if (got if a['action'] == 'dropline' else sorted(got)) != should:
        osa(SWAP_JS % (json.dumps({'title': r['title'], 'base': '', 'before': r['html'], 'html': n['html']}), json.dumps(r['id'])), 60)
        raise RuntimeError('Apple Notes changed more than that line, so the note was put back.')
    x("UPDATE inbox_mac SET id = '%s', title = '%s', modified_at = '%s', body = '%s' WHERE id = '%s'"
      % (esc(r['id']), esc(r['title']), esc(r['modified']), esc(r['text'][:8000]), esc(a['target'])))
    if r['id'] != a['target']: x("UPDATE inbox_mac_actions SET target = '%s' WHERE target = '%s' AND action IN ('dropline', 'addline')" % (esc(r['id']), esc(a['target'])))
    for f in glob.glob(NOTE_COPIES + '/*.json'):
        if time.time() - os.path.getmtime(f) > 30 * 86400: os.remove(f)

def _get(url):
    import urllib.request
    r = urllib.request.Request(url, headers={'User-Agent': 'curl/8.4.0', 'Accept-Language': 'en-GB'})
    with urllib.request.urlopen(r, timeout=25) as z: return z.geturl(), z.read(6000000)
def video_info(u):
    """Caption, who made it and its picture, from the public page. No sign-in, nothing of his is sent."""
    import html
    if 'instagram.com' in u:
        m = re.search(r'instagram\.com/(?:[\w.]+/)?(p|reel|reels|tv)/([\w-]+)', u)
        if not m: return '', '', ''
        h = _get('https://www.instagram.com/p/%s/embed/captioned/' % m.group(2))[1].decode('utf-8', 'replace')
        i = re.search(r'class="EmbeddedMediaImage"[^>]*?src="([^"]+)"', h); b = re.search(r'class="CaptionUsername"[^>]*>([^<]+)<', h)
        c = re.search(r'class="Caption">(.*?)<div class="CaptionComments"', h, re.S) or re.search(r'class="Caption">(.*?)</div>', h, re.S)
        cap = _flat(re.sub(r'<br\s*/?>', ' ', re.sub(r'<a class="CaptionUsername".*?</a>', '', c.group(1), flags=re.S))) if c else ''
        return cap, b.group(1) if b else '', html.unescape(i.group(1)) if i else ''
    if re.search(r'//v[mt]\.|tiktok\.com/t/', u): u = _get(u)[0].split('?')[0]
    m = re.search(r'/(video|photo)/(\d+)', u)
    if not m: return '', '', ''
    if m.group(1) == 'video':
        j = re.search(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', _get(u)[1].decode('utf-8', 'replace'), re.S)
        i = ((json.loads(j.group(1)).get('__DEFAULT_SCOPE__', {}).get('webapp.video-detail') or {}).get('itemInfo') or {}).get('itemStruct') or {} if j else {}
        return i.get('desc') or '', (i.get('author') or {}).get('uniqueId') or '', (i.get('video') or {}).get('cover') or ''
    # Slideshows: TikTok gives nothing without a sign-in, so say whose it is.
    who = re.search(r'tiktok\.com/@([\w.]+)/', u)
    return 'TikTok slideshow', who.group(1) if who else '', ''
def saved_media():
    """Up to 6 saved reels and TikToks a minute get their picture (small, 160px) and caption. Three goes each, then left."""
    import base64, tempfile
    n = 0
    for r in q("SELECT url, tries FROM inbox_saved_media WHERE at IS NULL ORDER BY tries, added DESC LIMIT 6") or []:
        cap = by = img = ''; ok = False
        try:
            if not re.match(r'https?://([a-z]+\.)?(instagram|tiktok)\.com/', r['url']): raise RuntimeError('not a video link')
            cap, by, pic = video_info(r['url'])
            if pic and re.match(r'https://[\w.-]+\.(cdninstagram|fbcdn|tiktokcdn|tiktokcdn-us|tiktokcdn-eu|ibyteimg|muscdn)\.(com|net)/', pic):
                with tempfile.TemporaryDirectory() as d:
                    a, b = d + '/a', d + '/b.jpg'; open(a, 'wb').write(_get(pic)[1])
                    subprocess.run(['sips', '-s', 'format', 'jpeg', '-s', 'formatOptions', '55', '--resampleWidth', '160', a, '--out', b], capture_output=True, timeout=30, check=True)
                    img = base64.b64encode(open(b, 'rb').read()).decode()
            ok = bool(cap or img)
        except Exception as e: print('video', r['url'][:80], str(e)[:120], file=sys.stderr)
        done = ok or int(r['tries'] or 0) >= 2
        x("UPDATE inbox_saved_media SET cap = '%s', by = '%s', img = %s, tries = tries + 1, at = %s WHERE url = '%s'"
          % (esc(cap[:600].replace('\x00', '')), esc(by[:80]), "'%s'" % img if img else 'NULL', 'now()' if done else 'NULL', esc(r['url'])))
        n += ok
    return n
NEW_JS = "var N = Application('Notes'); var n = N.Note({ body: %s }); N.defaultAccount().defaultFolder().notes.push(n); JSON.stringify('ok')"

def want(note_id, base):
    """What the tool thinks this note is: its title, and when it last saw it. Used to make sure a
    write lands on that note and not on whatever took its id over."""
    try:
        r = q("SELECT title, modified_at FROM inbox_mac WHERE id = '%s'" % esc(note_id)) or []
    except Exception:
        r = []
    return {'title': (r[0].get('title') or '') if r else '', 'base': base or ''}

def do_actions():
    for a in q("SELECT id, action, target, text FROM inbox_mac_actions WHERE done_at IS NULL ORDER BY id LIMIT 20") or []:
        if a['action'] in ('edit', 'note', 'delete', 'move', 'dropline', 'addline'): state_force_notes[0] = True  # reread notes either way, so the page shows what is really there
        moved = None
        try:
            if a['action'] == 'complete':
                complete_reminder(a['target'])
                x("UPDATE inbox_mac SET done = true WHERE id = '%s'" % esc(a['target']))
            elif a['action'] == 'add':
                add_reminder(a['text'], a.get('target') or '')
            elif a['action'] == 'due':
                set_due(a['target'], a.get('text') or '')
            elif a['action'] == 'rename':
                rename_reminder(a['target'], a['text'])
            elif a['action'] == 'open':
                osa("var N = Application('Notes'); N.activate(); N.notes.byId(%s).show(); JSON.stringify('ok')" % json.dumps(a['target']), 30)
            elif a['action'] == 'edit':
                e = json.loads(a['text'])
                w = want(a['target'], e.get('base', ''))
                if e.get('was') is not None: w['title'] = e['was']  # the page already shows the new title; look for the old one
                w.update({'html': _html(e['text']), 'plain': e['text']})
                r = osa(EDIT_JS % (json.dumps(w), json.dumps(a['target'])), 60)
                # The id can have moved under us; keep the tool pointing at the note it just wrote.
                x("UPDATE inbox_mac SET id = '%s', title = '%s', modified_at = '%s', body = '%s' WHERE id = '%s'"
                  % (esc(r['id']), esc(r['title']), esc(r['modified']), esc(e['text'][:8000]), esc(a['target'])))
                moved = r
            elif a['action'] in ('dropline', 'addline'):
                change_lines(a)
            elif a['action'] == 'delete':
                osa(DELETE_JS % (json.dumps(want(a['target'], '')), json.dumps(a['target'])), 60)
                x("DELETE FROM inbox_mac WHERE id = '%s'" % esc(a['target']))
            elif a['action'] == 'move':
                # Notes sort (13 Nov 2026): Lyrics moves a note into SONGS. Folder names are checked on the server.
                osa("var N = Application('Notes'); var f = N.folders.whose({ name: %s })(); if (!f.length) throw new Error('No folder ' + %s); N.move(N.notes.byId(%s), { to: f[0] }); JSON.stringify('ok')" % (json.dumps(a['text']), json.dumps(a['text']), json.dumps(a['target'])), 60)
                x("UPDATE inbox_mac SET list = '%s' WHERE id = '%s'" % (esc(a['text']), esc(a['target'])))
            elif a['action'] == 'trellopics':
                trello_list_pics(a['target'])
            elif a['action'] == 'note':
                osa(NEW_JS % json.dumps(_html(a['text'])), 60)
            res = 'ok moved ' + moved['id'] if moved and moved['id'] != a['target'] else 'ok'
        except Exception as e:
            res = 'error: ' + str(e)[:200]
        # He may have typed more while this was being written: then it stays waiting, now based on what was just saved.
        x("UPDATE inbox_mac_actions SET done_at = now(), result = '%s' WHERE id = %d%s" % (esc(res), int(a['id']), " AND text = '%s'" % esc(a['text']) if moved else ''))
        if moved: x("UPDATE inbox_mac_actions SET target = '%s', text = (text::jsonb || '%s'::jsonb)::text WHERE id = %d AND done_at IS NULL"
                    % (esc(moved['id']), esc(json.dumps({'base': moved['modified'], 'was': moved['title']})), int(a['id'])))

STICKY_DIR = os.path.expanduser('~/Sticky files')
def sticky_files():
    """Attachments added to a sticky note: from the private bucket to ~/Sticky files/<note>/, so a Claude chat can open them."""
    import urllib.request, urllib.parse
    rows = q("SELECT i.id, i.files, s.name FROM inbox_sticky_items i JOIN inbox_sticky s ON s.id = i.sticky_id WHERE i.cleared_at IS NULL AND i.files::text <> '[]' AND i.files::text NOT LIKE '%\"local\"%' LIMIT 10") or []
    for r in rows:
        files = r['files'] if isinstance(r['files'], list) else json.loads(r['files'] or '[]')
        folder = os.path.join(STICKY_DIR, re.sub(r'[^A-Za-z0-9 ._-]', '_', r['name']))
        os.makedirs(folder, exist_ok=True)
        for f in files:
            if f.get('local') or not f.get('path'): continue
            req = urllib.request.Request(moon.SB + '/storage/v1/object/sticky-files/' + urllib.parse.quote(f['path']), headers={'apikey': moon.KEY, 'Authorization': 'Bearer ' + moon.KEY})
            dest = os.path.join(folder, f['path'].replace('/', '-'))
            with urllib.request.urlopen(req, timeout=120) as resp, open(dest, 'wb') as out: out.write(resp.read())
            os.chmod(dest, 0o600)
            f['local'] = dest
        x("UPDATE inbox_sticky_items SET files = '%s'::jsonb WHERE id = %d" % (esc(json.dumps(files)), int(r['id'])))

TRELLO_KEYS = os.path.expanduser('~/.moon-snippets/trello.json')
CLAUDE_BOARD = '6ade3506b43df64e35a15320'
def trello_pics(state):
    """Pictures on the Claude Board's cards, saved to ~/Sticky files/Claude Board/<attachment id>-<name> every 5 minutes,
    so a pasted sticky note can point Claude at them. Needs Owen's own Trello key (Trello won't give files to Composio)."""
    if not os.path.exists(TRELLO_KEYS) or time.time() - state.get('trello_pics_at', 0) < 300: return
    state['trello_pics_at'] = time.time()
    import urllib.request
    k = json.load(open(TRELLO_KEYS))
    auth = 'OAuth oauth_consumer_key="%s", oauth_token="%s"' % (k['key'], k['token'])
    req = urllib.request.Request('https://api.trello.com/1/boards/%s/cards?fields=id,dueComplete&attachments=true&attachment_fields=id,name,url,mimeType' % CLAUDE_BOARD, headers={'Authorization': auth})
    cards = json.loads(urllib.request.urlopen(req, timeout=60).read())
    folder = os.path.join(STICKY_DIR, 'Claude Board'); os.makedirs(folder, exist_ok=True)
    for c in cards:
        if c.get('dueComplete'): continue
        for a in c.get('attachments') or []:
            if not (str(a.get('mimeType') or '').startswith('image/') or re.search(r'\.(png|jpe?g|gif|heic|webp)$', a.get('name') or '', re.I)): continue
            dest = os.path.join(folder, a['id'] + '-' + re.sub(r'[^A-Za-z0-9._-]', '_', a.get('name') or 'image'))
            if os.path.exists(dest): continue
            r = urllib.request.Request(a['url'], headers={'Authorization': auth})
            with urllib.request.urlopen(r, timeout=120) as resp, open(dest, 'wb') as out: out.write(resp.read())
            os.chmod(dest, 0o600)

def trello_list_pics(list_id):
    """17 Nov 2026: pictures on any Trello list, saved when Owen presses Copy with pictures on the Inbox Trello page.
    ~/Sticky files/Trello/<attachment id>-<name>; the copied text already points at these paths."""
    if not re.match(r'^[0-9a-f]{24}$', str(list_id or '')) or not os.path.exists(TRELLO_KEYS): return
    import urllib.request
    k = json.load(open(TRELLO_KEYS))
    auth = 'OAuth oauth_consumer_key="%s", oauth_token="%s"' % (k['key'], k['token'])
    req = urllib.request.Request('https://api.trello.com/1/lists/%s/cards?fields=id&attachments=true&attachment_fields=id,name,url,mimeType' % list_id, headers={'Authorization': auth})
    cards = json.loads(urllib.request.urlopen(req, timeout=60).read())
    folder = os.path.join(STICKY_DIR, 'Trello'); os.makedirs(folder, exist_ok=True)
    for c in cards:
        for a in c.get('attachments') or []:
            if not (str(a.get('mimeType') or '').startswith('image/') or re.search(r'\.(png|jpe?g|gif|heic|webp)$', a.get('name') or '', re.I)): continue
            dest = os.path.join(folder, a['id'] + '-' + re.sub(r'[^A-Za-z0-9._-]', '_', a.get('name') or 'image'))
            if os.path.exists(dest): continue
            r = urllib.request.Request(a['url'], headers={'Authorization': auth})
            with urllib.request.urlopen(r, timeout=120) as resp, open(dest, 'wb') as out: out.write(resp.read())
            os.chmod(dest, 0o600)

def sync(kind, rows, folder_key):
    """One upsert for all rows, one delete for anything gone from the Mac (deleted, or ticked there)."""
    sync_rows(kind, rows, folder_key)
    ids = [r['id'] for r in rows]
    x("DELETE FROM inbox_mac WHERE kind = '%s'%s" % (kind, (" AND id NOT IN (%s)" % ','.join("'%s'" % esc(i) for i in ids)) if ids else ''))

def sync_rows(kind, rows, folder_key):
    def lit(v): return ("'%s'" % esc(v)) if v else 'NULL'
    if rows:
        x("INSERT INTO inbox_mac (id, kind, title, body, list, due, modified_at, attach, done, synced_at) VALUES "
          + ','.join("('%s', '%s', '%s', '%s', '%s', %s, %s, %d, false, now())" % (esc(r['id']), kind, esc(r.get('title')), esc(r.get('body')), esc(r.get(folder_key)), lit(r.get('due')), lit(r.get('modified')), int(r.get('attach') or 0)) for r in rows)
          + " ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, body = EXCLUDED.body, list = EXCLUDED.list, due = EXCLUDED.due, modified_at = EXCLUDED.modified_at, attach = EXCLUDED.attach, done = false, synced_at = now()")

def sync_notes(state, notes):
    """Only notes that changed are written, 50 at a time; deleted ones are removed."""
    old, new = state.get('note_h') or {}, {}
    for n in notes: new[n['id']] = hashlib.md5(json.dumps(n, sort_keys=True).encode()).hexdigest()
    todo = [n for n in notes if old.get(n['id']) != new[n['id']]]
    for k in range(0, len(todo), 50): sync_rows('note', todo[k:k + 50], 'folder')
    if not old or set(old) != set(new):
        ids = list(new)
        x("DELETE FROM inbox_mac WHERE kind = 'note'%s" % ((" AND id NOT IN (%s)" % ','.join("'%s'" % esc(i) for i in ids)) if ids else ''))
    state['note_h'] = new

def claude_done(state):
    """One line per Claude chat per day saying what it finished (its last wrap-up), last 14 days. The Inbox uses it to
    suggest tasks he has already done. Reads only what was added to each chat since last time."""
    seen, keep, cut = state.setdefault('cd_seen', {}), state.setdefault('cd', {}), time.time() - 14 * 86400
    for f in glob.glob(os.path.expanduser('~/.claude/projects/*/*.jsonl')):
        try: st = os.stat(f)
        except OSError: continue
        if st.st_mtime < cut or seen.get(f) == st.st_size: continue
        at = seen.get(f, 0) if seen.get(f, 0) < st.st_size else 0
        with open(f, 'rb') as fh:
            fh.seek(at)
            for l in fh:
                if not l.endswith(b'\n'): break   # half written: next time
                at += len(l)
                if b'ccd_turn__wrap_up' not in l or b'"recap"' not in l: continue
                try:
                    j = json.loads(l)
                    for c in j['message']['content']:
                        if c.get('type') == 'tool_use' and c['name'].endswith('wrap_up') and c['input'].get('recap'):
                            keep[os.path.basename(f)[:8] + ' ' + j['timestamp'][:10]] = {'at': j['timestamp'], 'text': str(c['input']['recap'])[:320]}
                except Exception: pass
        seen[f] = at
    day = datetime.datetime.fromtimestamp(cut, datetime.timezone.utc).isoformat()
    state['cd'] = keep = {k: v for k, v in keep.items() if v['at'] >= day}
    rows = sorted(keep.values(), key=lambda r: r['at'], reverse=True)[:400]
    if changed(state, 'cd_h', rows):
        x("INSERT INTO app_settings (key, value) VALUES ('inbox_claude_done', '%s'::jsonb) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value" % esc(json.dumps({'items': rows})))
    return len(rows)

def changed(state, kind, rows):
    """Only write when something changed, so the minute runs cost nothing most of the time."""
    h = hashlib.md5(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()
    if state.get(kind) == h: return False
    state[kind] = h; return True

if __name__ == '__main__':
    try: state = json.load(open(STATE))
    except Exception: state = {}
    status = {}
    try:
        if q("SELECT 1 AS n FROM inbox_mac_actions WHERE done_at IS NULL LIMIT 1"): do_actions(); state.pop('reminder', None); state.pop('note', None)
    except Exception as e: status['actions_error'] = str(e)[:200]
    try: sticky_files()
    except Exception as e: status['sticky_files_error'] = str(e)[:200]
    try: saved_media()
    except Exception as e: status['saved_media_error'] = str(e)[:200]
    try: trello_pics(state)
    except Exception as e: status['trello_pics_error'] = str(e)[:200]
    try: pass
    except Exception as e: status['sticky_files_error'] = str(e)[:200]
    try:
        rems = read_reminders(); status['reminders'] = len(rems)
        if changed(state, 'reminder', rems): sync('reminder', rems, 'list')
    except Exception as e: status['reminders_error'] = str(e)[:200]; state.pop('reminder', None)
    if '--notes' in sys.argv or state_force_notes[0] or time.time() - state.get('notes_at', 0) > 4 * 60:
        try:
            notes = [n for n in osa(NOTES_JS, 300) if n.get('folder') != 'Recently Deleted']; status['notes'] = len(notes)
            sync_notes(state, notes)
            state['notes_at'] = time.time()
        except Exception as e: status['notes_error'] = str(e)[:200]; state.pop('note_h', None)
    if time.time() - state.get('cd_at', 0) > 15 * 60:
        try: status['claude_done'] = claude_done(state); state['cd_at'] = time.time()
        except Exception as e: status['claude_done_error'] = str(e)[:200]
    # "Synced X ago" on the page: refreshed every 15 minutes, or at once when something failed.
    if 'notes' in status or time.time() - state.get('status_at', 0) > 14 * 60 or any(k.endswith('error') for k in status):
        try:
            x("INSERT INTO app_settings (key, value) VALUES ('inbox_mac_last', '%s'::jsonb) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
              % esc(json.dumps(dict(status, at=datetime.datetime.now(datetime.timezone.utc).isoformat()))))
            state['status_at'] = time.time()
        except Exception as e: status['status_error'] = str(e)[:200]
    json.dump(state, open(STATE, 'w'))
    print(json.dumps(status))
