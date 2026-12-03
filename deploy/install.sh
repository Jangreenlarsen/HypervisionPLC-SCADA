#!/bin/sh
# Installér/opdatér HypervisionPLC SCADA på Debian / Raspberry Pi OS. Køres som root
# fra roden af en udpakket kopi af repoet:
#   sh deploy/install.sh [--with-mock-plc] [--with-nginx <hostnavn> [ip]] [--update] [--hw <profil>]
# --hw: hardwareprofil (pi4, lille, pi5, vm-8, vm-16, vm-32) — afgør om LLM-hjælperen kan slås til. Uden: foreslås ud fra maskinen
#       og kan rettes under System › Hjælper.
# --update: bruges af OTA-opdateringen — springer apt over (virker uden internet: bibliotekerne installeres fra hjulene i pakken).
# --with-nginx: nginx med TLS foran SCADA (selvsigneret certifikat hvis intet findes) og Secure-cookie.
#
# Kræver Debian 13 (trixie) / Raspberry Pi OS trixie, 64-bit, med Python 3.13 — ellers afvises installationen, FØR noget røres.
#
# - kode:  /opt/hypervisionplc-scada → symlink til /opt/hypervisionplc-scada-releases/<version>-b<build> (DRI-1). Hver version bygges
#          færdig i sin egen mappe (kode + venv fra hjulene i pakken + compileall), mens den gamle kører; først derefter skiftes
#          symlinket atomisk. `previous` i release-mappen peger på den forrige version (tilbagerulning). Der beholdes 2 versioner.
#          `.ok` i en release-mappe = versionen har svaret på /api/health (skrives af opdateringshjælperen, ellers af install.sh).
# - data:  /var/lib/hypervisionplc-scada (bevares: database + secrets.json)
# - konfig: /etc/hypervisionplc-scada.env (oprettes kun hvis den ikke findes)
#
# Kaldt af den nye opdateringshjælper (SCADA_OTA_HELPER=2) gør install.sh ikke selv sundhedstjek, .ok og oprydning — det gør hjælperen.
# Exit 3: platformen eller pakken understøttes ikke; exit 4: for lidt diskplads. I begge tilfælde er intet ændret.
set -eu
export PATH="/usr/local/sbin:/usr/sbin:/sbin:$PATH"

APP=/opt/hypervisionplc-scada
REL=/opt/hypervisionplc-scada-releases
DATA=/var/lib/hypervisionplc-scada
ENVFILE=/etc/hypervisionplc-scada.env
SRC=$(cd "$(dirname "$0")/.." && pwd)
OTA_HELPER=${SCADA_OTA_HELPER:-}
MIN_FREE_KB=1048576          # 1 GB ledig på /opt før en ny version bygges (to versioner + en under opbygning)
HEALTH_WAIT_S=240
STABLE_S=15                  # to sunde svar med så mange sekunder imellem, før en version godkendes (.ok)
# Kun til test (CI): grænserne kan sættes i root's eget miljø — systemd-enhederne sætter dem aldrig
case "${SCADA_MIN_FREE_KB:-}" in ''|*[!0-9]*) ;; *) MIN_FREE_KB=$SCADA_MIN_FREE_KB ;; esac
case "${SCADA_HEALTH_WAIT_S:-}" in ''|*[!0-9]*) ;; *) HEALTH_WAIT_S=$SCADA_HEALTH_WAIT_S ;; esac
case "${SCADA_STABLE_S:-}" in ''|*[!0-9]*) ;; *) STABLE_S=$SCADA_STABLE_S ;; esac
WITH_MOCK=0
UPDATE=0
NGINX_HOST=""
NGINX_IP=""
HW=""
while [ $# -gt 0 ]; do
    case "$1" in
        --with-mock-plc) WITH_MOCK=1 ;;
        --update) UPDATE=1 ;;
        --with-nginx) NGINX_HOST=${2:?--with-nginx kræver et hostnavn}; shift
                      case "${2:-}" in --*|"") ;; *) NGINX_IP=$2; shift ;; esac ;;
        --hw) HW=${2:?--hw kræver en profil (pi4, lille, pi5, vm-8, vm-16, vm-32)}; shift
              case "$HW" in pi4|lille|pi5|vm-8|vm-16|vm-32) ;; *) echo "Ukendt hardwareprofil: $HW" >&2; exit 2 ;; esac ;;
        *) echo "Ukendt parameter: $1" >&2; exit 2 ;;
    esac
    shift
done

# ---------------------------------------------------------------- platformtjek FØRST: intet er rørt, hvis maskinen ikke passer
refuse() { echo "FEJL: $*" >&2; echo "Intet er ændret." >&2; exit 3; }
echo "== Platform"
case "$(uname -m)" in
    x86_64|aarch64) ;;
    *) refuse "Arkitekturen $(uname -m) understøttes ikke — SCADA kræver 64-bit (x86_64 eller aarch64, fx Raspberry Pi OS Lite 64-bit)." ;;
esac
# En 64-bit kerne med 32-bit styresystem (fx Raspberry Pi OS 32-bit på en Pi 4/5) melder aarch64 i uname — pakkearkitekturen afgør
DARCH=$(dpkg --print-architecture 2>/dev/null || echo "")
case "$DARCH" in
    amd64|arm64|"") ;;
    *) refuse "Styresystemet er $DARCH (32-bit) — SCADA kræver et 64-bit styresystem (amd64 eller arm64, fx Raspberry Pi OS Lite 64-bit)." ;;
esac
if command -v python3 >/dev/null 2>&1; then
    PYV=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "ukendt")
    [ "$PYV" = "3.13" ] || refuse "Python $PYV er installeret — SCADA kræver Python 3.13 (Debian 13 trixie / Raspberry Pi OS trixie). Debian 12 (bookworm) understøttes ikke længere: opgradér styresystemet først."
elif [ "$UPDATE" -eq 1 ]; then
    refuse "python3 findes ikke — SCADA kræver Python 3.13 (Debian 13 trixie / Raspberry Pi OS trixie)."
else
    CODENAME=$(sed -n 's/^VERSION_CODENAME=//p' /etc/os-release 2>/dev/null | tr -d '"' | head -n 1)
    [ "$CODENAME" = trixie ] || refuse "Styresystemet er '${CODENAME:-ukendt}' — SCADA kræver Debian 13 (trixie) / Raspberry Pi OS trixie med Python 3.13."
fi
[ -f "$SRC/backend/requirements.lock" ] || refuse "Pakken mangler backend/requirements.lock (de låste biblioteker)."
if [ -d "$SRC/wheels" ]; then
    WHEELS=1
elif [ "$UPDATE" -eq 1 ]; then
    refuse "Pakken mangler wheels/ (bibliotekerne til installation uden internet) — byg den med deploy/make-package.sh."
else
    WHEELS=0         # fx en git-kopi: de låste versioner hentes fra PyPI (stadig kontrolleret mod SHA256 i låsefilen)
fi

if [ "$(id -u)" -ne 0 ]; then
    echo "Skal køres som root" >&2
    exit 1
fi

# ---------------------------------------------------------------- release-mapper (DRI-1)
# Navnene kommer fra root-ejede version.json (pakken er kontrolleret af hjælperen) og valideres alligevel med et fast mønster.
# >>> releases (blokken testes for sig: .github/ci/ota-test.sh og lokalt i WSL)
NAME_RE='^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(\.[0-9]{1,4})?-b[0-9]{1,6}(\.r[0-9]{1,2})?$'
valid_name() { printf '%s\n' "$1" | grep -Eq "$NAME_RE"; }
# version.json → <version>-b<build> (tomt, hvis den ikke kan læses eller har et ugyldigt format)
name_from() {
    v=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$1" 2>/dev/null | head -n 1)
    b=$(sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' "$1" 2>/dev/null | head -n 1)
    if printf '%s\n' "$v-b$b" | grep -Eq '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(\.[0-9]{1,4})?-b[0-9]{1,6}$'; then printf '%s' "$v-b$b"; fi
    return 0
}
# Release-navnet et symlink peger på — kun et gyldigt navn på en rigtig mappe i $REL, ellers tomt
link_name() {
    if [ -L "$1" ]; then
        n=$(readlink "$1"); n=${n##*/}
        if valid_name "$n" && [ -d "$REL/$n" ] && [ ! -L "$REL/$n" ]; then printf '%s' "$n"; fi
    fi
    return 0
}
# Atomisk skift: nyt symlink ved siden af, derefter rename(2) oven på det gamle
switch_app() { ln -sfn "$REL/$1" "$APP.lnk" && mv -T "$APP.lnk" "$APP"; }
set_previous() { ln -sfn "$1" "$REL/.previous.lnk" && mv -T "$REL/.previous.lnk" "$REL/previous"; }
# Ryd gamle versioner: aldrig den aktuelle, den forrige eller $1 (den der bygges)
prune_releases() {
    keep_c=$(link_name "$APP"); keep_p=$(link_name "$REL/previous")
    for d in "$REL"/*; do
        [ -d "$d" ] && [ ! -L "$d" ] || continue
        n=${d##*/}
        valid_name "$n" || continue
        [ "$n" = "$keep_c" ] || [ "$n" = "$keep_p" ] || [ "$n" = "${1:-}" ] && continue
        echo "Rydder gammel version $n"
        rm -rf "$d"
    done
    return 0
}
# 0 hvis tjenesten svarer sundt på /api/health?deep=1 (503 = ikke sund; en gammel version ignorerer parameteren) og melder version og build
health() {
    PORT=$(sed -n 's/^SCADA_PORT=//p' "$ENVFILE" 2>/dev/null | head -n 1)
    "$REL/$NEW/venv/bin/python" -E - "${PORT:-8000}" "$1" "$2" <<'PY'
import json, sys, urllib.request
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/api/health?deep=1", timeout=3) as r:
        data = json.load(r)
except Exception:
    sys.exit(1)
sys.exit(0 if data.get("status") == "ok" and data.get("version") == sys.argv[2] and data.get("build") == sys.argv[3] else 1)
PY
}
# Skiftet (tjenesten er stoppet): overgang fra en almindelig programmappe, previous, derefter symlinket
SWITCHED=0; FINISHED=0; OLD=""
do_switch() {
    OLD=$CUR
    if [ -n "$LEGACY" ]; then
        # Overgang fra en almindelig programmappe (før v6.30.0): den kørende version bliver release-mappe nr. 1. Den har kørt og er
        # godkendt — .ok skrives FØR flytningen, så genopretningen finder den, hvis strømmen går mellem mv og symlinket.
        echo "Overgang: $APP flyttes til $REL/$LEGACY"
        : > "$APP/.ok"
        sync
        mv -T "$APP" "$REL/$LEGACY"
        OLD=$LEGACY
    fi
    sync                                   # den nye version skal ligge på disken, før symlinket peger på den
    if [ -n "$OLD" ] && [ "$OLD" != "$NEW" ]; then set_previous "$OLD"; fi
    switch_app "$NEW"
    SWITCHED=1
    sync
    echo "Aktuel version: $NEW${OLD:+ (forrige: $OLD)}"
}
# EXIT-fælde: fejler noget efter skiftet (også et manglende svar fra den nye version), og står den NYE opdateringshjælper ikke bag
# os (manuel kørsel, eller overgangen, hvor den GAMLE hjælper kalder os), skifter install.sh selv tilbage til den forrige version og
# fjerner den nye release-mappe. Så rammer den gamle hjælpers tilbagerulning (kopien i $APP.prev ind i $APP) den gamle version
# (samme kode — harmløst), og den nye release-mappe blandes aldrig med gammel kode. Med den nye hjælper ruller den selv tilbage.
revert_switch() {
    rc=$?
    trap - EXIT
    if [ "$SWITCHED" -eq 1 ] && [ "$FINISHED" -eq 0 ] && [ "$OTA_HELPER" != 2 ] && [ -n "$OLD" ] && [ -d "$REL/$OLD" ]; then
        set +e
        echo "FEJL: installationen af $NEW fejlede efter skiftet — skifter tilbage til $OLD" >&2
        systemctl stop hypervisionplc-scada 2>/dev/null
        switch_app "$OLD"
        if [ -n "$PREV" ] && [ "$PREV" != "$OLD" ] && [ -d "$REL/$PREV" ]; then set_previous "$PREV"; else rm -f "$REL/previous"; fi
        sync
        [ -f "$REL/$NEW/.ok" ] || rm -rf "${REL:?}/$NEW"
        systemctl restart hypervisionplc-scada 2>/dev/null
        echo "Aktuel version: $OLD — $NEW er fjernet" >&2
        [ "$rc" -ne 0 ] || rc=1
    fi
    exit "$rc"
}
# <<< releases

NEWV=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$SRC/version.json" | head -n 1)
NEWB=$(sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' "$SRC/version.json" | head -n 1)
BASE=$(name_from "$SRC/version.json")
[ -n "$BASE" ] || refuse "version.json i pakken har et ugyldigt format."
[ ! -e "$APP" ] || [ -L "$APP" ] || [ -d "$APP" ] || refuse "$APP findes, men er hverken en mappe eller et symlink."
[ ! -L "$REL" ] || refuse "$REL er et symlink."
install -d -o root -g root -m 0755 "$REL"
CUR=$(link_name "$APP")
PREV=$(link_name "$REL/previous")
LEGACY=""            # navnet, en almindelig programmappe (fra før v6.30.0) får i $REL ved overgangen
if [ -d "$APP" ] && [ ! -L "$APP" ]; then
    LEGACY=$(name_from "$APP/version.json")
    LEGACY=${LEGACY:-0.0.0-b0}
fi
# Navnet på den nye version: <version>-b<build>; er det den aktuelle/forrige/den gamle mappe (geninstallation), så .r1, .r2 …
NEW=$BASE
i=0
while [ "$NEW" = "$CUR" ] || [ "$NEW" = "$PREV" ] || [ "$NEW" = "$LEGACY" ]; do
    i=$((i + 1))
    [ "$i" -le 99 ] || refuse "Ingen ledige navne til $BASE i $REL."
    NEW="$BASE.r$i"
done
if [ -n "$LEGACY" ]; then         # også den gamle mappes navn skal være frit (en rest fra et afbrudt forsøg ryddes)
    [ "$LEGACY" = "$CUR" ] || [ "$LEGACY" = "$PREV" ] || rm -rf "${REL:?}/$LEGACY"
fi

echo "== Plads"
prune_releases ""
FREE_KB=$(df -Pk "$REL" 2>/dev/null | awk 'NR == 2 { print $4 }')
if [ -n "$FREE_KB" ] && [ "$FREE_KB" -lt "$MIN_FREE_KB" ]; then
    echo "FEJL: kun $((FREE_KB / 1024)) MB ledig på /opt — der skal være mindst 1 GB til en ny version. Ryd op (scada-maint status) og prøv igen." >&2
    echo "Intet er ændret." >&2
    exit 4
fi

echo "== Pakker"
if [ "$UPDATE" -eq 1 ] && python3 -c 'import venv, ensurepip' 2>/dev/null; then
    echo "(--update: apt springes over)"
else
    apt-get update -qq
    apt-get install -y -qq python3 python3-venv libgomp1 openssl logrotate >/dev/null   # libgomp1: OpenMP til LLM-hjælperen; openssl: signaturkontrol (SIK-4); logrotate: hjælpernes logfiler (DRI-9)
fi
PYV=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "ukendt")
[ "$PYV" = "3.13" ] || refuse "Python $PYV efter installationen af pakkerne — SCADA kræver Python 3.13."

# LLM-hjælperens llama-server kræver OpenMP (libgomp1). Ved OTA (--update) kun hvis den mangler, og uden at fejle offline
if [ "$UPDATE" -eq 1 ] && ! dpkg -s libgomp1 >/dev/null 2>&1; then
    apt-get install -y -qq libgomp1 >/dev/null 2>&1 || echo "BEMÆRK: libgomp1 mangler — LLM-hjælperen kræver 'sudo apt install libgomp1'" >&2
fi

if [ "$UPDATE" -eq 1 ] && ! command -v logrotate >/dev/null 2>&1; then
    apt-get install -y -qq logrotate >/dev/null 2>&1 || echo "BEMÆRK: logrotate mangler — hjælpernes logfiler roteres ikke, før 'sudo apt install logrotate' er kørt" >&2
fi

# Opdateringshjælperen kontrollerer pakkernes signatur med openssl (SIK-4) — uden den afvises alle opdateringer
if ! command -v openssl >/dev/null 2>&1; then
    apt-get install -y -qq openssl >/dev/null 2>&1 || echo "ADVARSEL: openssl mangler — opdateringer afvises, til 'sudo apt install openssl' er kørt" >&2
fi

echo "== Tidssynkronisering og tidsserver (chrony)"
# Ugeprogrammer og trend-oprydning venter på et synkroniseret ur (TID-1): en Pi uden RTC starter med et forkert ur.
# TID-3: chrony er tidstjenesten — den holder maskinens ur OG kan tilbyde tid til PLC'erne (System › Konfiguration › Tid).
# Debian-pakken chrony erstatter systemd-timesyncd (Conflicts), så der kun kører ÉN tidsdæmon. En anden dæmon, som admin selv har
# valgt (ntpsec/ntp/openntpd), røres ikke (chrony ville fjerne den): så kan SCADA ikke tilbyde tid, og Status siger det.
# En admin, der bevidst har slået NTP fra (CanNTP=yes og NTP=no i timedatectl: en tidsdæmon findes, men er slået fra — isoleret anlæg, ur
# sat i hånden), får den ikke slået til igen ved hver OTA. Findes der ingen tidsdæmon, installeres chrony. Uden net (OTA på et offline
# anlæg) fejler installationen af chrony ikke — SCADA kører videre og advarer.
# Har admin en egen tidsserver i systemd-timesyncd (NTP= / FallbackNTP= i /etc/systemd/timesyncd.conf eller .conf.d), flyttes den til
# chrony (/etc/chrony/sources.d/hypervisionplc-timesyncd.sources), så en intern tidsserver ikke tabes ved skiftet. Det meldes.
pkg_installed() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q 'install ok installed'; }
# >>> ntp_import (testes i backend/tests/test_install_ntp_import.py)
# Servere fra systemd-timesyncd: som systemd læser dem — hovedfilen, derefter conf.d i filnavnsorden; den SIDSTE tildeling af NTP= (og af
# FallbackNTP=) gælder, og en tom tildeling nulstiller. Kun gyldige værtsnavne og IPv4-adresser overføres (ikke 0.x, 127.x, 169.254.x,
# multicast/reserveret, oktetter over 255, localhost); højst 8.
timesyncd_servers() {
    for f in ${TSD_FILES:-/etc/systemd/timesyncd.conf /etc/systemd/timesyncd.conf.d/*.conf}; do
        [ -f "$f" ] && cat "$f" && printf '\n'
    done | awk '
        function ok(t,   n, o, i, d) {
            if (tolower(t) == "localhost" || tolower(t) == "localhost.localdomain") return 0
            if (t ~ /^[0-9.]+$/) {
                n = split(t, o, ".")
                if (n != 4) return 0
                for (i = 1; i <= 4; i++) if (o[i] == "" || length(o[i]) > 3 || o[i] + 0 > 255) return 0
                if (o[1] + 0 == 0 || o[1] + 0 == 127 || o[1] + 0 >= 224 || (o[1] + 0 == 169 && o[2] + 0 == 254)) return 0
                return 1
            }
            return (t ~ /^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$/ && t !~ /\.\./) ? 1 : 0
        }
        { line = $0; sub(/^[ \t]+/, "", line); sub(/\r$/, "", line) }
        # systemd lægger flere NTP=/FallbackNTP=-linjer sammen (også på tværs af conf.d-filer); kun en TOM tildeling nulstiller listen
        line ~ /^NTP[ \t]*=/ { sub(/^NTP[ \t]*=[ \t]*/, "", line); ntp = (line == "") ? "" : ntp " " line }
        line ~ /^FallbackNTP[ \t]*=/ { sub(/^FallbackNTP[ \t]*=[ \t]*/, "", line); fb = (line == "") ? "" : fb " " line }
        END {
            n = split(ntp " " fb, a, /[ \t]+/)
            for (i = 1; i <= n; i++) if (a[i] != "" && ok(a[i]) && !(a[i] in seen)) { seen[a[i]] = 1; if (++c <= 8) print a[i] }
        }'
}
import_timesyncd_servers() {
    [ -n "$1" ] || return 0
    dir=${CHRONY_SRC_DIR:-/etc/chrony/sources.d}
    mkdir -p "$dir" || return 0
    { printf '# Overført fra systemd-timesyncd (NTP=/FallbackNTP=) af HypervisionPLC SCADA ved skiftet til chrony\n'
      for s in $1; do printf 'server %s iburst\n' "$s"; done; } > "$dir/hypervisionplc-timesyncd.sources.new" \
        && mv "$dir/hypervisionplc-timesyncd.sources.new" "$dir/hypervisionplc-timesyncd.sources" \
        && echo "BEMÆRK: tidsserveren/-serverne fra systemd-timesyncd er overført til chrony: $(echo $1) ($dir/hypervisionplc-timesyncd.sources)" >&2
}
# <<< ntp_import
OTHER_TIMED=""
for p in ntpsec ntp openntpd; do if pkg_installed "$p"; then OTHER_TIMED=$p; fi; done
if pkg_installed chrony; then
    echo "(chrony er installeret)"
elif [ -n "$OTHER_TIMED" ]; then
    echo "BEMÆRK: $OTHER_TIMED er installeret og bruges som tidstjeneste — chrony installeres ikke (den ville fjerne $OTHER_TIMED). SCADA kan så ikke tilbyde tid til PLC'erne" >&2
elif [ "$(timedatectl show -p CanNTP --value 2>/dev/null)" = yes ] && [ "$(timedatectl show -p NTP --value 2>/dev/null)" = no ]; then
    echo "BEMÆRK: NTP er bevidst slået fra på maskinen (timedatectl set-ntp false) — chrony installeres ikke. Slå NTP til ('timedatectl set-ntp true') og installér chrony ('sudo apt install chrony'), hvis SCADA skal tilbyde tid" >&2
else
    OLD_NTP=$(timesyncd_servers)
    apt-get update -qq -o Acquire::http::Timeout=10 >/dev/null 2>&1 || true
    if apt-get install -y -qq -o Acquire::http::Timeout=10 chrony >/dev/null 2>&1; then
        import_timesyncd_servers "$OLD_NTP"
        systemctl enable -q chrony >/dev/null 2>&1 || true
        systemctl restart chrony >/dev/null 2>&1 || true
        echo "(chrony installeret — erstatter systemd-timesyncd)"
    else
        echo "BEMÆRK: chrony kunne ikke installeres (offline?) — installér den ('sudo apt install chrony'), så SCADA kan tilbyde tid til PLC'erne og uret holdes korrekt" >&2
        if ! pkg_installed systemd-timesyncd; then
            if apt-get install -y -qq -o Acquire::http::Timeout=10 systemd-timesyncd >/dev/null 2>&1; then
                timedatectl set-ntp true >/dev/null 2>&1 || true
            else
                echo "BEMÆRK: systemd-timesyncd mangler — uret holdes først korrekt, når en tidstjeneste er installeret" >&2
            fi
        fi
    fi
fi

echo "== Bruger og mapper"
id scada >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin scada
install -d -o scada -g scada -m 0750 "$DATA"
# SIKKERHED: $DATA og alt under den ejes af tjenesten (scada), som kan lægge symlinks dér. Root må derfor ALDRIG oprette, skrive,
# chown'e eller chmod'e noget under $DATA — det gøres som scada (kan et symlink kun pege på det, scada selv må røre). Kun selve
# $DATA (navnet ligger i /var/lib, ejet af root) oprettes/chown'es af root ovenfor.
# >>> as_scada (testes i backend/tests/test_install_scada_steps.py)
as_scada() {
    if command -v runuser >/dev/null 2>&1; then
        runuser -u scada -- "$@"
    elif command -v setpriv >/dev/null 2>&1; then
        setpriv --reuid=scada --regid=scada --init-groups -- "$@"
    else
        echo "Hverken runuser eller setpriv findes (util-linux) — kan ikke oprette mapper i $DATA som tjenestens bruger" >&2
        exit 1
    fi
}
# Opret en undermappe til tjenesten (som scada; en eksisterende mappe/et symlink røres ikke af root)
scada_dir() { as_scada mkdir -p -m 0750 "$1"; }
# Alle trin herunder er IDEMPOTENTE og må ikke vælte installationen: på en eksisterende installation kan filer og mapper under $DATA være
# ejet af root (den gamle install.sh oprettede dem som root), og scada får så EACCES. En fejl her giver en advarsel — `set -e` må ikke
# stoppe en OTA-opdatering halvvejs (ny hjælper og nye units på plads, men den gamle backend kørende).
# Tom markørfil: oprettes kun, hvis den mangler (en eksisterende, evt. root-ejet fil røres ikke)
scada_marker() { as_scada sh -c '[ -e "$1" ] || : > "$1"' sh "$1"; }
# Skriv stdin til en fil som scada. Findes filen (evt. root-ejet fra en ældre version), fjernes navnet først: scada ejer mappen
scada_write() { as_scada sh -c 'rm -f -- "$1" && cat > "$1"' sh "$1"; }
# Er hardwareprofilen valgt af en administrator under System › Hjælper (hw.json har "by": <brugernavn>)? Så må `--hw` ikke overskrive
# den (en geninstallation med --hw skal ikke fortryde et valg, en admin har truffet). Filen læses som scada (aldrig som root gennem
# et symlink i tjenestens mappe). Kun en fil skrevet af install.sh selv ("by": "install.sh"), en uden "by" eller en ulæselig fil
# erstattes.
hw_is_admin_choice() {
    hw_by=$(as_scada sed -n 's/.*"by": *"\([^"]*\)".*/\1/p' "$1" 2>/dev/null | head -n 1) || return 1
    [ -n "$hw_by" ] && [ "$hw_by" != "install.sh" ]
}
# <<< as_scada

echo "== Kode ($NEW i $REL — den kørende version røres ikke)"
# Bygges direkte under sit endelige navn (venv'ets stier må ikke flyttes bagefter). Intet peger på mappen før skiftet nedenfor,
# og uden .ok bliver en halvfærdig mappe aldrig valgt af genopretningen — den ryddes ved næste installation.
R="$REL/$NEW"
rm -rf "$R"
mkdir -p "$R"
cp -r "$SRC/backend" "$SRC/LICENSE" "$R/"
cp -p "$SRC/version.json" "$R/"   # -p: ændringstiden er urvagtens gulv (clock.py) — byggetid, ikke serverens ur nu
if [ -d "$SRC/frontend/dist" ]; then mkdir -p "$R/frontend" && cp -r "$SRC/frontend/dist" "$R/frontend/"; fi
# Manualens markdown: hjælperens viden (services/assist_knowledge.py) — selve manualen i UI'et ligger i dist
if [ -d "$SRC/frontend/src/manual" ]; then mkdir -p "$R/frontend" && cp -r "$SRC/frontend/src/manual" "$R/frontend/"; fi
# LLM-kataloget (System › Hjælper: varianter og deres GitHub-udgivelser, services/llm_catalog.py)
if [ -f "$SRC/deploy/llm-models.json" ]; then cp "$SRC/deploy/llm-models.json" "$R/"; fi
rm -rf "$R/backend/.venv" "$R/backend/tests" "$R/backend/.pytest_cache"
find "$R" -name __pycache__ -type d -prune -exec rm -rf {} +

echo "== Python-miljø (låste biblioteker, SIK-8)"
python3 -m venv "$R/venv"
if [ "$WHEELS" -eq 1 ]; then
    # offline og kun præcis de testede filer: --no-index (intet net), --require-hashes (SHA256 fra låsefilen)
    "$R/venv/bin/python" -m pip install -q --disable-pip-version-check --no-index --find-links "$SRC/wheels" \
        --require-hashes -r "$SRC/backend/requirements.lock"
else
    "$R/venv/bin/python" -m pip install -q --disable-pip-version-check --require-hashes -r "$SRC/backend/requirements.lock"
fi
"$R/venv/bin/python" -m pip check
"$R/venv/bin/python" -m compileall -q "$R/backend" >/dev/null
chown -R root:root "$R"
chmod 0755 "$R"

echo "== Konfiguration"
if [ ! -f "$ENVFILE" ]; then
    cat > "$ENVFILE" <<EOF
# HypervisionPLC SCADA — se backend/app/config.py
SCADA_DATA_DIR=$DATA
SCADA_HOST=127.0.0.1
SCADA_PORT=8000
LOG_LEVEL=INFO
EOF
    chmod 0640 "$ENVFILE"
    chown root:scada "$ENVFILE"
fi

if [ -n "$NGINX_HOST" ]; then
    echo "== nginx + TLS ($NGINX_HOST${NGINX_IP:+, $NGINX_IP})"
    apt-get install -y -qq nginx openssl >/dev/null
    sh "$SRC/deploy/tls-selfsigned.sh" "$NGINX_HOST" "$NGINX_IP"
    install -m 0644 "$SRC/deploy/nginx-hypervisionplc-scada.conf" /etc/nginx/sites-available/hypervisionplc-scada
    ln -sf /etc/nginx/sites-available/hypervisionplc-scada /etc/nginx/sites-enabled/hypervisionplc-scada
    rm -f /etc/nginx/sites-enabled/default
    nginx -t
    systemctl enable -q nginx
    systemctl reload nginx 2>/dev/null || systemctl restart nginx
    # Bag TLS må session-cookien kun sendes over HTTPS
    if grep -q '^SCADA_COOKIE_SECURE=' "$ENVFILE"; then
        sed -i 's/^SCADA_COOKIE_SECURE=.*/SCADA_COOKIE_SECURE=true/' "$ENVFILE"
    else
        echo "SCADA_COOKIE_SECURE=true" >> "$ENVFILE"
    fi
fi

echo "== Udgiverens nøgler (signerede pakker, SIK-4)"
# Opdateringshjælperen godkender kun pakker, der er signeret med en nøgle i $KEYDIR (root-ejet, læsbar for alle). Nøglerne fra
# pakkens deploy/keys/ lægges ind ved en ny installation (eller manuel kørsel som root: man har selv lagt pakken på maskinen), første
# gang mappen er tom (overgangen fra en version uden signaturer), og når opdateringshjælperen har godkendt pakken
# (SCADA_KEYS_TRUSTED=1 — så kan en signeret pakke indføre en ny nøgle, fx ved nøgleskift). Nøgler fjernes ALDRIG automatisk, og en
# eksisterende nøgle overskrives aldrig. En lækket nøgle tilbagekaldes i hånden som root ved at omdøbe den til <navn>.pem.revoked
# (se manualen) — så lægges den aldrig ind igen, heller ikke fra en pakke, der stadig har den med. Blokken kører FØR den nye
# opdateringshjælper installeres, så hjælperen aldrig står uden nøgler.
KEYDIR=/etc/hypervisionplc-scada/keys
# >>> keys (blokken testes for sig: backend/tests/test_signing.py)
KEY_RE='^[A-Za-z0-9._-]+\.pem$'
# En nøglefil, der er tom eller ikke kan læses som offentlig nøgle (fx efter strømsvigt lige efter installationen, før data nåede
# disken), tæller som fraværende og må erstattes — ellers ville den låse anlægget for alle opdateringer.
ik_valid() {
    [ -s "$1" ] || return 1
    command -v openssl >/dev/null 2>&1 || return 0
    openssl pkey -pubin -in "$1" -noout >/dev/null 2>&1
}
install_keys() {     # kildemappe nøglemappe tilføj-altid(0/1)
    if [ -L "$2" ] || { [ -e "$2" ] && [ ! -d "$2" ]; }; then
        echo "ADVARSEL: $2 er ikke en almindelig mappe — udgiverens nøgler installeres ikke (opdateringer afvises)" >&2
        return 0
    fi
    if [ -L "${2%/*}" ]; then
        echo "ADVARSEL: ${2%/*} er et symlink — udgiverens nøgler installeres ikke" >&2
        return 0
    fi
    mkdir -p "$2" && chown 0:0 "${2%/*}" "$2" && chmod 0755 "${2%/*}" "$2" \
        || { echo "ADVARSEL: $2 kunne ikke oprettes som root-ejet mappe" >&2; return 0; }
    ik_have=0
    for ik_f in "$2"/*.pem; do
        if [ -f "$ik_f" ] && [ ! -L "$ik_f" ] && ik_valid "$ik_f"; then ik_have=1; break; fi
    done
    if [ "$3" != 1 ] && [ "$ik_have" -eq 1 ]; then
        echo "(nøglerne i $2 bevares — nye nøgler tilføjes kun fra en pakke, opdateringshjælperen har godkendt)"
        return 0
    fi
    for ik_f in "$1"/*.pem; do
        [ -f "$ik_f" ] && [ ! -L "$ik_f" ] || continue
        ik_n=${ik_f##*/}
        if ! printf '%s\n' "$ik_n" | grep -Eq "$KEY_RE"; then
            echo "ADVARSEL: nøglefilen '$ik_n' har et ugyldigt navn — springes over" >&2
            continue
        fi
        if [ -L "$2/$ik_n" ]; then continue; fi                                 # aldrig gennem et symlink
        if [ -e "$2/$ik_n" ]; then                                              # aldrig overskriv en gyldig nøgle …
            if [ -f "$2/$ik_n" ] && ! ik_valid "$2/$ik_n"; then                 # … men en tom/ulæselig (strømsvigt) erstattes
                echo "BEMÆRK: $2/$ik_n er tom eller ulæselig — erstattes med pakkens" >&2
            else
                continue
            fi
        fi
        if [ -e "$2/$ik_n.revoked" ] || [ -L "$2/$ik_n.revoked" ]; then       # tilbagekaldt af root (lækket nøgle): kommer aldrig igen
            echo "BEMÆRK: udgivernøglen $ik_n er tilbagekaldt på denne maskine ($2/$ik_n.revoked) — den installeres ikke igen" >&2
            continue
        fi
        if command -v openssl >/dev/null 2>&1 && ! openssl pkey -pubin -in "$ik_f" -noout >/dev/null 2>&1; then
            echo "ADVARSEL: $ik_n er ikke en gyldig offentlig nøgle — springes over" >&2
            continue
        fi
        rm -f "$2/.$ik_n.tmp"
        if cp "$ik_f" "$2/.$ik_n.tmp" && chown 0:0 "$2/.$ik_n.tmp" && chmod 0644 "$2/.$ik_n.tmp" && mv -f "$2/.$ik_n.tmp" "$2/$ik_n"; then
            echo "Ny udgivernøgle: $ik_n"
        else
            rm -f "$2/.$ik_n.tmp"
            echo "ADVARSEL: $ik_n kunne ikke installeres" >&2
        fi
    done
    return 0
}
# <<< keys
TRUST_KEYS=0
[ "$UPDATE" -eq 0 ] && TRUST_KEYS=1
[ "${SCADA_KEYS_TRUSTED:-}" = 1 ] && [ "$OTA_HELPER" = 2 ] && TRUST_KEYS=1
install_keys "$SRC/deploy/keys" "$KEYDIR" "$TRUST_KEYS"
sync    # nøglerne skal være på disken, før der skiftes version (et strømsvigt må ikke efterlade en tom nøglefil)

echo "== OTA-opdatering"
# Hjælperen ligger UDEN FOR $APP (den erstattes ved hver installation) og udskiftes ved at lægge en ny fil ved siden af
install -d -m 0755 /usr/local/lib/hypervisionplc-scada
install -m 0755 "$SRC/deploy/apply-update.sh" /usr/local/lib/hypervisionplc-scada/apply-update.sh.new
mv /usr/local/lib/hypervisionplc-scada/apply-update.sh.new /usr/local/lib/hypervisionplc-scada/apply-update.sh
install -m 0644 "$SRC/deploy/hypervisionplc-scada-update.service" "$SRC/deploy/hypervisionplc-scada-update.path" /etc/systemd/system/
# Genopretning ved opstart (strømsvigt midt i en opdatering): før SCADA-tjenesten startes, skiftes til en hel version (DRI-1)
install -m 0755 "$SRC/deploy/recover.sh" /usr/local/lib/hypervisionplc-scada/recover.sh.new
mv /usr/local/lib/hypervisionplc-scada/recover.sh.new /usr/local/lib/hypervisionplc-scada/recover.sh
install -m 0644 "$SRC/deploy/hypervisionplc-scada-recover.service" /etc/systemd/system/
scada_dir "$DATA/updates" || echo "ADVARSEL: $DATA/updates kunne ikke oprettes som scada — kontrollér ejerskabet" >&2
# Status og log for opdateringen ejes af ROOT (gruppen scada læser; tjenesten kan ikke skrive) — hjælperen skriver aldrig i den
# scada-ejede mappe (symlinks). setgid, så nye filer får gruppen scada.
install -d -o root -g scada -m 2750 /var/lib/hypervisionplc-scada-update
chown root:scada /var/lib/hypervisionplc-scada-update && chmod 2750 /var/lib/hypervisionplc-scada-update   # også for en mappe fra en ældre installation
scada_marker "$DATA/updates/enabled" || echo "ADVARSEL: $DATA/updates/enabled kunne ikke oprettes — opdatering via web kan være slået fra" >&2

echo "== Vedligeholdelse ved fuld disk (scada-maint)"
install -m 0755 "$SRC/deploy/scada-maint.sh" /usr/local/sbin/scada-maint
echo "== Værktøjskasse (scada-tool)"
install -m 0755 "$SRC/deploy/scada-tool.sh" /usr/local/sbin/scada-tool

echo "== Netværksopsætning via web (System › Konfiguration)"
install -m 0755 "$SRC/deploy/apply-config.sh" /usr/local/lib/hypervisionplc-scada/apply-config.sh.new
mv /usr/local/lib/hypervisionplc-scada/apply-config.sh.new /usr/local/lib/hypervisionplc-scada/apply-config.sh
install -m 0755 "$SRC/deploy/net-watchdog.sh" /usr/local/lib/hypervisionplc-scada/net-watchdog.sh.new
mv /usr/local/lib/hypervisionplc-scada/net-watchdog.sh.new /usr/local/lib/hypervisionplc-scada/net-watchdog.sh
install -m 0644 "$SRC/deploy/hypervisionplc-scada-config.service" "$SRC/deploy/hypervisionplc-scada-config.path" \
    "$SRC/deploy/hypervisionplc-scada-netwatch.service" "$SRC/deploy/hypervisionplc-scada-netwatch.timer" /etc/systemd/system/
scada_dir "$DATA/config" || echo "ADVARSEL: $DATA/config kunne ikke oprettes som scada — kontrollér ejerskabet" >&2
# Status og log ejes af ROOT (tjenesten kun læser) — så kan tjenesten ikke narre root-hjælperen med symlinks i sin egen mappe
install -d -o root -g root -m 0755 /var/lib/hypervisionplc-scada-net
# Genstart af SCADA-tjenesten / maskinen fra web (System › Konfiguration › Genstart): samme mønster som netværk — anmodning i <data>/config, root-hjælper
install -m 0755 "$SRC/deploy/apply-power.sh" /usr/local/lib/hypervisionplc-scada/apply-power.sh.new
mv /usr/local/lib/hypervisionplc-scada/apply-power.sh.new /usr/local/lib/hypervisionplc-scada/apply-power.sh
install -m 0644 "$SRC/deploy/hypervisionplc-scada-power.service" "$SRC/deploy/hypervisionplc-scada-power.path" /etc/systemd/system/
: > /var/lib/hypervisionplc-scada-net/power-enabled
# Tid (System › Konfiguration › Tid): chrony's drop-in, tidszone, status. Samme mønster: ønsket opsætning i <data>/config, root-hjælper anvender den.
install -m 0755 "$SRC/deploy/apply-time.sh" /usr/local/lib/hypervisionplc-scada/apply-time.sh.new
mv /usr/local/lib/hypervisionplc-scada/apply-time.sh.new /usr/local/lib/hypervisionplc-scada/apply-time.sh
install -m 0755 "$SRC/deploy/time-info.py" /usr/local/lib/hypervisionplc-scada/time-info.py.new
mv /usr/local/lib/hypervisionplc-scada/time-info.py.new /usr/local/lib/hypervisionplc-scada/time-info.py
install -m 0644 "$SRC/deploy/hypervisionplc-scada-time.service" "$SRC/deploy/hypervisionplc-scada-time.path" /etc/systemd/system/
: > /var/lib/hypervisionplc-scada-net/time-enabled
# Status fra chrony til <state>/time.json (hver 30. s af DHCP-vagtens timer; her én gang straks)
STATE=/var/lib/hypervisionplc-scada-net python3 -I /usr/local/lib/hypervisionplc-scada/time-info.py || true
# NFS-shares til backup (System › Backup › Destinationer): samme mønster — ønsket liste i <data>/config, root-hjælper monterer under /mnt/hv-backup
install -m 0755 "$SRC/deploy/apply-backup-mounts.sh" /usr/local/lib/hypervisionplc-scada/apply-backup-mounts.sh.new
mv /usr/local/lib/hypervisionplc-scada/apply-backup-mounts.sh.new /usr/local/lib/hypervisionplc-scada/apply-backup-mounts.sh
install -m 0644 "$SRC/deploy/hypervisionplc-scada-backupmount.service" "$SRC/deploy/hypervisionplc-scada-backupmount.path" /etc/systemd/system/
command -v mount.nfs >/dev/null 2>&1 || { [ "$UPDATE" -eq 1 ] && echo "BEMÆRK: nfs-common mangler — NFS-backup virker først efter 'sudo apt install nfs-common'" >&2 || apt-get install -y -qq nfs-common >/dev/null || true; }
# Hvilket netværkssystem kører maskinen, og er der en brugbar DHCP-klient? (NetworkManager eller ifupdown; ingen af dem → netværk kan ikke ændres fra web)
# net-detect.sh skriver capabilities + markørfiler, og køres igen af DHCP-vagtens timer, så en senere "apt install dhcpcd-base" slår igennem af sig selv.
install -m 0755 "$SRC/deploy/net-detect.sh" /usr/local/lib/hypervisionplc-scada/net-detect.sh
/usr/local/lib/hypervisionplc-scada/net-detect.sh || true
# Strøm-/varmestatus (Raspberry Pi) til System › Status og alarmer — tjenesten må ikke selv åbne /dev/vcio
install -m 0755 "$SRC/deploy/power-info.sh" /usr/local/lib/hypervisionplc-scada/power-info.sh
/usr/local/lib/hypervisionplc-scada/power-info.sh || true
NETBACKEND=$(sed -n 's/^backend=//p' /var/lib/hypervisionplc-scada-net/capabilities 2>/dev/null | head -n 1)
[ "$NETBACKEND" = none ] && echo "ADVARSEL: hverken NetworkManager eller ifupdown findes — netværk kan ikke ændres fra web" >&2
# WiFi-strømbesparelse slås fra: på en server giver den forsinkelser og udfald (målt på en Pi: "Power save: on" som standard).
# NetworkManager: gælder ved næste WiFi-forbindelse; her slås den også fra straks (best effort, kun trådløse kort).
if [ "$NETBACKEND" = nm ]; then
    install -d -m 0755 /etc/NetworkManager/conf.d
    printf '[connection]\n# Sat af HypervisionPLC SCADA: ingen WiFi-strømbesparelse (2 = fra)\nwifi.powersave = 2\n' \
        > /etc/NetworkManager/conf.d/90-hypervisionplc-wifi-powersave.conf
    for w in /sys/class/net/*/wireless; do
        [ -d "$w" ] || continue
        iw dev "$(basename "$(dirname "$w")")" set power_save off 2>/dev/null || true
    done
fi

echo "== Let's Encrypt (certbot + deSEC): hypervision-letsencrypt"
# Hooken ligger på en fast sti (certbots fornyelsesopsætning peger på den); styringsscriptet er til en admin på maskinen.
install -m 0755 "$SRC/deploy/cert-deploy.sh" /usr/local/lib/hypervisionplc-scada/cert-deploy.sh
# Certifikat fra en reverse proxy (v4.11.0): forced command for proxyens nøgle i root's authorized_keys (se scriptet)
install -m 0755 "$SRC/deploy/cert-receive.sh" /usr/local/lib/hypervisionplc-scada/cert-receive.sh
install -m 0755 "$SRC/deploy/desec-acme-hook.sh" /usr/local/lib/hypervisionplc-scada/desec-acme-hook.sh
install -m 0755 "$SRC/deploy/tls-letsencrypt.sh" /usr/local/sbin/hypervision-letsencrypt
install -d -m 0755 /var/lib/hypervisionplc-scada-acme       # webroot til Let's Encrypt HTTP-01 (læses af nginx)
# nginx-opsætningen følger pakken (fx acme-location til HTTP-01): kun hvis SCADA's nginx-site findes. Den gamle gemmes med
# tidsstempel; nginx -t afviser → den gamle tilbage. Er filen tilpasset lokalt, skrives "# hypervisionplc: lokal" i den — så røres den ikke.
NGX=/etc/nginx/sites-available/hypervisionplc-scada
if [ -f "$NGX" ] && ! cmp -s "$SRC/deploy/nginx-hypervisionplc-scada.conf" "$NGX"; then
    if grep -q '^# hypervisionplc: lokal' "$NGX"; then
        echo "BEMÆRK: $NGX er markeret som lokal og opdateres ikke (Let's Encrypt HTTP-01 kræver acme-location fra deploy/nginx-hypervisionplc-scada.conf)" >&2
    else
        BK="$NGX.$(date +%Y%m%d-%H%M%S).bak"
        cp -p "$NGX" "$BK"
        install -m 0644 "$SRC/deploy/nginx-hypervisionplc-scada.conf" "$NGX"
        if nginx -t >/dev/null 2>&1; then
            systemctl reload nginx 2>/dev/null || true
            echo "nginx-opsætningen er opdateret (den forrige er gemt som $BK)"
        else
            cp -p "$BK" "$NGX"; echo "ADVARSEL: ny nginx-opsætning afvist af nginx -t — den gamle beholdes" >&2
        fi
    fi
fi
/usr/local/lib/hypervisionplc-scada/cert-deploy.sh info || true    # certifikatets metadata til System › Status (ingen nginx = intet at beskrive)
# System › Certifikater: root-hjælper installerer/gendanner certifikatet efter anmodning i <data>/config (bruger cert-deploy.sh)
install -m 0755 "$SRC/deploy/apply-tls.sh" /usr/local/lib/hypervisionplc-scada/apply-tls.sh.new
mv /usr/local/lib/hypervisionplc-scada/apply-tls.sh.new /usr/local/lib/hypervisionplc-scada/apply-tls.sh
install -d -m 0700 /var/lib/hypervisionplc-scada-tls
install -m 0644 "$SRC/deploy/hypervisionplc-scada-tls.service" "$SRC/deploy/hypervisionplc-scada-tls.path" /etc/systemd/system/
install -m 0755 "$SRC/deploy/apply-letsencrypt.sh" /usr/local/lib/hypervisionplc-scada/apply-letsencrypt.sh.new
mv /usr/local/lib/hypervisionplc-scada/apply-letsencrypt.sh.new /usr/local/lib/hypervisionplc-scada/apply-letsencrypt.sh
install -m 0644 "$SRC/deploy/hypervisionplc-scada-le.service" "$SRC/deploy/hypervisionplc-scada-le.path" /etc/systemd/system/

echo "== Selvsigneret certifikat: automatisk fornyelse (DRI-9)"
# Fornyer kun et certifikat, install.sh selv har lavet (selvsigneret, O=HypervisionPLC SCADA), og først når der er under 30 dage tilbage
install -m 0755 "$SRC/deploy/tls-renew.sh" /usr/local/lib/hypervisionplc-scada/tls-renew.sh.new
mv /usr/local/lib/hypervisionplc-scada/tls-renew.sh.new /usr/local/lib/hypervisionplc-scada/tls-renew.sh
install -m 0644 "$SRC/deploy/hypervisionplc-scada-certrenew.service" "$SRC/deploy/hypervisionplc-scada-certrenew.timer" /etc/systemd/system/

echo "== Logrotation og journald (DRI-9)"
install -m 0644 "$SRC/deploy/logrotate-hypervisionplc-scada" /etc/logrotate.d/hypervisionplc-scada
# journald: SystemMaxUse sættes kun, hvis administratoren ikke selv har sat det (vores egen fil tæller ikke med)
if grep -rqsE '^[[:space:]]*SystemMaxUse=' /etc/systemd/journald.conf /etc/systemd/journald.conf.d --exclude=90-hypervisionplc-scada.conf; then
    if [ -e /etc/systemd/journald.conf.d/90-hypervisionplc-scada.conf ]; then
        rm -f /etc/systemd/journald.conf.d/90-hypervisionplc-scada.conf
        systemctl restart systemd-journald 2>/dev/null || true       # så administratorens grænse gælder igen med det samme
    fi
    echo "(SystemMaxUse er allerede sat af administratoren — journald røres ikke)"
elif ! cmp -s "$SRC/deploy/journald-hypervisionplc-scada.conf" /etc/systemd/journald.conf.d/90-hypervisionplc-scada.conf 2>/dev/null; then
    install -d -m 0755 /etc/systemd/journald.conf.d
    install -m 0644 "$SRC/deploy/journald-hypervisionplc-scada.conf" /etc/systemd/journald.conf.d/90-hypervisionplc-scada.conf
    systemctl restart systemd-journald 2>/dev/null || true
    echo "journald: SystemMaxUse=200M"
fi

echo "== LLM-hjælper (System › Hjælper) — valgfri; selve tjenesten startes først, når en LLM-pakke er installeret og slået til"
id scada-llm >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin scada-llm
scada_dir "$DATA/llm" || echo "ADVARSEL: $DATA/llm kunne ikke oprettes som scada — kontrollér ejerskabet" >&2
install -m 0755 "$SRC/deploy/apply-llm.sh" /usr/local/lib/hypervisionplc-scada/apply-llm.sh.new
mv /usr/local/lib/hypervisionplc-scada/apply-llm.sh.new /usr/local/lib/hypervisionplc-scada/apply-llm.sh
# Hjælperen genstartes kun, hvis dens unit-fil faktisk ændres (llama-server og modellen ligger uden for pakken, i /opt/hypervisionplc-scada-llm)
LLM_CHANGED=0
cmp -s "$SRC/deploy/hypervisionplc-scada-llm.service" /etc/systemd/system/hypervisionplc-scada-llm.service || LLM_CHANGED=1
install -m 0644 "$SRC/deploy/hypervisionplc-scada-llm.service" "$SRC/deploy/hypervisionplc-scada-llm-apply.service"     "$SRC/deploy/hypervisionplc-scada-llm-apply.path" /etc/systemd/system/
: > /var/lib/hypervisionplc-scada-net/llm-enabled
if [ -n "$HW" ] && hw_is_admin_choice "$DATA/config/hw.json"; then
    echo "Hardwareprofil: en administrator har valgt profilen under System › Hjælper — --hw $HW ændrer den ikke (ret den dér)"
elif [ -n "$HW" ]; then
    # skrives som scada (aldrig som root gennem et muligt symlink): filen får tjenestens ejer af sig selv
    printf '{"profile": "%s", "by": "install.sh"}\n' "$HW" | scada_write "$DATA/config/hw.json"         || echo "ADVARSEL: hardwareprofilen kunne ikke gemmes i $DATA/config/hw.json — vælg den under System › Hjælper" >&2
    echo "Hardwareprofil: $HW"
fi

echo "== systemd"
install -m 0644 "$SRC/deploy/hypervisionplc-scada.service" /etc/systemd/system/
if [ "$WITH_MOCK" -eq 1 ]; then
    install -m 0644 "$SRC/deploy/hypervisionplc-mock-plc.service" /etc/systemd/system/
fi
systemctl daemon-reload
systemctl enable -q hypervisionplc-scada
systemctl enable -q hypervisionplc-scada-recover.service

echo "== Skift til $NEW"
# Tjenesten stoppes FØR skiftet: en kørende proces må ikke hente moduler fra den nye versions venv (fælles sti gennem symlinket)
systemctl stop hypervisionplc-scada 2>/dev/null || true
trap revert_switch EXIT
trap 'exit 143' INT TERM                # (så EXIT-fælden også kører, når install.sh afbrydes)
do_switch
systemctl restart hypervisionplc-scada
systemctl enable -q hypervisionplc-scada-update.path
systemctl restart hypervisionplc-scada-update.path
systemctl enable -q hypervisionplc-scada-config.path
systemctl restart hypervisionplc-scada-config.path
systemctl enable -q hypervisionplc-scada-power.path
systemctl enable -q hypervisionplc-scada-time.path
systemctl restart hypervisionplc-scada-time.path
systemctl enable -q hypervisionplc-scada-llm-apply.path
systemctl restart hypervisionplc-scada-llm-apply.path
if [ "$LLM_CHANGED" -eq 1 ]; then
    systemctl try-restart hypervisionplc-scada-llm.service 2>/dev/null || true   # kun hvis hjælperen er slået til
fi
systemctl enable -q hypervisionplc-scada-backupmount.path
systemctl restart hypervisionplc-scada-power.path
systemctl restart hypervisionplc-scada-backupmount.path
systemctl enable -q hypervisionplc-scada-tls.path
systemctl restart hypervisionplc-scada-tls.path
systemctl enable -q hypervisionplc-scada-le.path
systemctl restart hypervisionplc-scada-le.path
systemctl enable -q hypervisionplc-scada-certrenew.timer; systemctl restart hypervisionplc-scada-certrenew.timer
/usr/local/lib/hypervisionplc-scada/tls-renew.sh || true     # et certifikat, der allerede er ved at udløbe, fornyes nu (ikke først i morgen)
systemctl enable -q hypervisionplc-scada-netwatch.timer; systemctl restart hypervisionplc-scada-netwatch.timer   # kører også net-detect.sh (hold capabilities opdateret)
if [ "$WITH_MOCK" -eq 1 ]; then
    systemctl enable -q hypervisionplc-mock-plc
    systemctl restart hypervisionplc-mock-plc
elif systemctl is-active --quiet hypervisionplc-mock-plc 2>/dev/null; then
    systemctl restart hypervisionplc-mock-plc   # kører fra den kode der lige er erstattet
fi

if [ "$OTA_HELPER" != 2 ]; then
    # Ingen ny opdateringshjælper bag os (ny installation, manuel kørsel, eller overgangen, hvor den GAMLE hjælper kalder os):
    # tjek selv, at versionen svarer, og godkend den (.ok). Først da ryddes gamle versioner.
    echo "== Venter på at $NEWV build $NEWB svarer (højst $HEALTH_WAIT_S s)"
    # to sunde svar med $STABLE_S s imellem: en version, der dør lige efter første svar, godkendes ikke
    OK=0; END=$(( $(date +%s) + HEALTH_WAIT_S ))
    while [ "$(date +%s)" -lt "$END" ]; do
        if health "$NEWV" "$NEWB"; then
            sleep "$STABLE_S"
            if health "$NEWV" "$NEWB"; then OK=1; break; fi
            echo "$NEW svarede, men ikke igen efter $STABLE_S s — venter videre" >&2
        fi
        sleep 2
    done
    if [ "$OK" -eq 1 ]; then
        : > "$R/.ok"
        sync
        prune_releases ""
        rm -rf "$APP.new"
        # $APP.prev (den gamle hjælpers kopi) fjernes, når den nye version er godkendt: fejler den GAMLE hjælpers eget health-tjek
        # bagefter (fx et nedbrud efter første svar), finder dens tilbagerulning ingen kopi og rører intet — den kopierer ellers gammel
        # kode ind i den nye release-mappe gennem symlinket. Den nye version er godkendt (.ok) og bliver stående; hjælperen melder
        # "failed". Kun i exit-5-vejen nedenfor (intet .ok, symlinket skiftet tilbage) bliver kopien stående til den gamle hjælper.
        rm -rf "$APP.prev"
        echo "Godkendt: $NEW svarer på /api/health"
    elif [ -n "$OLD" ]; then
        echo "FEJL: $NEW svarede ikke inden for $HEALTH_WAIT_S s." >&2
        exit 5                      # → revert_switch: tilbage til $OLD
    else
        echo "ADVARSEL: $NEW svarede ikke inden for $HEALTH_WAIT_S s og er IKKE godkendt (.ok) — ny installation, intet at gå tilbage til." >&2
    fi
fi
FINISHED=1

sleep 2
systemctl --no-pager --lines=5 status hypervisionplc-scada || true
echo "== Færdig. Version: $(tr -d '\n ' < "$APP/version.json")"
