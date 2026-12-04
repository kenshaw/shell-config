#!/bin/bash

# cast a region of the screen to a chromecast
#
#   cast.sh                         # drag a region with slurp, cast to the default
#   cast.sh "Office CTO"            # same, naming the device
#   cast.sh -g "420,203 3000x1800" "Office CTO"
#
# the region is captured with wf-recorder (-D: constant frame rate, otherwise a
# static screen emits no frames and the receiver shows a buffering bar),
# segmented as HLS, served over HTTP (with CORS, which the cast receiver
# requires), and played with catt as a live stream.
#
# the stream is protected three ways: it is served over https with a publicly
# trusted certificate (the receiver cannot be given a private CA), under a
# random 192-bit path token that is the only path that exists (directory
# listings are disabled), and the server only accepts connections from the
# device's own ip. without a certificate in $TLS_DIR it falls back to plain
# http (token + ip check still apply) and warns.
#
# the video bitrate is capped
# (-B) so screen changes do not burst and stall the receiver; -s 720p trades
# sharpness for a lighter stream.
#
# exit codes:
#   0    stopped normally
#   1    runtime failure (selection cancelled, device not found, tv never
#        fetched the stream, ...)
#   2    usage error
#   127  required tool(s) missing

DEFAULT_NAME="Office CTO"
# the stream is served over https as $(hostname).$CAST_DOMAIN with the
# certificate certbot deploys to $TLS_DIR (see cast-cert-hook.sh)
CAST_DOMAIN=cast.xoxo.sh
TLS_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/cast/tls
SIZE=1920x1080
BITRATE=4M
FPS=20
IP=
GEOM=
OUTLINE=1
BORDER=6
FETCH_TIMEOUT=25
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

usage() {
  cat >&2 <<EOF
usage: ${0##*/} [-i ip] [-g "x,y WxH"] [-s size] [-B rate] [-r fps] [-b px] [-n] ["Device Name"]

  Device Name defaults to "$DEFAULT_NAME"

  -i ip       chromecast ip (skips discovery; use when mDNS is blocked)
  -g geom     region as "x,y WxH" (skips the slurp selection)
  -s size     size sent to the tv: WxH, 720p or 1080p (default $SIZE)
  -B rate     maximum video bitrate, e.g. 2500k or 4M (default $BITRATE)
  -r fps      frame rate (default $FPS)
  -b px       outline thickness (default $BORDER)
  -n          do not draw the outline around the captured region
EOF
}

OPTIND=1
while getopts "i:g:s:B:r:b:nh" opt; do
case "$opt" in
  i) IP=$OPTARG ;;
  g) GEOM=$OPTARG ;;
  s) SIZE=$OPTARG ;;
  B) BITRATE=$OPTARG ;;
  r) FPS=$OPTARG ;;
  b) BORDER=$OPTARG ;;
  n) OUTLINE=0 ;;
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

# bitrate with an optional k/M suffix -> bits per second
if [[ ! "$BITRATE" =~ ^([0-9]+)([kKmM]?)$ ]]; then
  echo "error: -B must look like 2500k or 4M" >&2
  exit 2
fi
BPS=${BASH_REMATCH[1]}
case "${BASH_REMATCH[2]}" in
  k | K) BPS=$((BPS * 1000)) ;;
  m | M) BPS=$((BPS * 1000000)) ;;
esac

# --- required tools ----------------------------------------------------------

REQUIRED=(wf-recorder catt python3 ip)
if [[ -z "$GEOM" ]]; then
  REQUIRED+=(slurp)
fi
MISSING=()
for tool in "${REQUIRED[@]}"; do
  if ! command -v "$tool" > /dev/null; then
    MISSING+=("$tool")
  fi
done
if ((${#MISSING[@]})); then
  echo "error: missing required tools: ${MISSING[*]}" >&2
  echo "see the casting section of notes/arch.md" >&2
  exit 127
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

cleanup() {
  trap - EXIT INT TERM
  if ((CASTING)); then
    timeout 10 catt -d "$IP" stop > /dev/null 2>&1
  fi
  for pid in "${PIDS[@]}"; do
    kill "$pid" 2> /dev/null
  done
  wait 2> /dev/null
  rm -rf "${TMP:?}"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# --- http(s) server (CORS, ip-restricted, token path only) -------------------

cat > "$TMP/serve.py" <<'EOF'
import ssl
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

bind, root, allowed, cert, key = sys.argv[1:6]


class Handler(SimpleHTTPRequestHandler):
    timeout = 30
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".m3u8": "application/vnd.apple.mpegurl",
        ".ts": "video/mp2t",
    }

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def list_directory(self, path):
        # never reveal the token directory
        self.send_error(404)
        return None


class Server(ThreadingHTTPServer):
    def verify_request(self, request, client_address):
        # only the device itself may connect; dropped before any tls handshake
        return client_address[0] == allowed


server = Server((bind, 0), lambda *a, **k: Handler(*a, directory=root, **k))
if cert != "-":
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    # handshake in the handler thread, not the accept loop, so one stalled
    # client cannot block the server
    server.socket = ctx.wrap_socket(
        server.socket, server_side=True, do_handshake_on_connect=False
    )
print(server.server_address[1], flush=True)
server.serve_forever()
EOF

mkdir -p "$TMP/www/$TOKEN"
python3 "$TMP/serve.py" "$BIND" "$TMP/www" "$IP" "$CERT" "$KEY" > "$TMP/port" 2> "$TMP/http.log" &
PIDS+=($!)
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

wf-recorder \
  -g "$GEOM" \
  -r "$FPS" \
  -D \
  -c libx264 \
  -x yuv420p \
  -F "scale=${W}:${H}:force_original_aspect_ratio=decrease,pad=${W}:${H}:(ow-iw)/2:(oh-ih)/2" \
  -p preset=ultrafast \
  -p tune=zerolatency \
  -p g="$FPS" \
  -p b="$BPS" \
  -p maxrate="$BPS" \
  -p bufsize="$BPS" \
  -m hls \
  -f "$TMP/www/$TOKEN/index.m3u8" \
  -p hls_time=1 \
  -p hls_list_size=4 \
  -p hls_flags=delete_segments+independent_segments \
  > "$TMP/rec.log" 2>&1 < /dev/null &
REC=$!
PIDS+=($REC)

for _ in $(seq 1 100); do
  [[ -s "$TMP/www/$TOKEN/index.m3u8" ]] && break
  if ! kill -0 "$REC" 2> /dev/null; then
    echo "error: wf-recorder exited early:" >&2
    tail -5 "$TMP/rec.log" >&2
    exit 1
  fi
  sleep 0.1
done
if [[ ! -s "$TMP/www/$TOKEN/index.m3u8" ]]; then
  echo "error: wf-recorder produced no stream" >&2
  tail -5 "$TMP/rec.log" >&2
  exit 1
fi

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

URL="$SCHEME://$URLHOST:$PORT/$TOKEN/index.m3u8"
CASTING=1
if ! catt -d "$IP" cast --stream-type LIVE "$URL"; then
  echo "error: catt could not start the cast on $IP" >&2
  exit 1
fi

# the tv must open a connection back to us; if it never fetches a segment the
# host firewall (or the network) is dropping it
for _ in $(seq 1 "$FETCH_TIMEOUT"); do
  if grep -q "^$IP .*\.ts" "$TMP/http.log"; then
    break
  fi
  sleep 1
done
if ! grep -q "^$IP .*\.ts" "$TMP/http.log"; then
  echo "error: $NAME never fetched the stream from $URLHOST:$PORT" >&2
  echo "       the host firewall may be dropping inbound connections from $IP" >&2
  exit 1
fi

echo "casting $GEOM to $NAME ($IP); ctrl-c to stop"
wait "$REC"
