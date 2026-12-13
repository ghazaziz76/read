"""Build the link-preview "bridge" pages for the Business & Talent Management Newsletter.

Each bridge page is a tiny static page that carries the Open Graph / Twitter tags for one
article (so LinkedIn, Facebook and WhatsApp can build a preview) and sends human visitors
straight on to the real page on milleniumrx.biz.

Run:  python build.py            (then publish.bat, or commit and push the docs/ folder)
      python build.py --allow-missing    (only if an article was really removed from the site)
      python build.py --refresh-images   (redraw every preview image instead of keeping the old ones)

Where the articles come from (read-only, no password):
  1. published articles: the public newsletter API on milleniumrx.biz (?action=list, ?action=get&id=)
  2. issues not yet published: article files saved by hand in articles-local/ (config "articles_local";
     git-ignored because those files hold full paid bodies). Empty the folder once they are published.
Nothing on milleniumrx.biz is changed. Re-run it whenever a new article is published or scheduled.

Safety: if the article list cannot be read, or any article that already has a bridge link
(slugs.json) is missing, the build stops BEFORE docs/ is cleared, so a network fault never
deletes pages that publish.bat would then push away. Existing preview images in docs/img are
kept as they are (some were replaced by hand), unless --refresh-images is given.
"""
import csv
import html
import io
import json
import os
import re
import shutil
import sys
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(ROOT, 'config.json'), encoding='utf-8'))
OUT = os.path.join(ROOT, 'docs')
SLUGS_FILE = os.path.join(ROOT, 'slugs.json')   # article id -> slug; keeps links stable across runs
BASE = CONFIG['base_url'].rstrip('/')
SITE = CONFIG['newsletter_site'].rstrip('/')
SITE_NAME = 'Business and Talent Management Newsletter'
IMG_W, IMG_H = 1280, 720


# ---------- data ----------

API = SITE + '/api/newsletter.php'
LOCAL_DIR = os.path.join(ROOT, CONFIG.get('articles_local', 'articles-local'))


class BuildStop(Exception):
    """Raised before anything in docs/ is touched."""


def api_get(params):
    url = API + '?' + urlencode(params)
    req = Request(url, headers={'User-Agent': 'MMR-bridge-build/1.0', 'Accept': 'application/json'})
    with urlopen(req, timeout=30) as r:       # normal certificate checks
        if r.status != 200:
            raise BuildStop(f'{url} answered {r.status}')
        return json.loads(r.read().decode('utf-8'))


def usable(a):
    return isinstance(a, dict) and a.get('status') in ('published', 'scheduled') and a.get('id') and a.get('title')


def fetch_published():
    """Published articles from the public newsletter API (read-only, no password)."""
    try:
        listing = api_get({'action': 'list'})
    except (OSError, ValueError) as ex:      # URLError, HTTPError, timeouts, bad JSON
        raise BuildStop(f'Could not read the article list over HTTPS: {ex}')
    if not isinstance(listing, list) or not listing:
        raise BuildStop('The article list over HTTPS came back empty or in an unexpected shape.')
    articles = []
    for item in listing:
        aid = item.get('id') if isinstance(item, dict) else None
        if not aid:
            continue
        try:
            a = api_get({'action': 'get', 'id': aid})
        except (OSError, ValueError) as ex:
            raise BuildStop(f'Could not read article {aid} over HTTPS: {ex}')
        if isinstance(a, dict) and isinstance(a.get('article'), dict):
            a = a['article']
        if usable(a):
            articles.append(a)
    return articles


def read_local(skip_ids):
    """Article files saved by hand in articles-local/ (issues not yet published), for ids the API did not give."""
    articles = []
    if not os.path.isdir(LOCAL_DIR):
        return articles
    for name in sorted(os.listdir(LOCAL_DIR)):
        if not re.match(r'^\d{8}-.+\.json$', name):
            continue                          # index.json, share_log.json, anything else
        try:
            a = json.load(open(os.path.join(LOCAL_DIR, name), encoding='utf-8-sig'))
        except ValueError as ex:
            raise BuildStop(f'{name} in {LOCAL_DIR} is not valid JSON: {ex}')
        if usable(a) and a['id'] not in skip_ids:
            articles.append(a)
    return articles


def fetch_articles():
    published = fetch_published()
    ids = {a['id'] for a in published}
    local = read_local(ids)
    articles = published + local
    articles.sort(key=lambda a: a.get('publish_date', ''))
    return articles, len(published), len(local)


# ---------- text helpers ----------

def shorten(text, limit=200):
    text = ' '.join((text or '').split())
    if len(text) <= limit:
        return text
    cut = text[:limit - 3]
    if ' ' in cut:
        cut = cut[:cut.rindex(' ')]
    return cut.rstrip(' ,;:–-') + '...'


def make_slug(title, taken):
    words = re.sub(r'[^a-z0-9]+', ' ', title.lower().replace('&', ' and ').replace("'", '').replace('’', '')).split()
    picked = []
    for w in words:
        if picked and (len('-'.join(picked + [w])) > 45 or len(picked) >= 6):
            break
        picked.append(w)
    while len(picked) > 1 and picked[-1] in ('a', 'an', 'and', 'for', 'from', 'how', 'in', 'of', 'on', 'the', 'to', 'vs', 'with'):
        picked.pop()
    slug = '-'.join(picked) or 'article'
    base, n = slug, 2
    while slug in taken:
        slug = f'{base}-{n}'
        n += 1
    return slug


def norm(s):
    return re.sub(r'[^a-z0-9]+', '', s.lower())


# ---------- images ----------

def font(names, size):
    for n in names:
        try:
            return ImageFont.truetype(os.path.join(os.environ.get('WINDIR', 'C:\\Windows'), 'Fonts', n), size)
        except OSError:
            pass
    return ImageFont.load_default()


def wrap(draw, text, fnt, width):
    lines, line = [], ''
    for word in text.split():
        trial = (line + ' ' + word).strip()
        if draw.textlength(trial, font=fnt) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    return lines + [line]


def title_card(title, subtitle=''):
    """A 1280x720 card in the same style as the ready-made frames (used when no frame exists)."""
    img = Image.new('RGB', (IMG_W, IMG_H))
    px = img.load()
    for y in range(IMG_H):
        for x in range(0, IMG_W, 4):
            t = (x / IMG_W + y / IMG_H) / 2
            c = (int(11 + 4 * t), int(18 + 30 * t), int(48 + 30 * t))
            for dx in range(4):
                px[x + dx, y] = c
    d = ImageDraw.Draw(img)
    d.text((80, 66), 'B U S I N E S S   &   T A L E N T   M A N A G E M E N T   N E W S L E T T E R',
           font=font(['segoeuib.ttf', 'arialbd.ttf'], 17), fill=(125, 211, 252))
    size = 72
    while True:
        fnt = font(['seguibl.ttf', 'segoeuib.ttf', 'arialbd.ttf'], size)
        lines = wrap(d, title, fnt, IMG_W - 160)
        if len(lines) <= 4 or size <= 40:
            break
        size -= 6
    y = 112
    for line in lines:
        d.text((80, y), line, font=fnt, fill=(240, 244, 255))
        y += int(size * 1.18)
    if subtitle:
        sf = font(['segoeui.ttf', 'arial.ttf'], 30)
        y += 14
        for line in wrap(d, subtitle, sf, IMG_W - 160)[:3]:
            d.text((80, y), line, font=sf, fill=(203, 213, 225))
            y += 42
    d.rounded_rectangle((80, y + 22, 200, y + 28), radius=3, fill=(251, 191, 36))
    return img


def load_frames():
    """Ready-made title cards, indexed by article title."""
    folder = CONFIG.get('frames_folder', '')
    index = os.path.join(folder, '_List by article title.csv')
    frames = {}
    if os.path.isfile(index):
        rows = list(csv.reader(open(index, encoding='utf-8-sig')))
        for r in rows[1:]:
            if len(r) >= 2 and os.path.isfile(os.path.join(folder, r[1])):
                frames[norm(r[0])] = os.path.join(folder, r[1])
    return frames


KEPT_IMAGES = {}   # slug -> bytes of the image already published in docs/img (filled in main)


def cover_image(a):
    """The article's own cover picture from milleniumrx.biz, cropped to 16:9 (None if it cannot be read)."""
    path = (a.get('cover_image') or '').lstrip('/')
    if not re.match(r'^articles/images/[\w.-]+\.(png|jpe?g|webp)$', path, re.I):
        return None
    try:
        req = Request(f'{SITE}/{path}', headers={'User-Agent': 'MMR-bridge-build/1.0'})
        with urlopen(req, timeout=60) as r:
            img = Image.open(io.BytesIO(r.read()))
            img.load()
    except (OSError, ValueError) as ex:
        print(f'  (cover for {a["id"]} not read: {ex})')
        return None
    w, h = img.size
    if w * IMG_H > h * IMG_W:                 # too wide: trim the sides
        nw = h * IMG_W // IMG_H
        img = img.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    else:                                     # too tall: trim top and bottom
        nh = w * IMG_H // IMG_W
        img = img.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    return img


def write_image(src_img, slug):
    os.makedirs(os.path.join(OUT, 'img'), exist_ok=True)
    if slug in KEPT_IMAGES:                   # keep the published image (may have been replaced by hand)
        open(os.path.join(OUT, 'img', slug + '.jpg'), 'wb').write(KEPT_IMAGES[slug])
        return f'{BASE}/img/{slug}.jpg'
    img = src_img().convert('RGB') if callable(src_img) else src_img.convert('RGB')
    if img.size != (IMG_W, IMG_H):
        img = img.resize((IMG_W, IMG_H), Image.LANCZOS)
    os.makedirs(os.path.join(OUT, 'img'), exist_ok=True)
    img.save(os.path.join(OUT, 'img', slug + '.jpg'), 'JPEG', quality=88, optimize=True)
    return f'{BASE}/img/{slug}.jpg'


# ---------- pages ----------

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="{site_name}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:image" content="{image}">
<meta property="og:image:width" content="{w}">
<meta property="og:image:height" content="{h}">
<meta property="og:url" content="{bridge_url}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{desc}">
<meta name="twitter:image" content="{image}">
<script>
// Send readers straight to the real page. Only utm_* tags are carried over (no personal data);
// utm_source=linkedin is added when the link has none.
(function () {{
  var dest = new URL({dest_js});
  new URLSearchParams(location.search).forEach(function (v, k) {{
    if (/^utm_[a-z]+$/.test(k)) dest.searchParams.set(k, v);
  }});
  if (!dest.searchParams.has('utm_source')) dest.searchParams.set('utm_source', {utm_js});
  location.replace(dest.toString());
}})();
</script>
<meta http-equiv="refresh" content="2; url={dest_utm}">
<style>
body{{margin:0;background:#0b1220;color:#e2e8f0;font-family:Segoe UI,Arial,sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center;text-align:center}}
main{{max-width:36rem;padding:2rem}} h1{{font-size:1.4rem;line-height:1.3}} p{{color:#94a3b8}}
a{{display:inline-block;margin-top:1rem;background:#3b82f6;color:#fff;padding:.7rem 1.4rem;border-radius:8px;text-decoration:none;font-weight:600}}
</style>
</head>
<body>
<main>
<h1>{title}</h1>
<p>{desc}</p>
<a href="{dest_utm}">{link_text}</a>
</main>
</body>
</html>
"""


def write_page(slug, title, desc, image, dest, og_type, link_text):
    utm = CONFIG.get('utm_source', 'linkedin')
    dest_utm = dest + ('&' if '?' in dest else '?') + 'utm_source=' + quote(utm)
    e = lambda s: html.escape(s, quote=True)
    page = PAGE.format(
        title=e(title), desc=e(desc), image=e(image), w=IMG_W, h=IMG_H, og_type=og_type,
        site_name=e(SITE_NAME), bridge_url=e(f'{BASE}/{slug}/' if slug else f'{BASE}/'),
        dest_js=json.dumps(dest).replace('<', '\\u003c'), utm_js=json.dumps(utm),
        dest_utm=e(dest_utm), link_text=e(link_text))
    folder = os.path.join(OUT, slug) if slug else OUT
    os.makedirs(folder, exist_ok=True)
    open(os.path.join(folder, 'index.html'), 'w', encoding='utf-8', newline='\n').write(page)


def main():
    if not BASE.startswith('https://'):
        sys.exit('Set "base_url" in config.json to the bridge site address first.')
    allow_missing = '--allow-missing' in sys.argv
    refresh_images = '--refresh-images' in sys.argv
    slugs = json.load(open(SLUGS_FILE, encoding='utf-8')) if os.path.isfile(SLUGS_FILE) else {}
    try:
        articles, n_web, n_local = fetch_articles()
        missing = sorted(set(slugs) - {a['id'] for a in articles})
        if missing and not allow_missing:
            raise BuildStop(f'{len(missing)} article(s) that already have a bridge link were not found '
                            f'(first: {missing[0]}). Nothing was changed. If they were really removed '
                            f'from the site, run: python build.py --allow-missing')
    except BuildStop as ex:
        sys.exit('STOPPED before touching docs/: ' + str(ex))
    print(f'{n_web} published articles read over HTTPS, {n_local} from {LOCAL_DIR}')
    frames = load_frames()

    img_dir = os.path.join(OUT, 'img')
    if not refresh_images and os.path.isdir(img_dir):
        for name in os.listdir(img_dir):
            if name.endswith('.jpg'):
                KEPT_IMAGES[name[:-4]] = open(os.path.join(img_dir, name), 'rb').read()

    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    open(os.path.join(OUT, '.nojekyll'), 'w').close()

    # Newsletter sign-up page: at /newsletter/ and at the site root.
    n_title = SITE_NAME + ' — Millenium Malaysia Resources'
    n_desc = 'Practical insights on leadership, talent management and organizational growth. Subscribe free to get each new article.'
    n_img = write_image(lambda: title_card('Business & Talent Management Newsletter',
                                           'Practical insights on leadership, talent management and organizational growth'), 'newsletter')
    for slug in ('newsletter', ''):
        write_page(slug, n_title, n_desc, n_img, SITE + '/newsletter.html', 'website', 'Continue to the newsletter')

    rows = [('Newsletter sign-up page', 'live', f'{BASE}/newsletter/', SITE + '/newsletter.html')]
    made_cards, used_covers = [], []
    taken = set(slugs.values()) | {'newsletter', 'img'}
    for a in articles:
        aid, title = a['id'], a['title'].strip()
        if aid not in slugs:
            slugs[aid] = make_slug(title, taken)
            taken.add(slugs[aid])
        slug = slugs[aid]
        desc = shorten(a.get('teaser') or a.get('excerpt') or '')
        frame = frames.get(norm(title))
        cover = None
        if not frame and slug not in KEPT_IMAGES:
            cover = cover_image(a)
        if frame:
            image = write_image(lambda: Image.open(frame), slug)
        elif cover is not None:
            image = write_image(cover, slug)
            used_covers.append(title)
        else:
            if slug not in KEPT_IMAGES:
                made_cards.append(title)
            image = write_image(lambda: title_card(title), slug)
        dest = f'{SITE}/article.html?id={quote(aid)}'
        write_page(slug, title, desc, image, dest, 'article', 'Continue to the article')
        rows.append((title, a['status'], f'{BASE}/{slug}/', dest))

    json.dump(slugs, open(SLUGS_FILE, 'w', encoding='utf-8'), indent=2, ensure_ascii=False)

    csv_path = CONFIG.get('links_csv', '')
    if csv_path:
        os.makedirs(os.path.dirname(csv_path), exist_ok=True)
        with open(csv_path, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['Article title', 'Status', 'Bridge link (share this)', 'Goes to'])
            w.writerows(rows)

    print(f'{len(articles)} article pages + newsletter page written to {OUT}')
    if used_covers:
        print("No ready-made frame, so the article's own cover picture was used for:")
        for t in used_covers:
            print('  -', t)
    if made_cards:
        print('No ready-made frame, so a title card was generated for:')
        for t in made_cards:
            print('  -', t)
    if csv_path:
        print('Links list:', csv_path)


if __name__ == '__main__':
    main()
