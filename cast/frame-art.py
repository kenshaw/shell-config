#!/usr/bin/env python3
"""Manage the art on a Samsung Frame tv: fetch public-domain classics, upload.

usage: frame-art.py [-t IP] COMMAND ...

  search SRC QUERY [-n N] [--any] [--open-only]
                                    search a museum (SRC: met, cleveland, commons) for
                                    works with a downloadable image; paintings
                                    only unless --any, and only public-domain /
                                    CC0 works with --open-only
  add SPEC [--fit F] [--focus X] [--matte M] [--show] [--dry-run]
                                    fetch, make an exactly 3840x2160 jpeg
                                    without distorting it, and upload. SPEC is
                                    met:ID, cleveland:ID, commons:File:NAME, a
                                    local image file, or an http(s) image url.
                                    --fit: blur (default) shows the whole
                                    picture and fills the rest of the screen
                                    with a blurred, enlarged copy of it; crop
                                    smart-crops to the most detailed 16:9
                                    window; auto crops only when that keeps
                                    75% of the picture; contain uses black.
                                    --focus 0-1 moves the crop window; --matte
                                    defaults to none; --caption burns the title and
                                    artist into the picture (the tv shows
                                    no file metadata, only the upload date, which
                                    is set to the painting's year)
  list                              what the tv holds (with titles we know)
  show ID                           display an artwork now
  delete ID...                      delete your uploads
  matte ID MATTE [--portrait M]     change an artwork's matte
  mattes                            list matte types and colours
  rotate [--minutes N] [--ordered] [--once] [--return-after MIN]
                                    change the painting every N minutes (default 5)
                                    from this machine; the tv's own slideshow does
                                    not advance on this Frame. Pauses while the tv
                                    is not in art mode; --return-after puts the tv
                                    back after MIN minutes away (not while casting).
                                    Run it under systemd-run
  slideshow on [--minutes N] [--ordered] | off
                                    rotate through your uploads in art mode; the
                                    frame only accepts a few intervals (3, 15 and 60
                                    minutes work; 5 is refused)

The tv is found by IP (-t, or $FRAME_TV_IP) or by name over mDNS ($FRAME_TV_NAME,
default "Office CTO"). It uses the tv's local api through the samsungtvws venv
and the pairing token from cast-tv.py (see notes/arch.md). Images are resized with
ffmpeg. Whatever image a museum api offers can be added; each work's rights
status is shown in search results and recorded in the index, and the museums
mostly only expose images for works they have opened up anyway. For urls and
files, the licence is your call.

Downloads are cached in ~/.cache/frame-art; titles and sources of what was
uploaded are kept in ~/.local/share/frame-art/index.json.
"""
import argparse
import contextlib
import hashlib
import html
import json
import os
import random
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings

# the tv's certificate is self-signed and the library warns about it on every connection
warnings.filterwarnings("ignore", message="Unverified HTTPS request")

# the library lives in a venv: re-run under it when it is not importable here
try:
    from samsungtvws import SamsungTVWS
except ImportError:
    venv = os.path.expanduser("~/.local/share/cast/venv")
    venv_python = os.path.join(venv, "bin", "python")
    # the venv's python is a symlink to the system one, so compare prefixes
    if os.path.exists(venv_python) and os.path.abspath(sys.prefix) != venv:
        os.execv(venv_python, [venv_python] + sys.argv)
    sys.exit("error: samsungtvws is not installed (see notes/arch.md)")

TV_CLIENT_NAME = "Claude Code"  # must match the name cast-tv.py paired with
XDG_CONFIG = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
XDG_CACHE = os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))
XDG_DATA = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
TOKEN = os.path.join(XDG_CONFIG, "cast", "samsung-token")
CACHE = os.path.join(XDG_CACHE, "frame-art")
INDEX = os.path.join(XDG_DATA, "frame-art", "index.json")
UA = "frame-art/1.0 (personal wall art script)"
MAX_W, MAX_H = 3840, 2160
MY_PICTURES = "MY-C0002"


def die(msg, code=1):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


# --- http ----------------------------------------------------------------------


def get_json(url, **params):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except Exception as e:
        die(f"{url.split('?')[0]}: {e}")


def download(url, dest, fatal=True):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    err = None
    for wait in (0, 5, 20):  # museums rate-limit: back off on 429 / 5xx
        time.sleep(wait)
        try:
            with urllib.request.urlopen(req, timeout=120) as r, open(dest + ".part", "wb") as f:
                shutil.copyfileobj(r, f)
            os.replace(dest + ".part", dest)
            return True
        except urllib.error.HTTPError as e:
            err = e
            if e.code not in (429, 500, 502, 503, 504):
                break
        except Exception as e:
            err = e
    if fatal:
        die(f"download {url.split('?')[0]}: {err}")
    return False


# --- museums -------------------------------------------------------------------
# each returns dicts: id, title, artist, date, image (url), page, license


def met_work(o):
    return {
        "source": "met",
        "id": str(o["objectID"]),
        "title": o.get("title") or "untitled",
        "artist": o.get("artistDisplayName") or "unknown",
        "date": o.get("objectDate") or "",
        "image": o.get("primaryImage") or "",
        "page": o.get("objectURL") or "",
        "license": "public domain (Met Open Access)" if o.get("isPublicDomain") else "not public domain",
        "open": bool(o.get("isPublicDomain")),
        "ok": bool(o.get("primaryImage")),
    }


def met_get(oid):
    o = get_json(f"https://collectionapi.metmuseum.org/public/collection/v1/objects/{oid}")
    if not o.get("objectID"):
        die(f"met: no object {oid}")
    return met_work(o)


def met_search(query, n, kind_any, open_only):
    params = {"q": query, "hasImages": "true", "limit": 80}
    if not kind_any:
        params["medium"] = "Paintings"
    ids = get_json("https://collectionapi.metmuseum.org/public/collection/v1.1/search", **params).get("objectIDs") or []
    out = []
    for oid in ids[: n * 6]:  # some hits have no downloadable image: look at more than n
        w = met_get(oid)
        if w["ok"] and (w["open"] or not open_only):
            out.append(w)
        if len(out) >= n:
            break
    return out


def cleveland_work(a):
    images = a.get("images") or {}
    img = (images.get("print") or images.get("web") or {}).get("url") or ""
    creators = a.get("creators") or [{}]
    return {
        "source": "cleveland",
        "id": str(a["id"]),
        "title": a.get("title") or "untitled",
        "artist": (creators[0].get("description") or "unknown").split("(")[0].strip(),
        "date": a.get("creation_date") or "",
        "image": img,
        "page": a.get("url") or "",
        "license": a.get("share_license_status") or "unknown",
        "open": a.get("share_license_status") == "CC0",
        "ok": bool(img),
    }


def cleveland_get(aid):
    d = get_json(f"https://openaccess-api.clevelandart.org/api/artworks/{aid}")
    if not d.get("data"):
        die(f"cleveland: no artwork {aid}")
    return cleveland_work(d["data"])


def cleveland_search(query, n, kind_any, open_only):
    params = {"q": query, "has_image": 1, "limit": n * 3}
    if open_only:
        params["cc0"] = 1
    if not kind_any:
        params["type"] = "Painting"
    data = get_json("https://openaccess-api.clevelandart.org/api/artworks/", **params).get("data") or []
    return [w for w in map(cleveland_work, data) if w["ok"]][:n]


COMMONS_API = "https://commons.wikimedia.org/w/api.php"


def strip_html(s):
    # commons metadata carries hidden machine-readable spans (wikidata labels)
    s = re.sub(r"<(\w+)[^>]*display:\s*none[^>]*>.*?</\1>", "", s or "", flags=re.S)
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()


def commons_work(page):
    ii = (page.get("imageinfo") or [{}])[0]
    em = ii.get("extmetadata") or {}

    def meta(k):
        return strip_html((em.get(k) or {}).get("value", ""))

    lic = meta("LicenseShortName") or "unknown"
    title = page.get("title", "")
    name = meta("ObjectName")
    if not name or re.match(r"^[A-Z][A-Za-z -]{1,20}:\s", name):
        # empty, or a "Dutch:  Sterrennacht ..." multilingual blob: use the file name
        name = title.removeprefix("File:").rsplit(".", 1)[0]
    return {
        "source": "commons",
        "id": title,
        "title": name,
        "artist": meta("Artist") or "unknown",
        "date": meta("DateTimeOriginal")[:40],
        # a 3840px-wide render: originals can be hundreds of megabytes
        "image": ii.get("thumburl") or ii.get("url") or "",
        "page": ii.get("descriptionurl") or "",
        "license": lic,
        "open": any(k in lic.lower() for k in ("public domain", "cc0", "pd")),
        "ok": bool(ii.get("thumburl") or ii.get("url")),
        "width": ii.get("width", 0),
    }


def commons_query(**params):
    base = dict(action="query", format="json", prop="imageinfo", iiprop="url|size|extmetadata", iiurlwidth=MAX_W)
    return get_json(COMMONS_API, **{**base, **params}).get("query", {}).get("pages", {})


def commons_get(title):
    if not title.lower().startswith("file:"):
        title = "File:" + title
    pages = commons_query(titles=title)
    page = next(iter(pages.values()), {})
    if "imageinfo" not in page:
        die(f"commons: no file {title!r}")
    return commons_work(page)


def commons_search(query, n, kind_any, open_only):
    found = get_json(COMMONS_API, action="query", format="json", list="search", srnamespace=6,
                     srsearch=f"{query} filetype:bitmap", srlimit=n * 3)
    titles = [r["title"] for r in found.get("query", {}).get("search", [])]
    if not titles:
        return []
    pages = commons_query(titles="|".join(titles))
    works = [commons_work(p) for p in pages.values() if "imageinfo" in p]
    works = [w for w in works if w["ok"] and w["width"] >= 1920 and (w["open"] or not open_only)]
    order = {t: i for i, t in enumerate(titles)}
    works.sort(key=lambda w: order.get(w["id"], 99))
    return works[:n]


SOURCES = {
    "met": (met_get, met_search),
    "cleveland": (cleveland_get, cleveland_search),
    "commons": (commons_get, commons_search),
}


# --- images --------------------------------------------------------------------


TARGET = MAX_W / MAX_H  # 16:9


def probe_size(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
        capture_output=True,
        text=True,
    ).stdout.strip()
    try:
        w, h = (int(v) for v in out.split("x"))
    except ValueError:
        die(f"cannot read the size of {path}")
    return w, h


def saliency_offset(src, w, h, pre=""):
    """Where, 0..1, along the axis that has to be cropped, the best 16:9 window sits.

    Looks at a small greyscale copy and scores each candidate window by its edge
    energy (detail: brushwork, figures, horizon lines), with a mild pull towards
    the centre so flat or noisy images fall back to a centred crop.
    """
    long_side = 480
    sw, sh = max(16, int(long_side * w / max(w, h))), max(16, int(long_side * h / max(w, h)))
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", src, "-vf", f"{pre}scale={sw}:{sh}:flags=area,format=gray",
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True,
    ).stdout
    if len(raw) != sw * sh:
        return 0.5
    wide = w / h > TARGET
    axis = sw if wide else sh
    energy = [0] * axis
    for y in range(sh - 1):
        row, below = y * sw, (y + 1) * sw
        for x in range(sw - 1):
            p = raw[row + x]
            g = abs(raw[row + x + 1] - p) + abs(raw[below + x] - p)
            energy[x if wide else y] += g
    window = int(sh * TARGET) if wide else int(sw / TARGET)
    if axis <= window:
        return 0.5
    prefix = [0]
    for e in energy:
        prefix.append(prefix[-1] + e)
    best, best_score = 0, -1.0
    for x0 in range(axis - window + 1):
        d = (x0 + window / 2 - axis / 2) / (axis / 2)
        score = (prefix[x0 + window] - prefix[x0]) * (1 - 0.25 * d * d)
        if score > best_score:
            best, best_score = x0, score
    return best / (axis - window)


def frame_box(src):
    """The painting's rectangle (x, y, w, h) inside a scan that shows its frame, or None.

    Museum photographs often include the black mount, the gilt frame or the canvas
    edge, which look inconsistent on the wall. This reads the average brightness of
    each line of a small greyscale copy, from every edge inwards: a run of near-black
    lines is a mount, and the sharpest brightness step within the first few percent is
    the frame meeting the paint. A frame is only believed when at least three of the
    four sides show one (a dark sky or a dark foreground alone does not), and the
    trim is padded a little so no sliver of frame is left. Returns None for a
    picture that has no frame.
    """
    w, h = probe_size(src)
    long_side = 1000
    sw, sh = max(16, round(long_side * w / max(w, h))), max(16, round(long_side * h / max(w, h)))
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", src, "-vf", f"scale={sw}:{sh}:flags=area,format=gray",
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True,
    ).stdout
    if len(raw) != sw * sh:
        return None
    x0, x1, y0, y1 = int(sw * .15), int(sw * .85), int(sh * .15), int(sh * .85)  # the middle 70%: corners do not count
    rows = [sum(raw[y * sw + x0:y * sw + x1]) / (x1 - x0) for y in range(sh)]
    cols = [sum(raw[y0 * sw + x:y1 * sw + x:sw]) / (y1 - y0) for x in range(sw)]

    def side(m):
        """(black lines, step position or 0) at the start of the profile m."""
        n = len(m)
        reach = int(n * 0.12)
        k = 0
        while k < reach and m[k] < 30:
            k += 1
        black = k if k >= max(3, n * 0.004) else 0
        best, at = 0.0, 0
        for j in range(max(black, 2), min(reach, black + int(n * 0.05) + 4)):
            before, after = m[max(0, j - 3):j], m[j:j + 3]
            s = abs(sum(after) / len(after) - sum(before) / len(before))
            if s > best:
                best, at = s, j
        return black, (at if best >= 28 else 0)

    found = [side(m) for m in (rows, rows[::-1], cols, cols[::-1])]
    trims = [max(b, s) for b, s in found]
    solid = sum(1 for t in trims if t >= 3)
    if solid < 3 and sum(1 for b, _ in found if b) < 3:
        return None
    floor = min(t for t in trims if t >= 3)  # a side with no sign of a frame gets the smallest trim
    fracs = []
    for t, n in zip(trims, (sh, sh, sw, sw)):
        t = t if t >= 3 else floor
        fracs.append(min(0.2, (t + 2 + n * 0.002) / n))  # + padding
    top, bottom, left, right = (round(f * d) for f, d in zip(fracs, (h, h, w, w)))
    return left, top, w - left - right, h - top - bottom


def caption_filter(lines):
    """A frosted vignette in the bottom-right corner carrying a one-line caption.

    The picture behind the text is blurred and gently darkened through a mask that
    fades out radially from the corner, so there is no box or edge: just a soft pool
    of shade. The tv ignores metadata in image files (it shows only the date sent
    with the upload), so a caption has to be part of the picture. The text goes
    through a file, which avoids escaping colons, quotes and percent signs.
    """
    font = subprocess.run(["fc-match", "-f", "%{file}", "Noto Serif"], capture_output=True, text=True).stdout.strip()
    if not font or not os.path.exists(font):
        print("warning: no serif font found; skipping the caption", file=sys.stderr)
        return ""
    os.makedirs(CACHE, exist_ok=True)
    text = " \u2014 ".join(lines)
    text = text if len(text) <= 100 else text[:97] + "..."
    fd, path = tempfile.mkstemp(dir=CACHE, suffix=".txt")
    with os.fdopen(fd, "w") as f:
        f.write(text)

    rw, rh = 1800, 260  # the corner region that gets the vignette
    # distance from the bottom-right corner of the region, 0 at the corner, 1 at the edge
    mask = f"255*pow(max(0,1-hypot((X-{rw})/{rw},(Y-{rh})/{rh})),1.15)"
    graph = (
        ",split=3[o][p][q];"
        f"[p]crop={rw}:{rh}:iw-{rw}:ih-{rh},boxblur=44:6,eq=brightness=-0.27:saturation=0.85[bl];"
        f"[q]crop={rw}:{rh}:iw-{rw}:ih-{rh},format=gray,geq=lum='{mask}'[m];"
        f"[bl][m]alphamerge[bm];[o][bm]overlay=W-{rw}:H-{rh}[v];"
    )
    draw = (f"[v]drawtext=fontfile='{font}':textfile='{path}':fontcolor=white@0.9:fontsize=34:"
            "x=w-text_w-88:y=h-th-30:shadowcolor=black@0.6:shadowx=1:shadowy=2")
    return graph + draw


def scrub_jpeg(path):
    """Strip every metadata segment from a jpeg: EXIF, XMP, IPTC, Photoshop, comments.

    Only what decoding needs stays: the JFIF header and the ICC colour profile (it
    is colour management, not metadata, and dropping it would shift the colours of
    wide-gamut scans). The tv ignores file metadata anyway (it shows only the date
    sent with the upload), but nothing from a museum scan should travel along.
    """
    with open(path, "rb") as f:
        d = f.read()
    if d[:2] != b"\xff\xd8":
        return 0
    out, i, dropped = [d[:2]], 2, 0
    while i + 4 <= len(d) and d[i] == 0xFF:
        m = d[i + 1]
        if m == 0xDA:  # start of scan: the image data follows, copy the rest as is
            break
        (ln,) = struct.unpack(">H", d[i + 2:i + 4])
        seg = d[i:i + 2 + ln]
        body = d[i + 4:i + 2 + ln]
        keep = not (m == 0xFE or 0xE1 <= m <= 0xEF)  # comments and APP1..APP15 go
        if m == 0xE2 and body.startswith(b"ICC_PROFILE"):
            keep = True
        if keep:
            out.append(seg)
        else:
            dropped += 1
        i += 2 + ln
    out.append(d[i:])
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(b"".join(out))
    os.replace(tmp, path)
    return dropped


def fit_jpeg(src, dest, fit="auto", focus=None, caption=None, trim=True):
    """Make an exactly 3840x2160 jpeg from src without distorting it.

    crop     scale to cover the screen and cut the overflow, keeping the most
             detailed 16:9 window (or the one at --focus 0..1)
    blur     scale to fit whole and fill the rest with a blurred, enlarged copy
    contain  scale to fit whole on black
    auto     crop when that loses at most ~25% of the picture, else blur
    A frame, mount or canvas edge in the scan is cut off first (see frame_box).
    Returns (size, description).
    """
    if not shutil.which("ffmpeg"):
        die("ffmpeg is required to resize images", 127)
    w, h = probe_size(src)
    pre, trimmed = "", ""
    box = frame_box(src) if trim else None
    if box:
        bx, by, bw, bh = box
        pre = f"crop={bw}:{bh}:{bx}:{by},"
        trimmed = f"frame trimmed ({100 * (1 - bw * bh / (w * h)):.1f}% of the scan); "
        w, h = bw, bh
    aspect = w / h
    if fit == "auto":
        kept = min(aspect, TARGET) / max(aspect, TARGET)  # share of the picture a crop keeps
        fit = "crop" if kept >= 0.75 else "blur"
    W, H = MAX_W, MAX_H
    if fit == "crop":
        off = focus if focus is not None else saliency_offset(src, w, h, pre)
        fx, fy = (off, 0.5) if aspect >= TARGET else (0.5, off)
        kept = min(aspect, TARGET) / max(aspect, TARGET)
        vf = (f"{pre}scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
              f"crop={W}:{H}:(iw-{W})*{fx:.4f}:(ih-{H})*{fy:.4f}")
        note = f"cropped, keeping {kept:.0%} of the picture (window at {off:.0%})"
    elif fit == "blur":
        vf = (f"{pre}split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=60:6[bg];"
              f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
        note = "whole picture, blurred fill at the sides" if aspect < TARGET else "whole picture, blurred fill above and below"
    elif fit == "contain":
        vf = f"{pre}scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black"
        note = "whole picture on black"
    else:
        die(f"unknown fit {fit!r} (auto, crop, blur, contain)", 2)
    note = trimmed + note
    if caption:
        extra = caption_filter(caption)
        if extra:
            vf += extra
            note += "; captioned"
    r = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vf", vf, "-q:v", "2", "-frames:v", "1", dest],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        die(f"ffmpeg could not process {src}: {r.stderr.strip()[:200]}")
    scrub_jpeg(dest)
    size = "x".join(str(v) for v in probe_size(dest))
    return size, note


def cached_orig(src, wid):
    """The already downloaded original of a museum work, or None."""
    base = urllib.parse.quote(f"{src}-{wid}", safe="")[:120] + "."
    folder = os.path.join(CACHE, "orig")
    try:
        name = next((f for f in sorted(os.listdir(folder)) if f.startswith(base)), None)
    except OSError:
        return None
    return os.path.join(folder, name) if name else None


def resolve(spec, known=None):
    """Turn a spec into (work dict, cached original path).

    known: the work's details from the index; with it, a work whose original is
    already cached needs no call to the museum's api.
    """
    os.makedirs(os.path.join(CACHE, "orig"), exist_ok=True)
    if ":" in spec and spec.split(":", 1)[0] in SOURCES:
        src, wid = spec.split(":", 1)
        if known and cached_orig(src, wid):
            return dict(known, source=src, id=wid, ok=True), cached_orig(src, wid)
        w = SOURCES[src][0](wid)
        if not w["ok"]:
            die(f"{spec} has no downloadable image in the museum's api")
        ext = os.path.splitext(urllib.parse.urlparse(w["image"]).path)[1] or ".jpg"
        orig = os.path.join(CACHE, "orig", urllib.parse.quote(f"{src}-{wid}", safe="")[:120] + ext)
        if not os.path.exists(orig):
            print(f"downloading {w['title']} ...", file=sys.stderr)
            candidates = [w["image"]]
            if src == "commons":
                # very large scans only render at the standard widths: fall back
                plain = w["image"].split("?")[0].replace("//thumb.wikimedia.org/", "//upload.wikimedia.org/")
                candidates += [re.sub(r"/\d+px-", f"/{px}px-", plain) for px in (1920,)]
            if not any(download(u, orig, fatal=False) for u in candidates):
                die(f"could not download an image for {spec}")
        return w, orig
    if spec.startswith(("http://", "https://")):
        name = os.path.basename(urllib.parse.urlparse(spec).path) or "image"
        orig = os.path.join(CACHE, "orig", "url-" + urllib.parse.quote(name, safe=""))
        if not os.path.exists(orig):
            print(f"downloading {spec} ...", file=sys.stderr)
            download(spec, orig)
        title = os.path.splitext(urllib.parse.unquote(name))[0]
        return {"source": "url", "id": spec, "title": title, "artist": "", "date": "", "page": spec, "license": "unchecked"}, orig
    if os.path.isfile(spec):
        title = os.path.splitext(os.path.basename(spec))[0]
        return {"source": "file", "id": os.path.abspath(spec), "title": title, "artist": "", "date": "", "page": "", "license": "unchecked"}, spec
    die(f"don't know how to read {spec!r}: use met:ID, cleveland:ID, a file or a url")


# --- tv ------------------------------------------------------------------------


def find_tv(args):
    ip = args.tv or os.environ.get("FRAME_TV_IP")
    if ip:
        return ip
    name = os.environ.get("FRAME_TV_NAME", "Office CTO")
    if shutil.which("avahi-browse"):
        out = subprocess.run(
            ["timeout", "15", "avahi-browse", "-rtp", "_googlecast._tcp"],
            capture_output=True,
            text=True,
        ).stdout
        for line in out.splitlines():
            f = line.split(";")
            if f[0] == "=" and f[2] == "IPv4" and f'"fn={name}"' in line:
                return f[7]
    die(f"could not find {name!r} over mDNS; pass -t IP or set FRAME_TV_IP")


def art_api(args):
    if not os.path.exists(TOKEN):
        die(f"not paired: no {TOKEN} (run cast-tv.py IP status and accept the prompt on the tv)")
    ip = find_tv(args)
    os.makedirs(os.path.dirname(TOKEN), mode=0o700, exist_ok=True)
    tv = SamsungTVWS(host=ip, port=8002, name=TV_CLIENT_NAME, token_file=TOKEN, timeout=30)
    art = tv.art()
    try:
        if not art.supported():
            die("this tv does not support the art api")
    except Exception as e:
        die(f"cannot reach the tv at {ip}: {e}", 3)
    return art


def load_index():
    try:
        with open(INDEX) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_index(index):
    os.makedirs(os.path.dirname(INDEX), exist_ok=True)
    with open(INDEX, "w") as f:
        json.dump(index, f, indent=2, sort_keys=True)


# --- commands ------------------------------------------------------------------


def cmd_search(args):
    if args.source not in SOURCES:
        die(f"unknown source {args.source!r} (met, cleveland)", 2)
    works = SOURCES[args.source][1](args.query, args.n, args.any, args.open_only)
    if not works:
        print("nothing found with a downloadable image")
        return
    for w in works:
        print(f"{w['source']}:{w['id']:<8} {w['title'][:56]} — {w['artist'][:28]}, {w['date']}  [{w['license']}]")


def add_one(args, art, spec, meta=None, known=None):
    """Fetch, fit and (unless dry-run) upload one work. Returns its content id or None.

    meta overrides the museum's title / artist / date (the api's are not always right:
    commons dates are often the scan's date, not the painting's).
    """
    work, orig = resolve(spec, known)
    work.update({k: v for k, v in (meta or {}).items() if v})
    os.makedirs(os.path.join(CACHE, "jpg"), exist_ok=True)
    key = "".join(c if c.isalnum() else "_" for c in f"{work['source']}-{work['id']}")[-80:]
    key += f"-{args.fit}-{'auto' if args.focus is None else args.focus}"
    key += "-s1t1"  # scrubbed jpegs (see scrub_jpeg), frames trimmed (see frame_box)
    caption = None
    if args.caption:
        title = work["title"] if len(work["title"]) <= 70 else work["title"][:67] + "..."
        # the tv already displays the painting's year as the image date, so the
        # caption leaves it out unless asked (--caption-date)
        parts = [work["artist"] if work["artist"] != "unknown" else ""]
        if getattr(args, "caption_date", False):
            parts.append(work["date"])
        who = ", ".join(x for x in parts if x)
        caption = [title] + ([who[:90]] if who else [])
        key += "-cap-" + hashlib.md5("|".join(caption).encode()).hexdigest()[:8]  # new text, new render
    jpg = os.path.join(CACHE, "jpg", key + ".jpg")
    size, note = fit_jpeg(orig, jpg, args.fit, args.focus, caption)
    print(f"{work['title']} — {work['artist']} {work['date']}".strip(" —"), f"[{size}, {os.path.getsize(jpg) // 1024} KB]")
    print(f"fit: {note}")
    if args.dry_run:
        print(f"dry run: not uploaded ({jpg})")
        return None
    # the tv displays an image's date (d/m/yyyy), taken from the upload request and
    # not from the file; give it the painting's year instead of today
    year = re.search(r"(?<!\d)(1[0-9]{3})(?!\d)", work.get("date", ""))  # also decades: "late 1720s"
    cid = art.upload(jpg, matte=args.matte, portrait_matte=args.portrait_matte, file_type="jpg",
                     date=f"{year.group(1)}:01:01 00:00:00" if year else None)
    index = load_index()
    index[cid] = {k: work.get(k, "") for k in ("title", "artist", "date", "source", "id", "page", "license")}
    index[cid]["added"] = time.strftime("%Y-%m-%d")
    save_index(index)
    print(f"uploaded as {cid}")
    return cid


def cmd_add(args):
    art = None if args.dry_run else art_api(args)
    cid = add_one(args, art, args.spec, {"title": args.title, "artist": args.artist, "date": args.date})
    if cid and args.show:
        art.select_image(cid, show=True)
        print("showing it")


@contextlib.contextmanager
def deadline(seconds):
    """Raise TimeoutError if the block takes too long (the tv can go silent mid-upload)."""
    def fire(signum, frame):
        raise TimeoutError(f"no answer from the tv after {seconds}s")

    old = signal.signal(signal.SIGALRM, fire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def cmd_batch(args):
    """Add every spec in a file (one per line, # comments); resumable."""
    specs = []  # (spec, overrides)
    with open(args.file) as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            parts = [x.strip() for x in line.split("|")] + ["", "", ""]
            specs.append((parts[0], {"title": parts[1], "artist": parts[2], "date": parts[3]}))
    done = {(v.get("source"), v.get("id")) for v in load_index().values()}
    art = None if args.dry_run else art_api(args)
    added = skipped = failed = streak = uploads_on_conn = 0
    for n, (spec, meta) in enumerate(specs, 1):
        src, _, wid = spec.partition(":")
        if (src, wid) in done:
            skipped += 1
            continue
        print(f"[{n}/{len(specs)}] {spec}", flush=True)
        try:
            # the tv drops the art websocket after a while ("Invalid close opcode 1005",
            # "Broken pipe"): reconnect every 12 uploads, and once more on any failure
            if art is not None and uploads_on_conn >= 12:
                art, uploads_on_conn = art_api(args), 0
            try:
                with deadline(180):
                    add_one(args, art, spec, meta)
            except (Exception, SystemExit):
                if art is None:
                    raise
                print("  reconnecting to the tv and retrying", flush=True)
                art, uploads_on_conn = art_api(args), 0
                with deadline(180):
                    add_one(args, art, spec, meta)
            uploads_on_conn += 1
            added += 1
            streak = 0
        except (Exception, SystemExit) as e:  # die() exits; keep going
            failed += 1
            streak += 1
            print(f"  failed: {e}", file=sys.stderr, flush=True)
            if streak >= 3:
                print("three failures in a row (is the tv full or unreachable?): stopping", file=sys.stderr)
                break
        time.sleep(args.delay)
    print(f"done: {added} added, {skipped} already there, {failed} failed")
    return 1 if failed else 0


def cmd_list(args):
    art = art_api(args)
    index = load_index()
    try:
        current = art.get_current().get("content_id")
    except Exception:
        current = None
    items = art.available()
    for i in items:
        cid = i.get("content_id", "?")
        meta = index.get(cid, {})
        label = f"{meta['title']} — {meta['artist']}".strip(" —") if meta else "(not added by this script)"
        mark = "*" if cid == current else " "
        print(f"{mark} {cid:<14} {i.get('matte_id', ''):<18} {label}")
    print(f"{len(items)} item(s); * = on screen")


def cmd_show(args):
    art_api(args).select_image(args.id, show=True)
    print("showing", args.id)


def cmd_delete(args):
    index = load_index()
    for cid in args.ids:
        if not (cid.startswith("MY_") or cid in index):
            die(f"{cid} is not one of your uploads; refusing to delete it")
    art = art_api(args)
    art.delete_list(args.ids)
    for cid in args.ids:
        index.pop(cid, None)
    save_index(index)
    print("deleted", *args.ids)


def cmd_retrim(args):
    """Rebuild every uploaded work whose scan shows a frame or mount, without it.

    The new picture is uploaded before the old one is deleted, so the tv never loses
    art; the title, artist and year come from the index, and the caption is burned in
    again. Works whose scans have no frame are left alone.
    """
    index = load_index()
    todo = []
    for cid, m in sorted(index.items()):
        if m.get("source") not in SOURCES:
            continue
        try:
            work, orig = resolve(f"{m['source']}:{m['id']}", m)
            box = frame_box(orig)
        except (Exception, SystemExit) as e:
            print(f"{cid} {m.get('title', '')[:40]}: skipped ({e})", file=sys.stderr)
            continue
        w, h = probe_size(orig)
        if box:
            print(f"{cid} {m['title'][:44]:44} {100 * (1 - box[2] * box[3] / (w * h)):4.1f}% trimmed")
            todo.append((cid, m))
    print(f"{len(todo)} of {len(index)} works show a frame")
    if args.dry_run or not todo:
        return 0
    ns = argparse.Namespace(fit="blur", focus=None, caption=True, caption_date=False, matte="none",
                            portrait_matte="none", dry_run=False)
    art, on_conn, failed = art_api(args), 0, 0
    for n, (cid, m) in enumerate(todo, 1):
        print(f"[{n}/{len(todo)}] {cid} {m['title']}", flush=True)
        meta = {k: m.get(k, "") for k in ("title", "artist", "date")}
        try:
            if on_conn >= 12:
                art, on_conn = art_api(args), 0
            try:
                with deadline(180):
                    new = add_one(ns, art, f"{m['source']}:{m['id']}", meta, m)
            except (Exception, SystemExit):
                print("  reconnecting to the tv and retrying", flush=True)
                art, on_conn = art_api(args), 0
                with deadline(180):
                    new = add_one(ns, art, f"{m['source']}:{m['id']}", meta, m)
            on_conn += 1
            with deadline(60):
                art.delete_list([cid])
            index = load_index()
            index.pop(cid, None)
            save_index(index)
            print(f"  replaced {cid} with {new}", flush=True)
        except (Exception, SystemExit) as e:
            failed += 1
            print(f"  failed (old picture kept): {e}", file=sys.stderr, flush=True)
        time.sleep(args.delay)
    print(f"done: {len(todo) - failed} replaced, {failed} failed")
    return 1 if failed else 0


def cmd_matte(args):
    art_api(args).change_matte(args.id, args.matte, args.portrait or args.matte)
    print(f"{args.id}: matte {args.matte}")


def cmd_mattes(args):
    m = art_api(args).get_matte_list()
    types, colors = (m if isinstance(m, tuple) else (m, []))
    print("types: ", " ".join(t.get("matte_type", "?") for t in (types.get("matte_types") if isinstance(types, dict) else types)))
    if colors:
        c = colors.get("matte_colors") if isinstance(colors, dict) else colors
        print("colors:", " ".join(x.get("color", "?") for x in c))
    print("a matte id is type_color, e.g. shadowbox_polar, modern_black, or none")


def cmd_rotate(args):
    """Show your uploads one after another, from this machine.

    The tv's own slideshow does not advance on this Frame, so pick the next painting
    here every --minutes (any value, unlike the tv's 3/15/60). Shuffled, with no repeat
    until every painting has been shown; --ordered goes in upload order. A tick is
    skipped while the tv is not in art mode (someone is watching, or casting) unless it has
    been away longer than --return-after minutes (and nothing is casting), and a
    tick that fails is retried at the next one, so it is safe to leave running.
    """
    index = load_index()
    deck, last = [], None
    away_since = None  # when the tv was first seen out of art mode

    def say(msg):
        print(time.strftime("%H:%M:%S"), msg, flush=True)

    say(f"rotating every {args.minutes:g} min ({'in order' if args.ordered else 'shuffled'}); ctrl-c to stop")
    while True:
        try:
            with deadline(90):
                art = art_api(args)
                if str(art.get_artmode()).lower() != "on":
                    away_since = away_since or time.time()
                    gone = (time.time() - away_since) / 60
                    casting = subprocess.run(["pgrep", "-f", "[c]ast-serve.py"], capture_output=True).returncode == 0
                    if args.return_after and gone >= args.return_after and not casting:
                        art.set_artmode(True)
                        away_since = None
                        say(f"tv was out of art mode for {gone:.0f} min: put it back")
                    else:
                        say(f"tv is not in art mode ({gone:.0f} min): skipping this one")
                else:
                    away_since = None
                    ids = [i["content_id"] for i in art.available()
                           if i["category_id"] == MY_PICTURES and i["content_id"].startswith("MY_")]
                    if not ids:
                        say("no uploaded paintings on the tv")
                    else:
                        deck = [c for c in deck if c in ids]
                        if not deck:
                            deck = sorted(ids) if args.ordered else random.sample(ids, len(ids))
                            if len(deck) > 1 and deck[0] == last:
                                deck.append(deck.pop(0))
                        cid = deck.pop(0)
                        art.select_image(cid, show=True)
                        last = cid
                        meta = index.get(cid, {})
                        say(f"showing {cid}: {meta.get('title', '?')} \u2014 {meta.get('artist', '?')} ({len(deck)} left in this round)")
        except (Exception, SystemExit) as e:
            say(f"failed ({type(e).__name__}); trying again next time")
        if args.once:
            return
        time.sleep(args.minutes * 60)


def cmd_slideshow(args):
    art = art_api(args)
    if args.mode == "off":
        art.set_slideshow_status(duration=0, category_id=MY_PICTURES)
        print("slideshow off")
    else:
        try:
            art.set_slideshow_status(duration=args.minutes, type=not args.ordered, category_id=MY_PICTURES)
        except Exception as e:
            # the frame refuses intervals it does not offer (error -7)
            die(f"the tv rejected {args.minutes} minutes ({e}); it accepts only a few intervals "
                "(3, 15 and 60 are known to work)")
        print(f"slideshow on: every {args.minutes} min, {'ordered' if args.ordered else 'shuffled'}")


def main():
    p = argparse.ArgumentParser(description="manage Samsung Frame art", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("-t", "--tv", help="tv ip (default: $FRAME_TV_IP, else mDNS by name)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search")
    s.add_argument("source")
    s.add_argument("query")
    s.add_argument("-n", type=int, default=8)
    s.add_argument("--any", action="store_true", help="not only paintings")
    s.add_argument("--open-only", action="store_true", help="only public-domain / CC0 works")
    s.set_defaults(fn=cmd_search)

    s = sub.add_parser("add")
    s.add_argument("spec")
    s.add_argument("--fit", choices=("auto", "crop", "blur", "contain"), default="blur",
                   help="how to reach exactly 3840x2160 (default blur: whole picture, blurred fill; "
                        "crop = smart crop; auto = crop when it keeps 75%%, else blur)")
    s.add_argument("--focus", type=float, metavar="0-1",
                   help="with crop: where the window sits (0 = left/top, 1 = right/bottom)")
    s.add_argument("--matte", default="none", help="default none: the image already fills the screen")
    s.add_argument("--portrait-matte", default="none")
    s.add_argument("--show", action="store_true", help="display it after uploading")
    s.add_argument("--caption", action="store_true", help="burn title and artist into the picture (the tv shows no metadata)")
    s.add_argument("--caption-date", action="store_true", help="include the date in the caption (the tv already shows the year as the image date)")
    s.add_argument("--title", help="override the title")
    s.add_argument("--artist", help="override the artist")
    s.add_argument("--date", help="override the date, e.g. 1889 (its year is also the date the tv shows)")
    s.add_argument("--dry-run", action="store_true", help="download and resize only")
    s.set_defaults(fn=cmd_add)

    s = sub.add_parser("batch")
    s.add_argument("file", help="one work per line: SPEC [| title | artist | date]; # starts a comment; works already uploaded are skipped")
    s.add_argument("--fit", choices=("auto", "crop", "blur", "contain"), default="blur")
    s.add_argument("--focus", type=float, metavar="0-1", default=None)
    s.add_argument("--matte", default="none")
    s.add_argument("--portrait-matte", default="none")
    s.add_argument("--delay", type=float, default=1.0, help="seconds between works (be polite to the museums)")
    s.add_argument("--caption", action="store_true", help="burn title and artist into the picture (the tv shows no metadata)")
    s.add_argument("--caption-date", action="store_true", help="include the date in the caption (the tv already shows the year as the image date)")
    s.add_argument("--dry-run", action="store_true", help="download and fit only")
    s.set_defaults(fn=cmd_batch)

    sub.add_parser("list").set_defaults(fn=cmd_list)

    s = sub.add_parser("show")
    s.add_argument("id")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("delete")
    s.add_argument("ids", nargs="+")
    s.set_defaults(fn=cmd_delete)

    s = sub.add_parser("retrim", help="rebuild works whose scans show a frame or mount, without it")
    s.add_argument("--dry-run", action="store_true", help="only list the works that would be rebuilt")
    s.add_argument("--delay", type=float, default=1.0)
    s.set_defaults(fn=cmd_retrim)

    s = sub.add_parser("matte")
    s.add_argument("id")
    s.add_argument("matte")
    s.add_argument("--portrait")
    s.set_defaults(fn=cmd_matte)

    sub.add_parser("mattes").set_defaults(fn=cmd_mattes)

    s = sub.add_parser("rotate")
    s.add_argument("--minutes", type=float, default=5.0, help="minutes per painting (default 5)")
    s.add_argument("--ordered", action="store_true", help="upload order instead of shuffled")
    s.add_argument("--once", action="store_true", help="change the painting once and exit")
    s.add_argument("--return-after", type=float, default=0.0, metavar="MIN",
                   help="put the tv back in art mode after it has been out of it this long "
                        "(never during a cast; default 0 = never)")
    s.set_defaults(fn=cmd_rotate)

    s = sub.add_parser("slideshow")
    s.add_argument("mode", choices=("on", "off"))
    s.add_argument("--minutes", type=int, default=15)
    s.add_argument("--ordered", action="store_true")
    s.set_defaults(fn=cmd_slideshow)

    args = p.parse_args()
    sys.exit(args.fn(args) or 0)


if __name__ == "__main__":
    try:
        main()
    finally:
        if os.path.exists(TOKEN):
            os.chmod(TOKEN, 0o600)
