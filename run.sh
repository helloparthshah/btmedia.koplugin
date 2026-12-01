#!/bin/sh
# Starts or stops the Media remote service.
#   run.sh start <koreader-pid> [--demo] [--audio]
#   run.sh stop
#   run.sh status
# The bundled Python is started through its own loader and libraries
# (runtime/lib), so it doesn't depend on the Kindle's system libraries.

DIR="$(cd "$(dirname "$0")" && pwd)"
RT="$DIR/runtime"
DATA="$DIR/data"
PIDFILE="$DATA/service.pid"
LOG="$DATA/service.log"
PORT=47321

mkdir -p "$DATA"

running() {
    [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null
}

case "$1" in
start)
    if running; then
        echo "already running"
        exit 0
    fi
    PARENT="${2:-0}"
    shift 2 2>/dev/null || shift $#
    EXTRA="$*"     # --demo, --audio
    # the loader finds every library in runtime/lib; Python finds its
    # standard library and packages from PYTHONHOME
    if [ -n "$BTMEDIA_PYTHON" ]; then
        # desktop testing: a host Python with bumble installed
        PYTHONUNBUFFERED=1 "$BTMEDIA_PYTHON" "$DIR/daemon/main.py" \
            --port "$PORT" --data-dir "$DATA" --parent-pid "$PARENT" --log "$LOG" $EXTRA \
            >"$DATA/stdout.log" 2>&1 &
    else
        PYTHONHOME="$RT/usr" PYTHONPATH="$RT/usr/lib/packages.zip" PYTHONUNBUFFERED=1 \
            "$RT/lib/ld-linux-armhf.so.3" --library-path "$RT/lib" \
            "$RT/usr/bin/python3.12" "$DIR/daemon/main.py" \
            --port "$PORT" --data-dir "$DATA" --parent-pid "$PARENT" --log "$LOG" $EXTRA \
            >"$DATA/stdout.log" 2>&1 &
    fi
    echo $! >"$PIDFILE"
    echo "started $!"
    ;;
stop)
    if running; then
        kill "$(cat "$PIDFILE")"
        # give it time to hand Bluetooth back to the Kindle
        i=0
        while running && [ $i -lt 20 ]; do sleep 0.5; i=$((i + 1)); done
    fi
    rm -f "$PIDFILE"
    echo "stopped"
    ;;
status)
    if running; then echo "running $(cat "$PIDFILE")"; else echo "stopped"; fi
    ;;
*)
    echo "usage: $0 start <koreader-pid> [--demo] | stop | status"
    exit 1
    ;;
esac
