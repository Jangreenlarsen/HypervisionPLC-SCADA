#!/bin/sh
# systemctl-attrap til CI-containeren (ingen systemd som PID 1) — lægges som /usr/local/sbin/systemctl af .github/ci/ota-test.sh.
# Står først i PATH for install.sh, apply-update.sh, recover.sh og scada-tool (alle har /usr/local/sbin forrest).
#
# Kun SCADA-tjenesten simuleres realistisk: start/restart/stop/try-restart/is-active som hypervisionplc-scada.service — samme
# bruger (scada), WorkingDirectory=/opt/hypervisionplc-scada/backend (gennem symlinket), EnvironmentFile og ExecStart. Alle andre
# enheder (path-enheder, timere, nginx, LLM, opdateringstjenesten) er "ikke aktive", og enable/daemon-reload m.m. gør intet.
S=/run/systemctl-stub
LOG=/var/log/scada-stub.log
APP=/opt/hypervisionplc-scada
mkdir -p "$S"

CMD=""; UNITS=""; QUIET=0
for a in "$@"; do
    case "$a" in
        -q|--quiet) QUIET=1 ;;
        -*) ;;
        *) if [ -z "$CMD" ]; then CMD=$a; else UNITS="$UNITS ${a%.service}"; fi ;;
    esac
done

pid() { cat "$S/$1.pid" 2>/dev/null; }
running() { p=$(pid "$1"); [ -n "$p" ] && kill -0 "$p" 2>/dev/null; }
start_scada() {
    running hypervisionplc-scada && return 0
    (
        set -a
        . /etc/hypervisionplc-scada.env
        set +a
        cd "$APP/backend" || exit 1
        exec setpriv --reuid=scada --regid=scada --init-groups -- "$APP/venv/bin/python" -m app
    ) >> "$LOG" 2>&1 < /dev/null &
    echo "$!" > "$S/hypervisionplc-scada.pid"
    echo "stub: startede hypervisionplc-scada (pid $!) fra $(readlink -f "$APP")" >> "$LOG"
}
stop_scada() {
    p=$(pid hypervisionplc-scada)
    [ -n "$p" ] || return 0
    kill "$p" 2>/dev/null
    i=0
    while kill -0 "$p" 2>/dev/null && [ "$i" -lt 30 ]; do sleep 1; i=$((i + 1)); done
    kill -9 "$p" 2>/dev/null
    rm -f "$S/hypervisionplc-scada.pid"
    echo "stub: stoppede hypervisionplc-scada (pid $p)" >> "$LOG"
}

case "$CMD" in
    # STUB_SYSTEM_STATE=starting simulerer opstarten (recover.sh's boot-vej)
    is-system-running) echo "${STUB_SYSTEM_STATE:-running}"; exit 0 ;;
    start|restart|try-restart|stop|is-active) ;;
    *) exit 0 ;;          # daemon-reload, enable, disable, reload, status, show …
esac
RC=0
for u in $UNITS; do
    if [ "$u" != hypervisionplc-scada ]; then
        [ "$CMD" = is-active ] && { [ "$QUIET" -eq 1 ] || echo inactive; RC=3; }
        continue
    fi
    case "$CMD" in
        start) start_scada ;;
        restart) stop_scada; start_scada ;;
        try-restart) if running "$u"; then stop_scada; start_scada; fi ;;
        stop) stop_scada ;;
        is-active)
            if running "$u"; then [ "$QUIET" -eq 1 ] || echo active
            else [ "$QUIET" -eq 1 ] || echo inactive; RC=3; fi ;;
    esac
done
exit "$RC"
