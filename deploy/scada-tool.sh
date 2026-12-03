#!/bin/sh
# scada-tool — værktøjskassen til vedligeholdelse af serveren (status, diagnose, log, start/stop, opdatering, backup, brugere).
# Installeres af install.sh som /usr/local/sbin/scada-tool. Virker uden at web-siden kører. Se `scada-tool --help`.
#
#   scada-tool status | check | logs | start | stop | restart | update … | backup … | user … | config | maint …
#
# Kræver root (su -c … eller sudo). Alt der ændrer noget, spørger først (eller kræv --yes) og logges i systemloggen.
set -eu
# Rod-værktøj: faste stier og en fast PATH (ikke den kaldende brugers — su -c uden "-" beholder den), ingen arvede Python-variabler
PATH=/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin
export PATH
unset PYTHONPATH PYTHONHOME PYTHONSTARTUP
ENVFILE=/etc/hypervisionplc-scada.env
APP=/opt/hypervisionplc-scada
export ENVFILE
case "${1:-}" in
    ""|-h|--help|help) ;;
    *) [ "$(id -u)" -eq 0 ] || { echo "scada-tool skal køres som root (su -c 'scada-tool …' eller sudo)." >&2; exit 1; } ;;
esac
if [ -r "$ENVFILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENVFILE"
    set +a
fi
cd "$APP/backend"
# Død venv (typisk efter en OS-opgradering: venv'ens python peger på en fortolker, der er væk): værktøjet bruger kun standardbiblioteket,
# så diagnosen (check) og genskabelsen (repair-venv) kan køre med systemets python3 (DRI-9)
if "$APP/venv/bin/python" -E -c 'import sys' >/dev/null 2>&1; then
    PY="$APP/venv/bin/python"
else
    PY=$(command -v python3 || true)
    if [ -z "$PY" ]; then
        echo "Python-miljøet i $APP/venv virker ikke, og python3 findes ikke — installér Python 3.13 (apt install python3 python3-venv)." >&2
        exit 1
    fi
    echo "BEMÆRK: Python-miljøet i $APP/venv virker ikke (OS-opgradering?) — scada-tool kører med systemets python3. Genskab: scada-tool repair-venv" >&2
fi
exec "$PY" -E -m app.tool "$@"
