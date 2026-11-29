#!/bin/bash

# launches an app in the sway session on a remote host over ssh: unlocks the
# screen (if locked), starts the app with gtk-launch, focuses its window, and
# relocks the screen with the same lock script that locked it
#
# for claude desktop it can also target a profile, and open a claude code
# session and wake it by typing a message into it (sending a message is what
# brings a session's remote control back online after a crash); with -p and
# no -s, it shows a numbered menu of the profile's sessions to pick from
#
# the ssh connection is shared between calls (control master), so a host
# behind 2fa (duo) only asks once

set -e

NAME=$(basename "$0")
LONG_MESSAGE="Wake-up ping: the desktop app was relaunched. Please resume where you left off."
PROFILE_MESSAGE=wake

usage() {
  cat <<END
usage: $NAME [-p profile] [-s session] [-m message] [-n] <host> [app]

  app          desktop file id to launch (default: com.anthropic.Claude, or
               com.anthropic.Claude-<profile> with -p)
  -p profile   claude desktop profile, as in claude-desktop --profile=<profile>
               ("default" for the default profile); without -s, shows a
               numbered menu of the profile's sessions to pick from
  -s session   open the claude code session with this title (or local_ id)
               and wake it
  -m message   message to wake the session with (default: "$PROFILE_MESSAGE" with
               -p, otherwise "$LONG_MESSAGE")
  -n           open and focus the session, but don't send the message
  -h           show this help

examples:
  $NAME ken-desktop-trim
  $NAME -p ken ken-desktop-trim
  $NAME -p default -n ken-desktop-trim
  $NAME -s ivy ken-desktop-trim
  $NAME -p ken -s shell-config-2 -m "the app restarted, carry on" ken-desktop-trim
  $NAME ken-desktop-trim org.mozilla.firefox
END
}

PROFILE= SESSION= MESSAGE= DRYRUN= HAVE_PROFILE=

while getopts p:s:m:nh opt; do
  case $opt in
    p) PROFILE=$OPTARG HAVE_PROFILE=1 ;;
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
if [ -n "$APP" ] && [ -n "$HAVE_PROFILE$SESSION" ]; then
  echo "error: -p and -s only apply to claude desktop, not $APP" >&2
  exit 1
fi
[ "$PROFILE" = default ] && PROFILE=
if [ -z "$APP" ]; then
  APP=com.anthropic.Claude${PROFILE:+-$PROFILE}
fi
DATA=Claude${PROFILE:+-$PROFILE}

if [ -z "$MESSAGE" ]; then
  if [ -n "$HAVE_PROFILE" ]; then
    MESSAGE=$PROFILE_MESSAGE
  else
    MESSAGE=$LONG_MESSAGE
  fi
fi
# newlines would be typed as return and send the message early
MESSAGE=${MESSAGE//$'\n'/ }

# share one connection between the menu's listing and the launch
SSH=(
  ssh
  -o ControlMaster=auto
  -o "ControlPath=$HOME/.ssh/cm-relaunch-%C"
  -o ControlPersist=60
)

# runs the remote script below with the given arguments
remote() {
  "${SSH[@]}" "$HOST" "bash -s -- $(printf '%q ' "$@")" <<< "$REMOTE"
}

read -r -d '' REMOTE <<'EOF' || true
set -e

MODE=$1 APP=$2 DATA=$HOME/.config/$3 SESSION=$4 MESSAGE=$5 DRYRUN=$6
WAIT=30

# claude code sessions in the profile that aren't archived, most recently
# active first, as: id, title, last active, folder
sessions() {
  find "$DATA/claude-code-sessions" -name 'local_*.json' -exec \
    jq -r --arg home "$HOME" '
      select(.isArchived|not)
      |[(.lastActivityAt // 0), .sessionId, (.title // "(untitled)"),
        ((.lastActivityAt // 0)/1000|localtime|strftime("%Y-%m-%d %H:%M")),
        ((.cwd // "")|if startswith($home) then "~" + .[($home|length):] else . end)]
      |@tsv' {} + 2>/dev/null \
    | sort -rn | cut -f2-
}

if { [ "$MODE" = list ] || [ -n "$SESSION" ]; } && [ ! -d "$DATA/claude-code-sessions" ]; then
  echo "error: no claude profile at $DATA on $(hostname)" >&2
  exit 1
fi

if [ "$MODE" = list ]; then
  sessions
  exit 0
fi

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

# find the session (by id, or by title, most recently active first) before
# touching the screen, so a bad name fails without unlocking anything
URL= ID= TITLE= LOG=$DATA/logs/main.log
if [ -n "$SESSION" ]; then
  IFS=$'\t' read -r ID TITLE < <(
    sessions | awk -F'\t' -v s="$SESSION" '
      $1 == s || tolower($2) == tolower(s) { print $1 "\t" $2; exit }'
  ) || true
  if [ -z "$ID" ]; then
    echo "error: no session \"$SESSION\" in $DATA on $(hostname)" >&2
    exit 1
  fi
  URL=claude://claude.ai/epitaxy/$ID
  echo "session \"$TITLE\" is $ID"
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
  echo "error: \"$TITLE\" did not take focus after ${WAIT}s, not sending" >&2
  exit 1
fi
if [ -n "$DRYRUN" ]; then
  echo "\"$TITLE\" is focused, not sending (-n)"
  exit 0
fi
sleep 1
swaymsg -q "[con_id=$CON] focus"
printf '%s' "$MESSAGE" | wtype -
sleep 0.3
wtype -k Return
# let the app take the message before the screen relocks
sleep 1
echo "sent \"$TITLE\": $MESSAGE"
EOF

# with -p and no -s, pick the session from a numbered menu
if [ -n "$HAVE_PROFILE" ] && [ -z "$SESSION" ]; then
  if [ ! -t 0 ]; then
    echo "error: no -s given and no terminal to show the session menu on" >&2
    exit 1
  fi
  LIST=$(remote list "$APP" "$DATA")
  if [ -z "$LIST" ]; then
    echo "error: no sessions in the ${PROFILE:-default} profile on $HOST" >&2
    exit 1
  fi
  IDS=() TITLES=()
  echo "claude sessions (${PROFILE:-default} profile) on $HOST:"
  printf '  %3s) %s\n' 0 "(none, just open the window)"
  while IFS=$'\t' read -r id title when dir; do
    IDS+=("$id") TITLES+=("$title")
    printf '  %3d) %-32s  %s  %s\n' ${#IDS[@]} "${title:0:32}" "$when" "$dir"
  done <<< "$LIST"
  while true; do
    if ! read -r -p "session to wake [1-${#IDS[@]}, 0 for none, q to quit]: " pick; then
      echo
      exit 1
    fi
    case $pick in
      q|Q) exit 0 ;;
      0) break ;;
    esac
    if [[ $pick =~ ^[0-9]+$ ]] && [ "$pick" -ge 1 ] && [ "$pick" -le ${#IDS[@]} ]; then
      SESSION=${IDS[pick - 1]}
      echo "waking \"${TITLES[pick - 1]}\" with \"$MESSAGE\"${DRYRUN:+ (dry run)}"
      break
    fi
    echo "pick a number from 0 to ${#IDS[@]}" >&2
  done
fi

remote launch "$APP" "$DATA" "$SESSION" "$MESSAGE" "$DRYRUN"
