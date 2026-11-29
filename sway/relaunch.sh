#!/bin/bash

# launches an app in the sway session on a remote host over ssh: unlocks the
# screen (if locked), starts the app with gtk-launch, waits for its window,
# then relocks the screen with the same lock script that locked it
#
# usage: relaunch.sh <host> <app>
#
#   app is a desktop file id, e.g. com.anthropic.Claude for claude desktop
#
# everything runs over a single ssh connection, so a host behind 2fa (duo)
# only asks once

set -e

if [ $# -ne 2 ]; then
  echo "usage: $(basename "$0") <host> <app>" >&2
  exit 1
fi

HOST=$1 APP=$2

ssh "$HOST" bash -s -- "$APP" <<'EOF'
set -e

APP=$1
WAIT=30

export XDG_RUNTIME_DIR=/run/user/$(id -u)
export SWAYSOCK=$(ls "$XDG_RUNTIME_DIR"/sway-ipc.*.sock 2>/dev/null | head -1)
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

# launch, then wait for a window whose app_id or class matches the app
(set -x;
  swaymsg -q "exec gtk-launch $APP"
)
for i in $(seq $((WAIT * 2))); do
  if swaymsg -t get_tree -r | jq -e --arg a "$APP" --arg c "$CLASS" '
      [..|select(.pid?)|(.app_id // .window_properties.class // "")
        |ascii_downcase|select(. == ($a|ascii_downcase) or ($c != "" and . == ($c|ascii_downcase)))]
      |length > 0' >/dev/null; then
    echo "$APP window is up on $(hostname)"
    exit 0
  fi
  sleep 0.5
done
echo "warning: no $APP window on $(hostname) after ${WAIT}s" >&2
exit 1
EOF
