#!/bin/sh
# OTA-overgangstest (DRI-1/SIK-8) i CI-containeren: debian:13 som root, uden systemd (systemctl-stub.sh simulerer SCADA-tjenesten).
#
#   sh .github/ci/ota-test.sh <gammel pakke (forrige udgivelse, før release-mapper)> <ny pakke>
#
#   1. den gamle pakke installeres med SIN install.sh (almindelig programmappe)
#   2. overgang: den nye pakke installeres af den GAMLE hjælper (/usr/local/lib/hypervisionplc-scada/apply-update.sh)
#   3. en ny opdatering med den NYE hjælper (databasekopi, .ok, oprydning til 2 versioner)
#   4. fejl: den nye version svarer ikke → tilbage på forrige version med dens venv; databasen beholdes (skemaet uændret)
#   5. fejl + hævet schema_version → databasekopien gendannes
#   6. strømsvigt efter symlink-skiftet (alt dræbes, ingen .ok) → recover.sh → forrige version, databasekopien efter reglen
#   7. recover.sh igen (intet at gøre), brudt symlink → recover.sh, scada-tool update rollback
#   1a/1b. overgang, hvor den nye version ikke svarer → install.sh skifter selv tilbage; den nye hjælper opdaterer fra en 6.29-release
#   1d. ny version dør efter install.sh's godkendelse (gammel hjælper rører intet); 15-17. afbrudt opdatering uden genstart,
#       OnFailure-vejen med kørende tjeneste, boot-vejen; 11b. afbrydelse over 1 time gammel; 18. hjælperen stoppet rent, ny version kører
#   10-14. hel version uden .ok (intet skift), ubrugelig databasekopi (bevares), exit 3/4 og en pakke fra før v6.30.0 (afvist)
set -eu
OLD=$1
NEW=$2
APP=/opt/hypervisionplc-scada
REL=/opt/hypervisionplc-scada-releases
DATA=/var/lib/hypervisionplc-scada
W=/var/lib/hypervisionplc-scada-update
HELPER=/usr/local/lib/hypervisionplc-scada/apply-update.sh
RECOVER=/usr/local/lib/hypervisionplc-scada/recover.sh
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d)
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

step() { echo; echo "======== $*"; }
dump() {
    echo "--- $W/update.log"; cat "$W/update.log" 2>/dev/null || true
    echo "--- $W/status.json"; cat "$W/status.json" 2>/dev/null || true
    echo "--- server (sidste 60 linjer)"; tail -n 60 /var/log/scada-stub.log 2>/dev/null || true
    echo "--- /opt og $REL"; ls -la /opt "$REL" 2>/dev/null || true
}
die() { echo "::error::$*"; dump; exit 1; }
ver_of() { sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$1" | head -n 1; }
build_of() { sed -n 's/.*"build": *"\([^"]*\)".*/\1/p' "$1" | head -n 1; }
cur() { t=$(readlink "$APP" 2>/dev/null || true); echo "${t##*/}"; }
prev() { readlink "$REL/previous" 2>/dev/null || true; }
state() { sed -n 's/.*"state":"\([a-z_]*\)".*/\1/p' "$W/status.json" 2>/dev/null; }
health_is() { # version build [sekunder]
    i=0
    while [ "$i" -lt "${3:-120}" ]; do
        if curl -fsS http://127.0.0.1:8000/api/health > "$T/h.json" 2>/dev/null \
            && grep -q "\"version\": *\"$1\"" "$T/h.json" && grep -q "\"build\": *\"$2\"" "$T/h.json"; then
            return 0
        fi
        sleep 1; i=$((i + 1))
    done
    return 1
}
# SQL mod den rigtige database som tjenestens bruger (root må ikke efterlade -wal/-shm, tjenesten ikke kan skrive)
sql() { setpriv --reuid=scada --regid=scada --init-groups -- python3 -c 'import sqlite3, sys
c = sqlite3.connect(sys.argv[1]); r = c.execute(sys.argv[2]).fetchall(); c.commit(); print(r[0][0] if r else "")' "$DATA/scada.db" "$1"; }
schema() { sql "SELECT value FROM meta WHERE key = 'schema_version'"; }
marker() { sql "SELECT COALESCE((SELECT value FROM meta WHERE key = '$1'), '-')"; }
# Læg en pakke klar til hjælperen, som tjenesten gør det (ejet af scada i <data>/updates)
stage() {
    tar -xOf "$1" scada/version.json > "$T/v.json"
    sha=$(sha256sum "$1" | cut -c1-64)
    install -o scada -g scada -m 0600 "$1" "$DATA/updates/staged.tar"
    printf 'SHA256=%s\nBY=ci\nVERSION=%s\nBUILD=%s\n' "$sha" "$(ver_of "$T/v.json")" "$(build_of "$T/v.json")" > "$T/req"
    install -o scada -g scada -m 0644 "$T/req" "$DATA/updates/apply.request"
}
# Variant af den nye pakke med et andet build (og evt. en backend, der ikke starter): variant <build> <ud.tar> [broken <markør> [schema]]
variant() {
    d="$T/variant-$1"
    rm -rf "$d"; mkdir -p "$d"
    tar -xf "$NEW" -C "$d"
    printf '{ "version": "%s", "build": "%s" }\n' "$NV" "$1" > "$d/scada/version.json"
    [ "${3:-}" = nowheels ] && rm -rf "$d/scada/wheels"
    if [ "${3:-}" = broken ]; then
        # skriver en markør (og evt. et hævet schema_version) i databasen og dør — som en ny version, der migrerer og så fejler
        {
            echo 'import os, sqlite3, sys'
            echo 'c = sqlite3.connect(os.path.join(os.environ["SCADA_DATA_DIR"], "scada.db"))'
            echo "c.execute(\"INSERT OR REPLACE INTO meta(key, value) VALUES ('$4', 'ja')\")"
            [ "${5:-}" = schema ] && echo "c.execute(\"UPDATE meta SET value = '999' WHERE key = 'schema_version'\")"
            echo 'c.commit(); c.close()'
            echo 'sys.exit("CI: denne version starter ikke")'
        } > "$d/scada/backend/app/__main__.py"
    fi
    if [ "${3:-}" = crash ]; then
        # svarer på de to FØRSTE /api/health og dør så: install.sh godkender den (to sunde svar med 15 s imellem), den gamle
        # hjælpers eget tjek bagefter fejler
        m="$d/scada/backend/app/__main__.py"
        {
            echo 'import os as _os, threading as _th'
            echo 'from app import main as _m'
            echo '_orig_create = _m.create_app'
            echo '_seen = [0]'
            echo 'def _crashing(*a, **k):'
            echo '    app = _orig_create(*a, **k)'
            echo '    @app.middleware("http")'
            echo '    async def _crash(request, call_next):'
            echo '        resp = await call_next(request)'
            echo '        if request.url.path == "/api/health":'
            echo '            _seen[0] += 1'
            echo '            if _seen[0] >= 2:'
            echo '                _th.Timer(0.3, lambda: _os._exit(1)).start()'
            echo '        return resp'
            echo '    return app'
            echo '_m.create_app = _crashing'
            cat "$m"
        } > "$m.new"
        mv "$m.new" "$m"
    fi
    (cd "$d" && tar -cf "$2" scada)
}
# "Strømsvigt": ALT dræbes — hjælperen ($HP), install.sh og deres børn (også hvis setsid har givet en anden procesgruppe end $HP),
# og vi venter, til de er væk: en overlevende hjælper ville skrive status efter recover.sh og ødelægge testen
kill_everything() {
    kill -9 -- "-$HP" 2>/dev/null || true
    kill -9 "$HP" 2>/dev/null || true
    k=0
    while pgrep -f "$HELPER" >/dev/null 2>&1 || pgrep -f 'deploy/install.sh' >/dev/null 2>&1; do
        k=$((k + 1)); [ "$k" -lt 100 ] || die "hjælperen kunne ikke dræbes"
        pkill -9 -f "$HELPER" 2>/dev/null || true; pkill -9 -f 'deploy/install.sh' 2>/dev/null || true
        sleep 0.1
    done
    pkill -9 -f 'bin/python -m app' 2>/dev/null || true
    rm -f /run/systemctl-stub/hypervisionplc-scada.pid
    sleep 1
}
# Kør hjælperen i baggrunden og dræb ALT (som et strømsvigt), så snart symlinket peger på $1 — før .ok
kill_after_switch() {
    setsid sh -c "NEW_TIMEOUT=120 exec $HELPER" > "$T/helper-kill.log" 2>&1 &
    HP=$!
    i=0
    while [ "$(cur)" != "$1" ]; do
        kill -0 "$HP" 2>/dev/null || die "hjælperen sluttede før skiftet"
        i=$((i + 1)); [ "$i" -lt 6000 ] || die "symlinket blev aldrig skiftet til $1"
        sleep 0.1
    done
    kill_everything
    [ ! -f "$REL/$1/.ok" ] || die "$1 nåede at blive godkendt — testen ramte ikke vinduet"
    [ -f "$W/update.state" ] || die "forventede update.state efter afbrydelsen"
}
# Den gamle version forfra som almindelig mappe (data bevares)
fresh_old() {
    systemctl stop hypervisionplc-scada
    rm -rf "$APP" "$REL" "$APP.prev" "$APP.new" "$APP.lnk"
    rm -f "$W"/*
    install_old
}
next_build() { printf '%04d' "$(expr "$1" + "$2")"; }

step "Forberedelse"
apt-get update -qq
apt-get install -y -qq python3 python3-venv curl ca-certificates procps >/dev/null
install -m 0755 "$HERE/systemctl-stub.sh" /usr/local/sbin/systemctl
python3 --version
. /etc/os-release; echo "$PRETTY_NAME"

tar -xOf "$OLD" scada/version.json > "$T/old.json"
OV=$(ver_of "$T/old.json"); OB=$(build_of "$T/old.json")
tar -xOf "$NEW" scada/version.json > "$T/new.json"
NV=$(ver_of "$T/new.json"); NB=$(build_of "$T/new.json")
tar -tf "$NEW" | grep -q '^scada/wheels/.*\.whl$' || die "den nye pakke har ingen hjul (wheels/)"
echo "Gammel: $OV build $OB — ny: $NV build $NB"

install_old() {
    mkdir -p "$T/old"
    tar -xf "$OLD" -C "$T/old"
    sh "$T/old/scada/deploy/install.sh" > "$T/install-old.log" 2>&1 || { cat "$T/install-old.log"; die "den gamle install.sh fejlede"; }
    health_is "$OV" "$OB" || die "den gamle version svarer ikke"
    [ -d "$APP" ] && [ ! -L "$APP" ] || die "forventede en almindelig programmappe"
}
OLDREL="$OV-b$OB"

step "1. Den gamle version ($OV) med sin egen install.sh"
install_old
sql "CREATE TABLE IF NOT EXISTS ci_probe(x)" >/dev/null
SCHEMA0=$(schema)
echo "OK: $OV kører fra en almindelig mappe (schema_version $SCHEMA0)"

step "1a. Overgang, hvor den nye version ikke svarer: install.sh skifter selv tilbage, den gamle hjælper ruller tilbage i $OLDREL"
XB=$(next_build "$NB" 10); X="$NV-b$XB"
variant "$XB" "$T/x.tar" broken ci_x
stage "$T/x.tar"
if SCADA_HEALTH_WAIT_S=30 "$HELPER"; then die "den gamle hjælper meldte succes for en version, der ikke starter"; fi
[ "$(state)" = rolled_back ] || die "status efter den fejlede overgang er ikke rolled_back"
[ -L "$APP" ] && [ "$(cur)" = "$OLDREL" ] || die "efter den fejlede overgang peger $APP ikke på $OLDREL"
[ ! -e "$REL/$X" ] || die "den fejlede version $X er ikke fjernet"
[ -z "$(prev)" ] || die "previous burde ikke findes (fandtes ikke før overgangen)"
[ -f "$REL/$OLDREL/.ok" ] && [ -d "$REL/$OLDREL/backend/app" ] && [ -x "$REL/$OLDREL/venv/bin/python" ] || die "$OLDREL er ikke hel"
health_is "$OV" "$OB" || die "$OV svarer ikke efter den fejlede overgang"
grep -q 'skifter tilbage til' "$W/update.log" || die "loggen viser ikke install.sh's eget tilbageskift"
echo "OK: tilbage på $OLDREL (release-mappe), den nye mappe er aldrig blandet med gammel kode"

step "1b. Den NYE hjælper (installeret af forsøget) opdaterer fra $OLDREL, som ikke kan kopiere databasen"
stage "$NEW"
NEW_TIMEOUT=120 "$HELPER" || die "den nye hjælper kunne ikke opdatere fra $OLDREL"
[ "$(state)" = done ] && [ "$(cur)" = "$NV-b$NB" ] && [ "$(prev)" = "$OLDREL" ] || die "efter 1b: aktuel $(cur), forrige $(prev)"
grep -q 'kan ikke kopiere databasen' "$W/update.log" || die "loggen nævner ikke, at kopien springes over"
health_is "$NV" "$NB" || die "$NV svarer ikke"

step "1c. Forfra: den gamle version igen som almindelig mappe"
fresh_old
[ "$(schema)" = "$SCHEMA0" ] || die "skemaet har ændret sig"

step "1d. Overgang, hvor den nye version dør EFTER install.sh's godkendelse: den gamle hjælpers tilbagerulning rører intet"
YB=$(next_build "$NB" 11); Y="$NV-b$YB"
variant "$YB" "$T/y.tar" crash
stage "$T/y.tar"
if "$HELPER"; then die "den gamle hjælper meldte succes, selv om versionen døde"; fi
[ "$(state)" = failed ] || die "forventede status failed fra den gamle hjælper"
[ ! -e "$APP.prev" ] || die "$APP.prev findes stadig — den gamle hjælper kunne have kopieret gammel kode ind"
[ "$(cur)" = "$Y" ] && [ -f "$REL/$Y/.ok" ] || die "forventede $Y (godkendt) som aktuel"
grep -q "\"build\": \"$YB\"" "$REL/$Y/version.json" || die "den nye release-mappe er blandet med den gamle version"
[ -d "$REL/$OLDREL/backend" ] && [ "$(prev)" = "$OLDREL" ] || die "$OLDREL er ikke intakt som forrige version"
"$RECOVER" | tee "$T/recover1d.txt"
grep -q 'intet at gøre' "$T/recover1d.txt" && [ "$(cur)" = "$Y" ] || die "recover.sh skulle lade den godkendte $Y stå"
echo "OK: $Y står godkendt; den gamle hjælper meldte failed uden at røre release-mappen"

step "1e. Forfra igen (til overgangen med den gamle hjælper)"
fresh_old

step "2. Overgang: den GAMLE hjælper installerer $NV"
stage "$NEW"
"$HELPER" || die "den gamle hjælper meldte fejl ved overgangen"
[ "$(state)" = done ] || die "status efter overgangen er ikke done"
[ -L "$APP" ] || die "$APP er ikke blevet et symlink"
B=$(cur)
[ -f "$REL/$B/.ok" ] || die "den nye version $B er ikke godkendt (.ok)"
[ -f "$REL/$OLDREL/.ok" ] && [ -d "$REL/$OLDREL/backend" ] || die "den gamle mappe er ikke blevet release-mappen $OLDREL"
[ "$(prev)" = "$OLDREL" ] || die "previous peger ikke på $OLDREL"
health_is "$NV" "$NB" || die "den nye version svarer ikke"
grep -q 'update.state' "$HELPER" || die "den nye hjælper er ikke installeret"
[ -x "$RECOVER" ] && [ -f /etc/systemd/system/hypervisionplc-scada-recover.service ] || die "genopretningen er ikke installeret"
scada-tool status | tee "$T/status.txt"
grep -q "Versioner på disken" "$T/status.txt" || die "scada-tool status viser ikke versionerne"
echo "OK: overgang $OLDREL -> $B"

step "3. Ny opdatering med den NYE hjælper"
CB=$(next_build "$NB" 1); C="$NV-b$CB"
variant "$CB" "$T/c.tar"
stage "$T/c.tar"
NEW_TIMEOUT=120 "$HELPER" || die "opdateringen med den nye hjælper fejlede"
[ "$(state)" = done ] || die "status er ikke done"
[ "$(cur)" = "$C" ] && [ -f "$REL/$C/.ok" ] || die "aktuel version er ikke $C med .ok"
[ "$(prev)" = "$B" ] || die "previous peger ikke på $B"
[ ! -e "$REL/$OLDREL" ] || die "den ældste version $OLDREL er ikke ryddet (der beholdes 2)"
[ -f "$W/last-update.state" ] && [ -f "$W/last-update-db.sqlite" ] && [ ! -e "$W/update.state" ] || die "tilstand/databasekopi efter opdateringen mangler"
[ "$(stat -c %U "$W/last-update-db.sqlite")" = root ] || die "databasekopien ejes ikke af root"
[ ! -e "$APP.prev" ] || die "$APP.prev (den gamle hjælpers kopi) er ikke ryddet"
health_is "$NV" "$CB" || die "$C svarer ikke"
echo "OK: $B -> $C"

step "4. Den nye version svarer ikke → tilbage til $C (skemaet uændret: databasen beholdes)"
DB=$(next_build "$NB" 2)
variant "$DB" "$T/d1.tar" broken ci_d1
stage "$T/d1.tar"
if NEW_TIMEOUT=30 "$HELPER"; then die "hjælperen meldte succes for en version, der ikke starter"; fi
[ "$(state)" = rolled_back ] || die "status er ikke rolled_back"
[ "$(cur)" = "$C" ] && [ "$(prev)" = "$B" ] || die "efter tilbagerulningen: aktuel $(cur), forrige $(prev) (forventet $C / $B)"
[ ! -f "$REL/$NV-b$DB/.ok" ] || die "den fejlede version er godkendt"
health_is "$NV" "$CB" || die "$C svarer ikke efter tilbagerulningen"
[ "$(marker ci_d1)" = ja ] && [ "$(schema)" = "$SCHEMA0" ] || die "databasen er ikke beholdt (markør $(marker ci_d1), skema $(schema))"
grep -q "skema er uændret" "$W/update.log" || die "loggen nævner ikke DB-reglen"
echo "OK: tilbage på $C med dens venv, databasen beholdt"

step "5. Fejl med hævet schema_version → databasekopien gendannes"
EB=$(next_build "$NB" 3)
variant "$EB" "$T/d2.tar" broken ci_d2 schema
stage "$T/d2.tar"
if NEW_TIMEOUT=30 "$HELPER"; then die "hjælperen meldte succes for en version, der ikke starter"; fi
[ "$(state)" = rolled_back ] && [ "$(cur)" = "$C" ] || die "ikke rullet tilbage til $C"
health_is "$NV" "$CB" || die "$C svarer ikke"
[ "$(schema)" = "$SCHEMA0" ] && [ "$(marker ci_d2)" = - ] && [ "$(marker ci_d1)" = ja ] \
    || die "databasekopien er ikke gendannet (skema $(schema), d2 $(marker ci_d2), d1 $(marker ci_d1))"
ls "$DATA/backups/" | grep -q '^scada-before-rollback-' || die "den nuværende database er ikke gemt før gendannelsen"
echo "OK: skemaet $SCHEMA0 og data fra før opdateringen er tilbage"

step "6. Strømsvigt efter symlink-skiftet (alt dræbes, ingen .ok) → recover.sh"
FB=$(next_build "$NB" 4); F="$NV-b$FB"
variant "$FB" "$T/f.tar"
stage "$T/f.tar"
setsid sh -c "NEW_TIMEOUT=120 exec $HELPER" > "$T/helper-f.log" 2>&1 &
HP=$!
i=0
while [ "$(cur)" != "$F" ]; do
    kill -0 "$HP" 2>/dev/null || die "hjælperen sluttede før skiftet"
    i=$((i + 1)); [ "$i" -lt 6000 ] || die "symlinket blev aldrig skiftet til $F"
    sleep 0.1
done
kill_everything
[ ! -f "$REL/$F/.ok" ] || die "$F nåede at blive godkendt — testen ramte ikke vinduet"
[ -f "$W/update.state" ] && [ "$(state)" = applying ] || die "forventede en afbrudt opdatering (update.state, applying)"
sql "UPDATE meta SET value = '998' WHERE key = 'schema_version'" >/dev/null      # som om $F nåede at migrere …
sql "INSERT OR REPLACE INTO meta(key, value) VALUES ('ci_f', 'ja')" >/dev/null    # … og skrive data
"$RECOVER" | tee "$T/recover.txt" || die "recover.sh fejlede"
[ "$(cur)" = "$C" ] && [ "$(prev)" = "$B" ] || die "recover: aktuel $(cur), forrige $(prev) (forventet $C / $B)"
[ "$(state)" = rolled_back ] && grep -q 'strømsvigt' "$W/status.json" || die "recover: status er ikke rolled_back"
[ ! -e "$W/update.state" ] || die "recover: update.state er ikke ryddet"
[ "$(marker ci_f)" = - ] && grep -q 'Databasen er gendannet' "$W/update.log" || die "recover: databasekopien er ikke gendannet"
systemctl start hypervisionplc-scada        # (no-op: recover.sh har allerede startet den — SERVICE_ACTIVE=1 i update.state)
health_is "$NV" "$CB" || die "$C svarer ikke efter genopretningen"
echo "OK: recover.sh skiftede til $C"

step "7. recover.sh igen: intet at gøre"
S1=$(sha256sum "$W/status.json")
"$RECOVER" | tee "$T/recover2.txt"
grep -q 'intet at gøre' "$T/recover2.txt" && [ "$(cur)" = "$C" ] && [ "$S1" = "$(sha256sum "$W/status.json")" ] || { cat "$W/status.json"; cat "$T/helper-f.log" 2>/dev/null | tail -20; die "recover.sh ændrede noget, da alt var i orden"; }

step "8. Brudt symlink → recover.sh vælger den nyeste godkendte version"
systemctl stop hypervisionplc-scada
rm -f "$APP"
"$RECOVER"
[ "$(cur)" = "$C" ] || die "recover: forventede $C, fik $(cur)"
systemctl start hypervisionplc-scada
health_is "$NV" "$CB" || die "$C svarer ikke"

step "9. scada-tool update rollback → $B (og frem igen)"
scada-tool --yes update rollback || die "scada-tool update rollback fejlede"
[ "$(cur)" = "$B" ] && [ "$(prev)" = "$C" ] || die "rollback: aktuel $(cur), forrige $(prev)"
health_is "$NV" "$NB" || die "$B svarer ikke efter rollback"
scada-tool --yes update rollback || die "scada-tool update rollback (frem igen) fejlede"
[ "$(cur)" = "$C" ] || die "rollback frem igen: aktuel $(cur)"
health_is "$NV" "$CB" || die "$C svarer ikke"

step "10. Hel version uden .ok og ingen afbrudt opdatering → recover.sh skifter IKKE"
systemctl stop hypervisionplc-scada
rm -f "$REL/$C/.ok"
"$RECOVER" | tee "$T/recover10.txt"
[ "$(cur)" = "$C" ] && grep -q 'ADVARSEL' "$T/recover10.txt" || die "recover skiftede væk fra en hel version uden afbrudt opdatering"
systemctl start hypervisionplc-scada        # recover.sh starter kun efter et skift eller ved opstart — en bevidst stoppet tjeneste forbliver stoppet
: > "$REL/$C/.ok"
health_is "$NV" "$CB" || die "$C svarer ikke"

step "11. Databasekopien kan ikke gendannes → den bevares som failed-restore-*.db"
systemctl stop hypervisionplc-scada
ln -sfn "$REL/$F" "$APP"                                         # som et strømsvigt efter skiftet til $F
printf 'FROM_REL=%s\nPREV_REL=%s\nDB_COPY=1\nDB_SCHEMA=%s\nTO=%s\nBUILD=%s\nSERVICE_ACTIVE=1\nTS=%s\n' "$C" "$B" "$SCHEMA0" "$NV" "$FB" "$(date +%s)" > "$W/update.state"
head -c 20000 /dev/urandom > "$W/update-db.sqlite"; chmod 0600 "$W/update-db.sqlite"
sql "UPDATE meta SET value = '998' WHERE key = 'schema_version'" >/dev/null
sql "INSERT OR REPLACE INTO meta(key, value) VALUES ('ci_r', 'ja')" >/dev/null
"$RECOVER" | tee "$T/recover11.txt"
[ "$(cur)" = "$C" ] || die "recover: forventede $C, fik $(cur)"
ls "$W"/failed-restore-*.db >/dev/null 2>&1 || die "den ubrugelige kopi er ikke bevaret"
grep -q 'kunne ikke gendannes' "$W/status.json" && grep -q 'failed-restore-' "$W/status.json" || die "status nævner ikke den bevarede kopi"
[ "$(marker ci_r)" = ja ] || die "databasen er ændret, selv om gendannelsen fejlede"
health_is "$NV" "$CB" || die "$C svarer ikke"

step "11b. Afbrudt opdatering over 1 time gammel, hel version → ingen automatisk tilbagerulning (kode eller database)"
systemctl stop hypervisionplc-scada
ln -sfn "$REL/$F" "$APP"
printf 'FROM_REL=%s\nPREV_REL=%s\nDB_COPY=1\nDB_SCHEMA=%s\nTO=%s\nBUILD=%s\nSERVICE_ACTIVE=1\nTS=%s\n' "$C" "$B" "$SCHEMA0" "$NV" "$FB" "$(( $(date +%s) - 7200 ))" > "$W/update.state"
cp "$W/last-update-db.sqlite" "$W/update-db.sqlite" 2>/dev/null || head -c 4096 /dev/zero > "$W/update-db.sqlite"
sql "INSERT OR REPLACE INTO meta(key, value) VALUES ('ci_old', 'ja')" >/dev/null
"$RECOVER" | tee "$T/recover11b.txt"
[ "$(cur)" = "$F" ] || die "recover skiftede væk fra den hele version trods en gammel afbrydelse (aktuel $(cur))"
[ "$(state)" = failed ] && grep -q 'over 1 time' "$W/status.json" || die "status nævner ikke den gamle afbrydelse"
[ ! -e "$W/update.state" ] && ls "$W"/interrupted-update-*.db >/dev/null 2>&1 || die "tilstand/kopi er ikke gemt til side"
[ "$(marker ci_old)" = ja ] || die "databasen blev gendannet trods en gammel afbrydelse"
health_is "$NV" "$FB" || die "$F startede ikke"
systemctl stop hypervisionplc-scada
ln -sfn "$REL/$C" "$APP"                                          # tilbage til udgangspunktet for de næste trin
systemctl start hypervisionplc-scada
health_is "$NV" "$CB" || die "$C svarer ikke"

step "11c. Strømsvigt for over 1 time siden (vægur), men ingen databaseskrivning efter opdateringen → normal tilbagerulning med DB-regel"
systemctl stop hypervisionplc-scada
scada-tool update db-snapshot "$W/update-db.sqlite" >/dev/null || die "kunne ikke tage en databasekopi"
TSO=$(( $(date +%s) - 7200 ))
ln -sfn "$REL/$F" "$APP"
printf 'FROM_REL=%s\nPREV_REL=%s\nDB_COPY=1\nDB_SCHEMA=%s\nTO=%s\nBUILD=%s\nSERVICE_ACTIVE=1\nTS=%s\n' "$C" "$B" "$SCHEMA0" "$NV" "$FB" "$TSO" > "$W/update.state"
sql "UPDATE meta SET value = '998' WHERE key = 'schema_version'" >/dev/null     # $F migrerede lige efter skiftet …
sql "INSERT OR REPLACE INTO meta(key, value) VALUES ('ci_c', 'ja')" >/dev/null
for f in "$DATA/scada.db" "$DATA/scada.db-wal"; do [ -e "$f" ] && touch -d "@$((TSO + 60))" "$f"; done   # … og så gik strømmen
"$RECOVER" | tee "$T/recover11c.txt"
[ "$(cur)" = "$C" ] && [ "$(state)" = rolled_back ] || die "ingen normal tilbagerulning trods ingen databaseskrivning efter TS (aktuel $(cur))"
[ "$(marker ci_c)" = - ] && grep -q 'Databasen er gendannet' "$W/update.log" || die "DB-reglen blev ikke brugt"
health_is "$NV" "$CB" || die "$C svarer ikke"

step "12. Pakke uden hjul → install.sh afviser (exit 3) gennem den nye hjælper, intet ændret"
GB=$(next_build "$NB" 5)
variant "$GB" "$T/g.tar" nowheels
stage "$T/g.tar"
if NEW_TIMEOUT=30 "$HELPER"; then die "hjælperen meldte succes uden hjul"; fi
[ "$(state)" = failed ] && grep -q 'Platformen eller pakken' "$W/status.json" && grep -q 'intet er ændret' "$W/status.json" || die "status efter exit 3"
[ "$(cur)" = "$C" ] && [ ! -e "$REL/$NV-b$GB" ] || die "noget er ændret efter exit 3"
health_is "$NV" "$CB" || die "$C svarer ikke"

step "13. For lidt diskplads → install.sh afviser (exit 4), intet ændret"
HB=$(next_build "$NB" 6)
variant "$HB" "$T/h.tar"
stage "$T/h.tar"
if SCADA_MIN_FREE_KB=999999999999 NEW_TIMEOUT=30 "$HELPER"; then die "hjælperen meldte succes uden plads"; fi
[ "$(state)" = failed ] && grep -q 'diskplads' "$W/status.json" || die "status efter exit 4"
[ "$(cur)" = "$C" ] && [ ! -e "$REL/$NV-b$HB" ] || die "noget er ændret efter exit 4"
health_is "$NV" "$CB" || die "$C svarer ikke"

step "14. En pakke fra før v6.30.0 afvises af den nye hjælper"
stage "$OLD"
if "$HELPER"; then die "den gamle pakke blev installeret"; fi
[ "$(state)" = failed ] && grep -q 'før v6.30.0' "$W/status.json" && [ "$(cur)" = "$C" ] || die "den gamle pakke er ikke afvist"
health_is "$NV" "$CB" || die "$C svarer ikke"

step "15. Afbrudt opdatering UDEN genstart (update.state findes) → den næste opdatering genopretter først og fortsætter"
KB=$(next_build "$NB" 7); K="$NV-b$KB"
variant "$KB" "$T/k.tar"
stage "$T/k.tar"
kill_after_switch "$K"
sql "UPDATE meta SET value = '998' WHERE key = 'schema_version'" >/dev/null
sql "INSERT OR REPLACE INTO meta(key, value) VALUES ('ci_k', 'ja')" >/dev/null
LB=$(next_build "$NB" 8); L="$NV-b$LB"
variant "$LB" "$T/l.tar"
stage "$T/l.tar"
NEW_TIMEOUT=120 "$HELPER" || die "opdateringen efter en afbrudt opdatering fejlede"
grep -q 'genopretter først' "$W/update.log" && grep -q 'Databasen er gendannet' "$W/update.log" || die "genopretningen kørte ikke først"
[ "$(state)" = done ] && [ "$(cur)" = "$L" ] && [ "$(prev)" = "$C" ] || die "efter 15: aktuel $(cur), forrige $(prev) (forventet $L / $C)"
[ "$(marker ci_k)" = - ] || die "databasekopien fra den afbrudte opdatering er ikke gendannet"
health_is "$NV" "$LB" || die "$L svarer ikke"

step "16. OnFailure-vejen: afbrudt efter skiftet, tjenesten kører på den nye version → recover.sh stopper den og skifter"
MB=$(next_build "$NB" 9); M="$NV-b$MB"
variant "$MB" "$T/m.tar"
stage "$T/m.tar"
kill_after_switch "$M"
systemctl start hypervisionplc-scada
health_is "$NV" "$MB" || die "$M kører ikke (forudsætning)"
"$RECOVER" | tee "$T/recover16.txt"
grep -q 'stoppes før' "$T/recover16.txt" && [ "$(cur)" = "$L" ] || die "recover.sh stoppede ikke og skiftede ikke (aktuel $(cur))"
health_is "$NV" "$LB" || die "$L svarer ikke efter genopretningen (recover.sh starter den, når den kørte før)"

step "17. Boot-vejen: uden opstart startes en stoppet tjeneste ikke, ved opstart gør den"
systemctl stop hypervisionplc-scada
STUB_SYSTEM_STATE=running "$RECOVER"
sleep 2
if systemctl is-active --quiet hypervisionplc-scada; then die "recover.sh startede en bevidst stoppet tjeneste"; fi
STUB_SYSTEM_STATE=starting "$RECOVER"
health_is "$NV" "$LB" || die "recover.sh startede ikke tjenesten ved opstart"

step "18. Hjælperen stoppes rent efter skiftet, den nye version kører sundt → næste opdatering godkender den (ingen tilbagerulning)"
NNB=$(next_build "$NB" 12); N="$NV-b$NNB"
variant "$NNB" "$T/n.tar"
stage "$T/n.tar"
setsid sh -c "NEW_TIMEOUT=120 exec $HELPER" > "$T/helper-n.log" 2>&1 &
HP=$!
i=0
while [ "$(cur)" != "$N" ]; do
    kill -0 "$HP" 2>/dev/null || die "hjælperen sluttede før skiftet"
    i=$((i + 1)); [ "$i" -lt 6000 ] || die "symlinket blev aldrig skiftet til $N"
    sleep 0.1
done
pkill -9 -f 'apply-update.sh' 2>/dev/null || true             # kun hjælperen og install.sh — ikke SCADA-tjenesten
pkill -9 -f 'deploy/install.sh' 2>/dev/null || true
sleep 1
[ ! -f "$REL/$N/.ok" ] && [ -f "$W/update.state" ] || die "forudsætning: $N uden .ok og update.state"
systemctl start hypervisionplc-scada
health_is "$NV" "$NNB" || die "$N kører ikke (forudsætning)"
sql "INSERT OR REPLACE INTO meta(key, value) VALUES ('ci_n', 'ja')" >/dev/null     # data skrevet af den nye version
ONB=$(next_build "$NB" 13); O="$NV-b$ONB"
variant "$ONB" "$T/o.tar"
stage "$T/o.tar"
NEW_TIMEOUT=120 "$HELPER" || die "opdateringen efter en rent afbrudt opdatering fejlede"
grep -q 'svarer sundt - den godkendes' "$W/update.log" || die "den kørende $N blev ikke godkendt"
grep -q 'Databasen er gendannet' "$W/update.log" && die "databasen blev gendannet, selv om $N kørte sundt"
[ "$(state)" = done ] && [ "$(cur)" = "$O" ] && [ "$(prev)" = "$N" ] || die "efter 18: aktuel $(cur), forrige $(prev) (forventet $O / $N)"
[ "$(marker ci_n)" = ja ] || die "data fra $N er tabt"
health_is "$NV" "$ONB" || die "$O svarer ikke"

step "Færdig"
ls -la "$REL"
echo "OK: alle OTA-scenarier bestået ($OV -> $NV)"
