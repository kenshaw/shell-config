#!/usr/bin/env python3
"""One panorama across three Frame TVs hung side by side (left, center, right).

A wide painting is laid on one canvas as wide as the three screens, cut into three
3840x2160 pictures and uploaded one to each tv; rotating changes all three at once,
so the pieces line up as a single image. Built on frame-art.py (museum fetching,
caption, jpeg scrubbing, upload).

  pair                              pair with the three tvs (press Allow on each)
  status                            reachability and art mode of each tv
  build SPECS [--gap F]             cut every work in SPECS into panels (no tv needed)
  batch SPECS [--gap F]             build + upload to the three tvs (resumable)
  list                              the panoramas on the tvs
  show KEY                          show one panorama now
  delete KEY...                     delete panoramas from the three tvs
  rotate [--minutes N] [--once]     change the panorama on all three together

SPECS is the same file format as classics.txt: "SPEC | title | artist | date" per
line, SPEC being met:ID, cleveland:ID or commons:File name.jpg.

The screens have bezels and a gap between them, so a part of the picture is hidden
behind each gap; --gap (default 0.04) is that gap as a share of one screen's width,
and the picture skips that much so it continues across as if seen through a window.
The tvs are found by address: FRAME_WALL_TVS="kiri=IP,tengah=IP,kanan=IP".
Tokens are kept per tv in ~/.config/cast/samsung-token-IP.
"""

import argparse
import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("frame_art", os.path.join(HERE, "frame-art.py"))
fa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fa)  # also re-runs us under the venv when samsungtvws is missing

DEFAULT_TVS = "kiri=10.202.15.49,tengah=10.202.15.56,kanan=10.202.15.146"
WALL_INDEX = os.path.join(fa.XDG_DATA, "frame-art", "wall.json")
PW, PH = fa.MAX_W, fa.MAX_H  # one panel
ORDER = ("kiri", "tengah", "kanan")


def tvs():
    raw = os.environ.get("FRAME_WALL_TVS", DEFAULT_TVS)
    out = dict(p.split("=", 1) for p in raw.split(",") if "=" in p)
    missing = [n for n in ORDER if n not in out]
    if missing:
        fa.die(f"FRAME_WALL_TVS lacks {', '.join(missing)} (kiri=IP,tengah=IP,kanan=IP)", 2)
    return {n: out[n] for n in ORDER}


def token_path(ip):
    return os.path.join(fa.XDG_CONFIG, "cast", f"samsung-token-{ip}")


def connect(ip, timeout=30):
    os.makedirs(os.path.dirname(token_path(ip)), mode=0o700, exist_ok=True)
    tv = fa.SamsungTVWS(host=ip, port=8002, name=fa.TV_CLIENT_NAME, token_file=token_path(ip), timeout=timeout)
    return tv.art()


def say(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def load_wall():
    try:
        with open(WALL_INDEX) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_wall(w):
    os.makedirs(os.path.dirname(WALL_INDEX), exist_ok=True)
    with open(WALL_INDEX, "w") as f:
        json.dump(w, f, indent=2, sort_keys=True)


# --- images --------------------------------------------------------------------


def panels(src, dests, gap, caption, section=None):
    """Cut src into three exactly 3840x2160 jpegs (dests, left to right).

    The whole picture is laid on a canvas three screens wide (plus the two gaps) over
    a blurred, enlarged copy of itself, then each screen's part is cut out. The
    caption goes bottom-right of the whole wall, i.e. on the right-hand screen.
    """
    g = round(PW * gap)
    cw = 3 * PW + 2 * g
    bw, bh = cw // 8, PH // 8  # the blur is made small, then enlarged: much faster
    pre = ""
    if section:  # a window of a long scroll, as fractions of its width
        x0, x1 = section
        pre = f"crop=iw*{x1 - x0:.5f}:ih:iw*{x0:.5f}:0,"
    base = (f"{pre}split[a][b];[a]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
            f"boxblur=10:3,scale={cw}:{PH}:flags=bicubic[bg];"
            f"[b]scale={cw}:{PH}:force_original_aspect_ratio=decrease:flags=lanczos[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2")
    for i, dest in enumerate(dests):
        vf = f"{base},crop={PW}:{PH}:{i * (PW + g)}:0"
        if i == 2 and caption:
            extra = fa.caption_filter(caption)
            if extra:
                vf += extra
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vf", vf, "-q:v", "2",
                            "-frames:v", "1", dest], capture_output=True, text=True)
        if r.returncode != 0:
            fa.die(f"ffmpeg could not cut panel {i + 1}: {r.stderr.strip()[:200]}")
        fa.scrub_jpeg(dest)


def read_specs(path):
    out = []
    with open(path) as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if line:
                p = [x.strip() for x in line.split("|")] + ["", "", "", ""]
                out.append((p[0], {"title": p[1], "artist": p[2], "date": p[3], "section": p[4]}))
    return out


def resolve_big(spec):
    """Like fa.resolve, but a commons work comes as the full-size original: the wall
    is 11,000+ pixels wide, and the 3840px render fa.resolve takes would be too soft."""
    if not spec.startswith("commons:"):
        return fa.resolve(spec)
    title = spec.split(":", 1)[1]
    if not title.lower().startswith("file:"):
        title = "File:" + title
    work = fa.commons_get(title)
    info = next(iter(fa.get_json(fa.COMMONS_API, action="query", format="json", prop="imageinfo",
                                 iiprop="url", titles=title).get("query", {}).get("pages", {}).values()), {})
    url = (info.get("imageinfo") or [{}])[0].get("url")
    if not url:
        fa.die(f"{spec}: no original image")
    os.makedirs(os.path.join(fa.CACHE, "orig"), exist_ok=True)
    ext = os.path.splitext(url)[1] or ".jpg"
    orig = os.path.join(fa.CACHE, "orig", "wall-" + re.sub(r"[^A-Za-z0-9]+", "_", title)[:100] + ext)
    if not os.path.exists(orig):
        print(f"downloading the original of {work['title']} ...", file=sys.stderr, flush=True)
        if not fa.download(url, orig, fatal=False):
            fa.die(f"could not download {url}")
    return work, orig


def build_one(spec, meta, gap):
    """Fetch a work and cut its three panels. Returns (work, [three paths], aspect)."""
    meta = dict(meta)
    section, raw = None, meta.pop("section", "")
    if raw:
        a, _, b = raw.partition("-")
        section = (float(a), float(b))
    work, orig = resolve_big(spec)
    work.update({k: v for k, v in meta.items() if v})
    if raw:
        work["id"] += f"@{raw}"  # one scroll, several windows: each is its own work
    w, h = fa.probe_size(orig)
    if section:
        w = w * (section[1] - section[0])
    title = work["title"] if len(work["title"]) <= 70 else work["title"][:67] + "..."
    caption = [title] + ([work["artist"]] if work["artist"] != "unknown" else [])
    key = "".join(c if c.isalnum() else "_" for c in f"{work['source']}-{work['id']}")[-70:]
    tag = f"g{gap:g}-" + fa.hashlib.md5("|".join(caption + [str(section)]).encode()).hexdigest()[:8]
    os.makedirs(os.path.join(fa.CACHE, "wall"), exist_ok=True)
    paths = [os.path.join(fa.CACHE, "wall", f"{key}-{tag}-{n}.jpg") for n in ORDER]
    if not all(os.path.exists(p) for p in paths):
        panels(orig, paths, gap, caption, section)
    print(f"{work['title']} — {work['artist']} {work['date']}".strip(" —"),
          f"[source {w}x{h}, {w / h:.1f}:1, panels {sum(os.path.getsize(p) for p in paths) // 1024} KB]", flush=True)
    return work, paths, w / h


def panel_key(work):
    return "".join(c if c.isalnum() else "_" for c in f"{work['source']}-{work['id']}")[-60:]


# --- commands ------------------------------------------------------------------


def cmd_pair(args):
    results = {}

    def one(name, ip):
        try:
            tv = fa.SamsungTVWS(host=ip, port=8002, name=fa.TV_CLIENT_NAME, token_file=token_path(ip), timeout=100)
            tv.open()
            tv.close()
            results[name] = "paired"
        except Exception as e:
            results[name] = f"failed: {type(e).__name__} {str(e)[:80]}"

    print("press Allow on each tv when it asks for 'Claude Code'", flush=True)
    ts = [threading.Thread(target=one, args=a) for a in tvs().items()]
    [t.start() for t in ts]
    [t.join() for t in ts]
    for name in ORDER:
        print(f"{name:7} {tvs()[name]:15} {results[name]}")
    return 0 if all(v == "paired" for v in results.values()) else 1


def tv_state(ip):
    try:
        with fa.deadline(40):
            return str(connect(ip, 20).get_artmode()).lower()
    except (Exception, SystemExit) as e:
        return f"unreachable ({type(e).__name__})"


def cmd_status(args):
    for name, ip in tvs().items():
        print(f"{name:7} {ip:15} art mode: {tv_state(ip)}")
    print(f"{len(load_wall())} panoramas on the wall")
    return 0


def cmd_build(args):
    for spec, meta in read_specs(args.file):
        try:
            build_one(spec, meta, args.gap)
        except (Exception, SystemExit) as e:
            print(f"  failed: {spec}: {e}", file=sys.stderr)
    return 0


def upload_panel(ip, path, year):
    for attempt in (1, 2):  # the art websocket drops now and then: reconnect once
        try:
            with fa.deadline(180):
                art = connect(ip)
                return art.upload(path, matte="none", portrait_matte="none", file_type="jpg",
                                  date=f"{year}:01:01 00:00:00" if year else None)
        except (Exception, SystemExit):
            if attempt == 2:
                raise
            time.sleep(5)


def cmd_batch(args):
    wall = load_wall()
    ips = tvs()
    specs = read_specs(args.file)
    added = skipped = failed = 0
    for n, (spec, meta) in enumerate(specs, 1):
        src, _, wid = spec.partition(":")
        wid += f"@{meta['section']}" if meta.get("section") else ""
        if any(v["source"] == src and v["id"] == wid and set(v["tvs"]) == set(ORDER) for v in wall.values()):
            skipped += 1
            continue
        print(f"[{n}/{len(specs)}] {spec}", flush=True)
        try:
            work, paths, aspect = build_one(spec, meta, args.gap)
            if args.dry_run:
                continue
            year = re.search(r"(?<!\d)(1[0-9]{3})(?!\d)", work.get("date", ""))
            key = panel_key(work)
            rec = wall.get(key) or {k: work.get(k, "") for k in ("title", "artist", "date", "source", "id", "page", "license")}
            rec.setdefault("tvs", {})
            for name, path in zip(ORDER, paths):
                if name in rec["tvs"]:
                    continue
                rec["tvs"][name] = upload_panel(ips[name], path, year.group(1) if year else None)
                wall[key] = rec
                save_wall(wall)  # a half-uploaded work is finished on the next run
                print(f"  {name}: {rec['tvs'][name]}", flush=True)
            added += 1
        except (Exception, SystemExit) as e:
            failed += 1
            print(f"  failed: {e}", file=sys.stderr, flush=True)
        time.sleep(args.delay)
    print(f"done: {added} added, {skipped} already there, {failed} failed")
    return 1 if failed else 0


def cmd_list(args):
    for key, v in sorted(load_wall().items()):
        ids = " ".join(f"{n[0]}={v['tvs'].get(n, '-')}" for n in ORDER)
        print(f"{key:36} {v['title'][:38]} — {v['artist'][:24]}, {v['date']}  [{ids}]")


def select_all(wall_rec):
    """Show one panorama on all three tvs at the same moment; returns the failures."""
    ips, errors = tvs(), {}
    arts = {}

    def prep(name):
        try:
            arts[name] = connect(ips[name])  # no SIGALRM deadline in a thread: the socket timeout bounds it
        except (Exception, SystemExit) as e:
            errors[name] = e

    ts = [threading.Thread(target=prep, args=(n,)) for n in ORDER]
    [t.start() for t in ts]
    [t.join() for t in ts]

    def go(name):
        try:
            arts[name].select_image(wall_rec["tvs"][name], show=True)
        except Exception as e:
            errors[name] = e

    ts = [threading.Thread(target=go, args=(n,)) for n in ORDER if n in arts]
    [t.start() for t in ts]  # connected already: the three switch within a moment of each other
    [t.join() for t in ts]
    return errors


def cmd_show(args):
    wall = load_wall()
    if args.key not in wall:
        fa.die(f"no panorama {args.key!r} (see list)")
    errors = select_all(wall[args.key])
    for n, e in errors.items():
        print(f"{n}: {e}", file=sys.stderr)
    return 1 if errors else 0


def cmd_delete(args):
    wall, ips = load_wall(), tvs()
    for key in args.keys:
        rec = wall.get(key)
        if not rec:
            print(f"no panorama {key!r}")
            continue
        for name, cid in list(rec["tvs"].items()):
            try:
                with fa.deadline(60):
                    connect(ips[name]).delete(cid)
                del rec["tvs"][name]
            except (Exception, SystemExit) as e:
                print(f"  {name}: could not delete {cid}: {e}", file=sys.stderr)
        if not rec["tvs"]:
            del wall[key]
        save_wall(wall)
        print(f"deleted {key}")
    return 0


def cmd_rotate(args):
    """Change the picture on all three tvs together, every --minutes.

    Only when all three are in art mode, so a tv someone is watching is left alone and
    the wall never shows a half-changed picture. A tv that has been out of art mode for
    --return-after minutes is put back (the others keep waiting for it).
    """
    deck, last, away = [], None, {}
    say(f"rotating the wall every {args.minutes:g} min; ctrl-c to stop")
    while True:
        try:
            wall = {k: v for k, v in load_wall().items() if set(v["tvs"]) == set(ORDER)}
            modes = {n: tv_state(ip) for n, ip in tvs().items()}
            for n, m in modes.items():
                if m == "on":
                    away.pop(n, None)
                elif m == "off":
                    away.setdefault(n, time.time())
            if args.return_after:
                for n, t0 in list(away.items()):
                    if (time.time() - t0) / 60 >= args.return_after:
                        try:
                            with fa.deadline(60):
                                connect(tvs()[n]).set_artmode(True)
                            say(f"{n} was out of art mode for {(time.time() - t0) / 60:.0f} min: put it back")
                            del away[n]
                        except (Exception, SystemExit) as e:
                            say(f"{n}: could not put it back ({type(e).__name__})")
            if not wall:
                say("no panoramas on the wall yet")
            elif any(m != "on" for m in modes.values()):
                say("not all three tvs are in art mode (" + ", ".join(f"{n} {m}" for n, m in modes.items()) + "): skipping")
            else:
                deck = [k for k in deck if k in wall]
                if not deck:
                    deck = sorted(wall) if args.ordered else random.sample(sorted(wall), len(wall))
                    if len(deck) > 1 and deck[0] == last:
                        deck.append(deck.pop(0))
                key = deck.pop(0)
                errors = select_all(wall[key])
                last = key
                v = wall[key]
                say(f"showing {key}: {v['title']} — {v['artist']} ({len(deck)} left in this round)"
                    + (f"; errors: {', '.join(errors)}" if errors else ""))
        except (Exception, SystemExit) as e:
            say(f"failed ({type(e).__name__}: {e}); trying again next time")
        if args.once:
            return 0
        time.sleep(args.minutes * 60)


def main():
    ap = argparse.ArgumentParser(description="a panorama across three Frame TVs", formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pair").set_defaults(fn=cmd_pair)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    for name, fn in (("build", cmd_build), ("batch", cmd_batch)):
        s = sub.add_parser(name)
        s.add_argument("file")
        s.add_argument("--gap", type=float, default=0.04, help="gap between screens, as a share of a screen's width")
        s.add_argument("--dry-run", action="store_true", help="build the panels, upload nothing")
        s.add_argument("--delay", type=float, default=2.0, help="seconds between works")
        s.set_defaults(fn=fn)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    s = sub.add_parser("show")
    s.add_argument("key")
    s.set_defaults(fn=cmd_show)
    s = sub.add_parser("delete")
    s.add_argument("keys", nargs="+")
    s.set_defaults(fn=cmd_delete)
    s = sub.add_parser("rotate")
    s.add_argument("--minutes", type=float, default=5.0)
    s.add_argument("--ordered", action="store_true")
    s.add_argument("--once", action="store_true")
    s.add_argument("--return-after", type=float, default=0.0, metavar="MIN",
                   help="put a tv back in art mode after it has been out of it this long (0 = never)")
    s.set_defaults(fn=cmd_rotate)
    args = ap.parse_args()
    sys.exit(args.fn(args) or 0)


if __name__ == "__main__":
    try:
        main()
    finally:
        for ip in tvs().values():
            if os.path.exists(token_path(ip)):
                os.chmod(token_path(ip), 0o600)
