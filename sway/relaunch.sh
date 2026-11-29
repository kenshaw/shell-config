#!/bin/bash

# launches an app in the sway session on a remote host over ssh: unlocks the
# screen (if locked), starts the app with gtk-launch, focuses its window, and
# relocks the screen with the same lock script that locked it
#
# for claude desktop it can also target a profile, and open a named claude
# code session and wake it by typing a message into it (sending a message is
# what brings a session's remote control back online after a crash)
#
# everything runs over a single ssh connection, so a host behind 2fa (duo)
# only asks once

set -e

usage() {
  cat <<END
usage: $(basename "$0") [-p profile] [-s session] [-m message] [-n] <host> [app]

  app          desktop file id to launch (default: com.anthropic.Claude, or
               com.anthropic.Claude-<profile> with -p)
  -p profile   claude desktop profile, as in claude-desktop --profile=<profile>
  -s session   open the claude code session with this title and wake it
  -m message   message to wake the session with (default: "$MESSAGE")
  -n           open and focus the session, but don't send the message
  -h           show this help

examples:
  $(basename "$0") ken-desktop-trim
  $(basename "$0") -s ivy ken-desktop-trim
  $(basename "$0") -p ken -s shell-config-2 -m "the app restarted, carry on" ken-desktop-trim
  $(basename "$0") ken-desktop-trim org.mozilla.firefox
END
}

PROFILE= SESSION= DRYRUN=
MESSAGE="Wake-up ping: the desktop app was relaunched. Please resume where you left off."

while getopts p:s:m:nh opt; do
  case $opt in
    p) PROFILE=$OPTARG ;;
    s) SESSION=$OPTARG ;;
    m) MESSAGE=$OPTARG ;;
    n) DRYRUN=1 ;;
    h) usage; exit 0 ;;
    *) usage >&2; exit 1 ;;
  esac
done
shift $((OPTIND - 1))

if [ $# -lt 1 ] || [ $# -gt 2 ]; then
  usage >&2
  exit 1
fi

HOST=$1 APP=$2
if [ -n "$APP" ] && [ -n "$PROFILE$SESSION" ]; then
  echo "error: -p and -s only apply to claude desktop, not $APP" >&2
  exit 1
fi
if [ -z "$APP" ]; then
  APP=com.anthropic.Claude${PROFILE:+-$PROFILE}
fi
DATA=Claude${PROFILE:+-$PROFILE}

# newlines would be typed as return and send the message early
MESSAGE=${MESSAGE//$'\n'/ }

ssh "$HOST" "bash -s -- $(printf '%q ' "$APP" "$DATA" "$SESSION" "$MESSAGE" "$DRYRUN")" <<'EOF'
set -e

APP=$1 DATA=$HOME/.config/$2 SESSION=$3 MESSAGE=$4 DRYRUN=$5
WAIT=30

export XDG_RUNTIME_DIR=/run/user/$(id -u)
export SWAYSOCK=$(ls "$XDG_RUNTIME_DIR"/sway-ipc.*.sock 2>/dev/null | head -1)
export WAYLAND_DISPLAY=$(ls "$XDG_RUNTIME_DIR" | grep -E '^wayland-[0-9]+$' | head -1)
if [ -z "$SWAYSOCK" ]; then
  echo "error: no sway session on $(hostname)" >&2
  exit 1
fi

# find the app's desktop file, and the window class it declares (if any)
DESKTOP=
for dir in ${XDG_DATA_HOME:-$HOME/.local/share} ${XDG_DATA_DIRS:-/usr/local/share:/usr/share} /var/lib/flatpak/exports/share; do
  for d in ${dir//:/ }; do
    if [ -f "$d/applications/$APP.desktop" ]; then
      DESKTOP=$d/applications/$APP.desktop
      break 2
    fi
  done
done
if [ -z "$DESKTOP" ]; then
  echo "error: no desktop file for $APP on $(hostname)" >&2
  exit 1
fi
CLASS=$(sed -n 's/^StartupWMClass=//p' "$DESKTOP" | head -1)

# find the session (by title, most recently active first) before touching
# the screen, so a bad name fails without unlocking anything
URL= ID= LOG=$DATA/logs/main.log
if [ -n "$SESSION" ]; then
  ID=$(
    find "$DATA/claude-code-sessions" -name 'local_*.json' -exec \
      jq -r --arg s "$SESSION" '
        select((.isArchived|not) and ((.title // "")|ascii_downcase) == ($s|ascii_downcase))
        |[(.lastActivityAt // 0), .sessionId]|@tsv' {} + 2>/dev/null \
      | sort -rn | head -1 | cut -f2
  )
  if [ -z "$ID" ]; then
    echo "error: no session titled \"$SESSION\" in $DATA on $(hostname)" >&2
    exit 1
  fi
  URL=claude://claude.ai/epitaxy/$ID
  echo "session \"$SESSION\" is $ID"
fi

# the con_id of the app's first window, if it has one
window() {
  swaymsg -t get_tree -r | jq -r --arg a "$APP" --arg c "$CLASS" '
    [..|select(.pid?)|select((.app_id // .window_properties.class // "")|ascii_downcase
      |. == ($a|ascii_downcase) or ($c != "" and . == ($c|ascii_downcase)))|.id][0] // empty'
}

# the session the app last reported focusing
focused() {
  grep -oE 'setFocusedSession: sessionId=[^ ]+' "$LOG" 2>/dev/null | tail -1 | cut -d= -f2
}

# unlock, remembering the lock script that started the locker (lock.sh or
# lock-simple.sh); SIGUSR1 unlocks cleanly, while killing the locker any other
# way leaves sway locked with a blank screen
LOCK=
LOCKER=$(pgrep -o -x 'swaylock|swaylock-plugin' || true)
if [ -n "$LOCKER" ]; then
  LOCK=$(ps -o args= -p "$(ps -o ppid= -p "$LOCKER")" | awk '{print $NF}')
  case "$LOCK" in
    */lock*.sh) ;;
    *) LOCK=$HOME/src/shell-config/sway/lock-simple.sh ;;
  esac
  # relock no matter how this script exits (including a dropped connection)
  trap '(set -x; swaymsg -q "exec $LOCK")' EXIT
  trap 'exit 1' HUP INT TERM
  (set -x;
    pkill -USR1 -x 'swaylock|swaylock-plugin'
  )
  for i in $(seq 20); do
    pgrep -x 'swaylock|swaylock-plugin' >/dev/null || break
    sleep 0.25
  done
  swaymsg -q 'output * power on'
fi

# launch (or, when already running, hand the session link to the running
# instance), then wait for the window and focus it
(set -x;
  swaymsg -q "exec gtk-launch $APP${URL:+ $URL}"
)
CON=
for i in $(seq $((WAIT * 2))); do
  CON=$(window)
  [ -n "$CON" ] && break
  sleep 0.5
done
if [ -z "$CON" ]; then
  echo "error: no $APP window on $(hostname) after ${WAIT}s" >&2
  exit 1
fi
swaymsg -q "[con_id=$CON] focus"
echo "$APP window is up on $(hostname)"

[ -z "$SESSION" ] && exit 0

# wake the session by typing into its prompt, but only once the app reports
# the session focused, so the message can't land in another session
for i in $(seq $((WAIT * 2))); do
  [ "$(focused)" = "$ID" ] && break
  sleep 0.5
done
if [ "$(focused)" != "$ID" ]; then
  echo "error: \"$SESSION\" did not take focus after ${WAIT}s, not sending" >&2
  exit 1
fi
if [ -n "$DRYRUN" ]; then
  echo "\"$SESSION\" is focused, not sending (-n)"
  exit 0
fi
sleep 1
swaymsg -q "[con_id=$CON] focus"
printf '%s' "$MESSAGE" | wtype -
sleep 0.3
wtype -k Return
# let the app take the message before the screen relocks
sleep 1
echo "sent \"$SESSION\": $MESSAGE"
EOF
