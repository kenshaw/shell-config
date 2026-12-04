#!/bin/bash

# cast a region of the screen to a chromecast
#
#   cast.sh                         # drag a region with slurp, cast to the default
#   cast.sh "Office CTO"            # same, naming the device
#   cast.sh -g "420,203 3000x1800" "Office CTO"
#
# pipeline (a few seconds of delay, measured at roughly 3-5s; hls on the default
# receiver was 7-8s):
#
#   wf-recorder -> fifo (mpegts) -> ffmpeg -> fifo (fragmented mp4) -> cast-serve.py
#                                                                    -> tv (https)
#
# the region is captured and encoded by wf-recorder (-D: constant frame rate,
# otherwise a static screen emits no frames and the receiver shows a buffering
# bar), repackaged by ffmpeg into fragmented mp4, and served by cast-serve.py as
# one endless http response, which catt tells the receiver to play as a live
# stream. there is no bitrate cap by default: x264 runs at constant quality
# (-q), so it spends bits where the picture needs them. -B adds a cap.
#
# the stream is protected three ways: it is served over https with a publicly
# trusted certificate (the receiver cannot be given a private CA), under a
# random 192-bit path token that is the only path that exists, and the server
# only accepts connections from the device's own ip. without a certificate in
# $TLS_DIR it falls back to plain http (token + ip check still apply) and warns.
#
# exit codes:
#   0    stopped normally
#   1    runtime failure (selection cancelled, device not found, tv never
#        fetched the stream, capture stopped, ...)
#   2    usage error
#   127  required tool(s) missing

DEFAULT_NAME="Office CTO"
# the stream is served over https as $(hostname).$CAST_DOMAIN with the
# certificate certbot deploys to $TLS_DIR (see cast-cert-hook.sh)
CAST_DOMAIN=cast.xoxo.sh
TLS_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/cast/tls
# tv control: wake the tv (out of art mode) before casting and put it back in
# art mode when the cast ends, via cast-tv.py and the samsungtvws venv. skipped
# with a warning if the venv or the pairing token is missing, or with -T.
TV_PYTHON=${CAST_TV_PYTHON:-$HOME/.local/share/cast/venv/bin/python}
TV_CTL=$(dirname "${BASH_SOURCE[0]}")/cast-tv.py
TV_TOKEN=${XDG_CONFIG_HOME:-$HOME/.config}/cast/samsung-token
TVCTL=1
SIZE=1920x1080
CRF=18
BITRATE=
FPS=20
IP=
GEOM=
OUTLINE=1
BORDER=6
FETCH_TIMEOUT=25
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

usage() {
  cat >&2 <<EOF
usage: ${0##*/} [-i ip] [-g "x,y WxH"] [-s size] [-q crf] [-B rate] [-r fps] [-b px] [-n] [-T] ["Device Name"]

  Device Name defaults to "$DEFAULT_NAME"

  -i ip       chromecast ip (skips discovery; use when mDNS is blocked)
  -g geom     region as "x,y WxH" (skips the slurp selection)
  -s size     size sent to the tv: WxH, 720p or 1080p (default $SIZE)
  -q crf      constant quality, 0-51, lower is better (default $CRF)
  -B rate     also cap the video bitrate, e.g. 8M (default: no cap)
  -r fps      frame rate (default $FPS)
  -b px       outline thickness (default $BORDER)
  -n          do not draw the outline around the captured region
  -T          do not wake the tv before, or return it to art mode after
EOF
}

OPTIND=1
while getopts "i:g:s:q:B:r:b:nTh" opt; do
case "$opt" in
  i) IP=$OPTARG ;;
  g) GEOM=$OPTARG ;;
  s) SIZE=$OPTARG ;;
  q) CRF=$OPTARG ;;
  B) BITRATE=$OPTARG ;;
  r) FPS=$OPTARG ;;
  b) BORDER=$OPTARG ;;
  n) OUTLINE=0 ;;
  T) TVCTL=0 ;;
  h) usage; exit 0 ;;
  *) usage; exit 2 ;;
esac
done
shift $((OPTIND - 1))

if [[ $# -gt 1 || ( $# -eq 1 && -z "$1" ) ]]; then
  usage
  exit 2
fi
NAME=${1:-$DEFAULT_NAME}

case "$SIZE" in
  720p) SIZE=1280x720 ;;
  1080p) SIZE=1920x1080 ;;
esac
if [[ ! "$SIZE" =~ ^[0-9]+x[0-9]+$ ]]; then
  echo "error: -s must look like 1920x1080, 720p or 1080p" >&2
  exit 2
fi
W=${SIZE%x*}
H=${SIZE#*x}

if [[ ! "$CRF" =~ ^[0-9]+$ ]] || ((CRF > 51)); then
  echo "error: -q must be a number from 0 to 51" >&2
  exit 2
fi

# optional bitrate cap, with an optional k/M suffix -> bits per second
BPS=
if [[ -n "$BITRATE" ]]; then
  if [[ ! "$BITRATE" =~ ^([0-9]+)([kKmM]?)$ ]]; then
    echo "error: -B must look like 2500k or 8M" >&2
    exit 2
  fi
  BPS=${BASH_REMATCH[1]}
  case "${BASH_REMATCH[2]}" in
    k | K) BPS=$((BPS * 1000)) ;;
    m | M) BPS=$((BPS * 1000000)) ;;
  esac
fi

# --- required tools ----------------------------------------------------------

REQUIRED=(wf-recorder ffmpeg mkfifo catt python3 ip)
if [[ -z "$GEOM" ]]; then
  REQUIRED+=(slurp)
fi
MISSING=()
for tool in "${REQUIRED[@]}"; do
  if ! command -v "$tool" > /dev/null; then
    MISSING+=("$tool")
  fi
done
if [[ ! -f "$HERE/cast-serve.py" ]]; then
  MISSING+=("cast-serve.py")
fi
if ((${#MISSING[@]})); then
  echo "error: missing required tools: ${MISSING[*]}" >&2
  echo "see the casting section of notes/arch.md" >&2
  exit 127
fi

# tv control is optional: warn and carry on without it
if ((TVCTL)) && [[ ! -x "$TV_PYTHON" || ! -f "$TV_CTL" || ! -f "$TV_TOKEN" ]]; then
  echo "warning: tv control disabled (needs $TV_PYTHON with samsungtvws, and the pairing token $TV_TOKEN; see notes/arch.md)" >&2
  TVCTL=0
fi

# --- find the device ---------------------------------------------------------

if [[ -z "$IP" ]]; then
  echo "looking for \"$NAME\"..." >&2

  # avahi first: fast, and one unresponsive device cannot break it. the
  # friendly name is the fn= field of the googlecast txt record.
  if command -v avahi-browse > /dev/null; then
    IP=$(
      timeout 15 avahi-browse -rtp _googlecast._tcp 2> /dev/null | awk -F';' -v name="$NAME" '
        $1 == "=" && $3 == "IPv4" && index($0, "\"fn=" name "\"") { print $8; exit }
      '
    )
  fi

  # fallback: catt scan, which connects to every device it finds and fails as a
  # whole if any of them is unresponsive, so bound it
  if [[ -z "$IP" ]]; then
    IP=$(
      timeout 20 catt scan -j 2> /dev/null | python3 -c '
import json, sys
try:
    devices = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
d = devices.get(sys.argv[1])
if d:
    print(d["host"])
' "$NAME"
    )
  fi
fi
if [[ -z "$IP" ]]; then
  echo "error: could not discover \"$NAME\" (mDNS may be blocked); pass -i <ip>" >&2
  exit 1
fi
echo "found $NAME at $IP" >&2

# address on this machine that the tv will use to reach us
LOCAL=$(ip -4 route get "$IP" 2> /dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") { print $(i + 1); exit }}')
if [[ -z "$LOCAL" ]]; then
  echo "error: no route to $IP" >&2
  exit 1
fi

# --- transport: https if a certificate is deployed ---------------------------

CERT=$TLS_DIR/fullchain.pem
KEY=$TLS_DIR/privkey.pem
if [[ -r "$CERT" && -r "$KEY" ]]; then
  SCHEME=https
  FQDN=$(hostname).$CAST_DOMAIN
  # the name must resolve to an address on this machine (the fixed wifi ip)
  BIND=$(getent ahostsv4 "$FQDN" 2> /dev/null | awk 'NR == 1 { print $1 }')
  if [[ -z "$BIND" ]]; then
    echo "error: $FQDN does not resolve; add a dns A record for it" >&2
    exit 1
  fi
  URLHOST=$FQDN
else
  echo "warning: no certificate in $TLS_DIR; serving plain http" >&2
  SCHEME=http
  CERT=-
  KEY=-
  BIND=$LOCAL
  URLHOST=$LOCAL
fi
TOKEN=$(head -c 24 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n')

# --- select the region -------------------------------------------------------

if [[ -z "$GEOM" ]]; then
  GEOM=$(slurp) || {
    echo "selection cancelled" >&2
    exit 1
  }
fi
if [[ ! "$GEOM" =~ ^(-?[0-9]+),(-?[0-9]+)\ ([0-9]+)x([0-9]+)$ ]]; then
  echo "error: region must look like \"x,y WxH\" (got \"$GEOM\")" >&2
  exit 2
fi
RX=${BASH_REMATCH[1]}
RY=${BASH_REMATCH[2]}
RW=${BASH_REMATCH[3]}
RH=${BASH_REMATCH[4]}

# --- cleanup -----------------------------------------------------------------

TMP=$(mktemp -d)
PIDS=()
CASTING=0
TV_WOKEN=0

cleanup() {
  trap - EXIT INT TERM
  if ((CASTING)); then
    timeout 10 catt -d "$IP" stop > /dev/null 2>&1
  fi
  # back to art mode straight after the cast is stopped (not before: the
  # receiver should be closed cleanly first, or the tv's cast service can wedge)
  if ((TV_WOKEN)); then
    timeout 25 "$TV_PYTHON" "$TV_CTL" "$IP" art > /dev/null 2>&1
  fi
  for pid in "${PIDS[@]}"; do
    kill "$pid" 2> /dev/null
  done
  wait 2> /dev/null
  rm -rf "${TMP:?}"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# --- server ------------------------------------------------------------------

mkfifo "$TMP/rec.ts" "$TMP/live.mp4"

# started first: it opens the output fifo for reading before ffmpeg writes to it
python3 "$HERE/cast-serve.py" "$BIND" "$IP,$BIND,127.0.0.1" "$CERT" "$KEY" "$TMP/live.mp4" "$TOKEN" \
  > "$TMP/port" 2> "$TMP/http.log" &
SRV=$!
PIDS+=($SRV)
for _ in $(seq 1 100); do
  [[ -s "$TMP/port" ]] && break
  sleep 0.1
done
PORT=$(cat "$TMP/port")
if [[ -z "$PORT" ]]; then
  echo "error: http server failed to start" >&2
  cat "$TMP/http.log" >&2
  exit 1
fi

# --- capture -----------------------------------------------------------------

# ffmpeg repackages (no re-encode) into fragmented mp4: one fragment per
# keyframe, so the receiver can start playing as soon as data arrives
ffmpeg \
  -y -hide_banner -loglevel warning \
  -fflags nobuffer -flags low_delay -probesize 200000 -analyzeduration 0 \
  -i "$TMP/rec.ts" \
  -c copy \
  -f mp4 \
  -movflags frag_keyframe+empty_moov+default_base_moof \
  "$TMP/live.mp4" \
  > "$TMP/ffmpeg.log" 2>&1 < /dev/null &
SEG=$!
PIDS+=($SEG)

# keyframes every half second (wf-recorder overrides -p g=, so use x264's own
# keyint) keep fragments short and the delay low. high profile, no baseline:
# deblocking and cabac matter a lot for screen content. veryfast keeps up with
# 1080p20 with plenty of headroom.
X264=("keyint=$((FPS / 2))" "min-keyint=$((FPS / 2))" scenecut=0
  colorprim=bt709 transfer=bt709 colormatrix=bt709 range=tv)
ENC=(-p preset=veryfast -p tune=zerolatency -p profile=high -p crf="$CRF")
if [[ -n "$BPS" ]]; then
  ENC+=(-p maxrate="$BPS" -p bufsize="$BPS")
fi

wf-recorder \
  -g "$GEOM" \
  -r "$FPS" \
  -D \
  -c libx264 \
  -F "scale=${W}:${H}:force_original_aspect_ratio=decrease:out_range=tv:out_color_matrix=bt709:flags=bicubic,pad=${W}:${H}:(ow-iw)/2:(oh-ih)/2,format=yuv420p" \
  "${ENC[@]}" \
  -p x264-params="$(IFS=:; echo "${X264[*]}")" \
  -m mpegts \
  -f "$TMP/rec.ts" \
  > "$TMP/rec.log" 2>&1 < /dev/null &
REC=$!
PIDS+=($REC)

# give the pipeline a moment, and fail early if either half dies at startup
for _ in $(seq 1 30); do
  if ! kill -0 "$REC" 2> /dev/null; then
    echo "error: wf-recorder exited early:" >&2
    tail -5 "$TMP/rec.log" >&2
    exit 1
  fi
  if ! kill -0 "$SEG" 2> /dev/null; then
    echo "error: ffmpeg exited early:" >&2
    tail -5 "$TMP/ffmpeg.log" >&2
    exit 1
  fi
  sleep 0.1
done

# --- outline (optional, drawn just outside the captured region) --------------

if ((OUTLINE)); then
  PRELOAD=$(ldconfig -p 2> /dev/null | awk '/libgtk4-layer-shell\.so /{ print $NF; exit }')
  if [[ -x "$HERE/cast-outline.py" && -n "$PRELOAD" ]]; then
    LD_PRELOAD="$PRELOAD" "$HERE/cast-outline.py" "$RX" "$RY" "$RW" "$RH" "$BORDER" \
      > "$TMP/outline.log" 2>&1 < /dev/null &
    PIDS+=($!)
  else
    echo "warning: no outline (needs gtk4-layer-shell and python-gobject)" >&2
  fi
fi

# --- cast --------------------------------------------------------------------

if ((TVCTL)); then
  echo "waking $NAME..." >&2
  TV_WOKEN=1
  if ! "$TV_PYTHON" "$TV_CTL" "$IP" on; then
    echo "warning: could not wake the tv; trying to cast anyway" >&2
  fi
fi

URL="$SCHEME://$URLHOST:$PORT/$TOKEN/live.mp4"
CASTING=1
if ! catt -d "$IP" cast --stream-type LIVE "$URL"; then
  echo "error: catt could not start the cast on $IP" >&2
  exit 1
fi

# the tv must open a connection back to us; if it never requests the stream the
# host firewall (or the network) is dropping it
for _ in $(seq 1 "$FETCH_TIMEOUT"); do
  if grep -q "^$IP .*\"GET .*live\.mp4" "$TMP/http.log"; then
    break
  fi
  sleep 1
done
if ! grep -q "^$IP .*\"GET .*live\.mp4" "$TMP/http.log"; then
  echo "error: $NAME never fetched the stream from $URLHOST:$PORT" >&2
  echo "       the host firewall may be dropping inbound connections from $IP" >&2
  exit 1
fi

echo "casting $GEOM to $NAME ($IP); ctrl-c to stop"

# stop when any part of the pipeline dies (e.g. wf-recorder gives up when the
# screen is blanked or locked) instead of casting a frozen stream
wait -n "$REC" "$SEG" "$SRV"
if ! kill -0 "$REC" 2> /dev/null; then
  echo "error: capture stopped (screen blanked or locked?):" >&2
  tail -3 "$TMP/rec.log" >&2
elif ! kill -0 "$SEG" 2> /dev/null; then
  echo "error: ffmpeg stopped:" >&2
  tail -3 "$TMP/ffmpeg.log" >&2
else
  echo "error: stream server stopped:" >&2
  tail -3 "$TMP/http.log" >&2
fi
exit 1
