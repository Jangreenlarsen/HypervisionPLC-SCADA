#!/bin/sh
# Katastrofeøvelsen (DRI-2) i CI-containeren: debian:13 som root, uden systemd (systemctl-stub.sh simulerer SCADA-tjenesten).
# Samme øvelse som docs/KATASTROFEOEVELSE.md, men automatisk — "maskine A" går tabt, "maskine B" er en ren installation:
#
#   sh .github/ci/dr-test.sh <pakke>
#
#   1. maskine A: pakken installeres med install.sh; admin skifter engangsadgangskoden, opretter en bruger og en tegning
#   2. Kør backup nu (som i System › Backup): den planlagte backup laver katastrofekopien scada-db-*.db.gz — den hentes som en admin
#      ville gøre det (GET /api/backup/files/<navn>); den er privat (0600, ejet af scada), uden sessioner og uden secrets.json
#   3. maskine A slettes helt (tjeneste, program, data, secrets.json, miljøfil, brugeren scada) — kun den hentede fil er tilbage
#   4. maskine B: ren installation (nyt skema-tomt data, ny engangsadgangskode, ny secrets.json)
#   5. scada-tool backup restore FIL.db.gz, og så kontrolleres: brugeren kan logge ind med SIN adgangskode, adminkontoen har den gamle
#      adgangskode, tegningen og auditloggen er der, A's session virker IKKE, secrets.json er ikke kommet med
#   6. fejlveje: en kopi med nyere skema, en afkortet fil og en fil, der ikke er en SCADA-database, afvises — databasen er urørt
#
# Et fejlet trin stopper øvelsen med en fejl (::error::) og viser tjenestens log. Resultatet (varighed, trin) skrives til jobbets
# opsummering — det er "Øvelseslog" i KATASTROFEOEVELSE.md.
set -eu
PKG=$1
APP=/opt/hypervisionplc-scada
REL=/opt/hypervisionplc-scada-releases
DATA=/var/lib/hypervisionplc-scada
ENVF=/etc/hypervisionplc-scada.env
URL=http://127.0.0.1:8000
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d)
LOG="$T/oevelseslog.txt"
START=$(date +%s)
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export SCADA_STABLE_S=3            # (kun test: install.sh venter ellers 15 s mellem to sunde svar)

A_ADMIN_PW="Maskine-A-admin-Pw1"
DR_USER=drtest
DR_PW="Katastrofe-Oevelse-Pw2"            # engangsadgangskoden, admin giver brugeren (must_change_password)
DR_NEWPW="Egen-Adgangskode-Efter-Skift3"  # brugerens egen adgangskode — den, der skal virke på maskine B

step() { echo; echo "======== $*"; printf '%s  %s\n' "$(date +%H:%M:%S)" "$*" >> "$LOG"; }
dump() {
    echo "--- server (sidste 60 linjer)"; tail -n 60 /var/log/scada-stub.log 2>/dev/null || true
    echo "--- $DATA"; ls -la "$DATA" "$DATA/backups" 2>/dev/null || true
}
die() { echo "::error::$*"; dump; exit 1; }
# SQL mod den rigtige database som tjenestens bruger (root må ikke efterlade -wal/-shm, tjenesten ikke kan skrive)
sql() { setpriv --reuid=scada --regid=scada --init-groups -- python3 -c 'import sqlite3, sys
c = sqlite3.connect(sys.argv[1]); r = c.execute(sys.argv[2]).fetchall(); c.commit(); print(r[0][0] if r else "")' "$DATA/scada.db" "$1"; }
# SQL mod en fil (en udpakket kopi), som root
sqlfile() { python3 -c 'import sqlite3, sys
c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True); r = c.execute(sys.argv[2]).fetchall(); print(r[0][0] if r else "")' "$1" "$2"; }
health_ok() {
    i=0
    while [ "$i" -lt "${1:-120}" ]; do
        if curl -fsS "$URL/api/health" > "$T/h.json" 2>/dev/null; then return 0; fi
        sleep 1; i=$((i + 1))
    done
    return 1
}
# login BRUGER ADGANGSKODE COOKIEFIL → HTTP-koden
login() {
    printf '{"username":"%s","password":"%s"}' "$1" "$2" > "$T/login.json"
    curl -sS -o "$T/login.out" -w '%{http_code}' -c "$3" -H 'Content-Type: application/json' -d @"$T/login.json" "$URL/api/auth/login"
}
install_machine() {
    rm -rf "$T/pkg"; mkdir -p "$T/pkg"
    tar -xf "$PKG" -C "$T/pkg"
    sh "$T/pkg/scada/deploy/install.sh" > "$T/install.log" 2>&1 || { cat "$T/install.log"; die "install.sh fejlede ($1)"; }
    health_ok 120 || die "serveren svarer ikke efter installationen ($1)"
    [ -s "$DATA/initial-admin-password.txt" ] || die "ingen engangsadgangskode til admin ($1)"
}

step "Forberedelse"
apt-get update -qq
apt-get install -y -qq python3 python3-venv curl ca-certificates procps openssl jq >/dev/null
install -m 0755 "$HERE/systemctl-stub.sh" /usr/local/sbin/systemctl
python3 --version
. /etc/os-release; echo "$PRETTY_NAME"
mkdir -p "$T/dr"

step "1. Maskine A: installation, bruger og tegning"
install_machine A
OLDPW=$(cat "$DATA/initial-admin-password.txt")
[ "$(login admin "$OLDPW" "$T/a.jar")" = 200 ] || die "admin kan ikke logge ind med engangsadgangskoden"
printf '{"old_password":"%s","new_password":"%s"}' "$OLDPW" "$A_ADMIN_PW" > "$T/pw.json"
curl -fsS -b "$T/a.jar" -H 'Content-Type: application/json' -d @"$T/pw.json" "$URL/api/auth/password" || die "adgangskoden kunne ikke skiftes"
[ "$(login admin "$A_ADMIN_PW" "$T/a.jar")" = 200 ] || die "admin kan ikke logge ind med den nye adgangskode"
printf '{"username":"%s","role":"operator","password":"%s"}' "$DR_USER" "$DR_PW" > "$T/user.json"
curl -fsS -b "$T/a.jar" -H 'Content-Type: application/json' -d @"$T/user.json" "$URL/api/users" > /dev/null || die "brugeren kunne ikke oprettes"
# en ny bruger skal skifte adgangskode ved første login (must_change_password) — ellers afviser serveren alt andet med 403
[ "$(login "$DR_USER" "$DR_PW" "$T/a-user.jar")" = 200 ] || die "$DR_USER kan ikke logge ind med engangsadgangskoden"
printf '{"old_password":"%s","new_password":"%s"}' "$DR_PW" "$DR_NEWPW" > "$T/pw2.json"
curl -fsS -b "$T/a-user.jar" -H 'Content-Type: application/json' -d @"$T/pw2.json" "$URL/api/auth/password" || die "$DR_USER kunne ikke skifte adgangskode"
[ "$(login "$DR_USER" "$DR_NEWPW" "$T/a-user.jar")" = 200 ] || die "$DR_USER kan ikke logge ind med den nye adgangskode"
cat > "$T/drawing.json" <<'EOF'
{"name": "Katastrofe-tegning", "svg": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 10 10\"><rect id=\"Tank\" width=\"5\" height=\"5\"/><text id=\"Niveau\">-</text></svg>"}
EOF
DRAWING=$(curl -fsS -b "$T/a.jar" -H 'Content-Type: application/json' -d @"$T/drawing.json" "$URL/api/drawings" | jq -r '.drawing.id') \
    || die "tegningen kunne ikke oprettes"
[ -n "$DRAWING" ] && [ "$DRAWING" != null ] || die "tegningen fik intet id"
AUDITS=$(sql "SELECT COUNT(*) FROM audit WHERE (action = 'user.create' AND target = '$DR_USER') OR (action = 'drawing.create' AND target = '$DRAWING')")
[ "$AUDITS" = 2 ] || die "forventede 2 auditposter på maskine A, fandt $AUDITS"
[ "$(sql "SELECT COUNT(*) FROM sessions")" -ge 1 ] || die "ingen session på maskine A (testen forudsætter en)"
[ -s "$DATA/secrets.json" ] || die "secrets.json findes ikke på A (testen af, at den ikke kommer med, forudsætter den)"
A_SECRETS_SHA=$(sha256sum "$DATA/secrets.json" | cut -c1-64)
echo "OK: A kører med brugeren $DR_USER og tegningen $DRAWING"

step "2. Kør backup nu → katastrofekopien hentes"
curl -fsS -b "$T/a.jar" -X POST "$URL/api/backup/run" > /dev/null || die "Kør backup nu fejlede"
NAME=""
i=0
while [ "$i" -lt 90 ]; do
    NAME=$(curl -fsS -b "$T/a.jar" "$URL/api/backup/files" | jq -r '[.[] | select(.kind | startswith("katastrofekopi"))][0].name // empty')
    [ -n "$NAME" ] && break
    sleep 2; i=$((i + 1))
done
[ -n "$NAME" ] || die "ingen katastrofekopi efter 3 minutter"
curl -fsS -b "$T/a.jar" -o "$T/dr/$NAME" "$URL/api/backup/files/$NAME" || die "katastrofekopien kunne ikke hentes"
gzip -t "$T/dr/$NAME" || die "katastrofekopien er ikke en gyldig .gz-fil"
[ "$(stat -c %a:%U "$DATA/backups/$NAME")" = 600:scada ] || die "kopien på serveren er ikke 0600 og ejet af scada ($(stat -c %a:%U "$DATA/backups/$NAME"))"
gunzip -c "$T/dr/$NAME" > "$T/dr/copy.db"
[ "$(sqlfile "$T/dr/copy.db" "PRAGMA integrity_check")" = ok ] || die "kopien består ikke integrity_check"
[ "$(sqlfile "$T/dr/copy.db" "SELECT COUNT(*) FROM sessions")" = 0 ] || die "kopien indeholder sessioner"
[ "$(sqlfile "$T/dr/copy.db" "SELECT COUNT(*) FROM users WHERE username IN ('admin', '$DR_USER')")" = 2 ] || die "kopien mangler brugerne"
if grep -q "$DR_PW\|$DR_NEWPW\|$A_ADMIN_PW" "$T/dr/copy.db"; then die "en adgangskode står i klartekst i kopien"; fi
# reel kontrol af, at hemmelighederne i secrets.json ikke er kommet med: ingen af filens tekstværdier står i kopien
python3 - "$DATA/secrets.json" "$T/dr/copy.db" <<'PY' || die "kopien indeholder noget fra secrets.json"
import json, sys
def leaves(x):
    if isinstance(x, dict):
        for v in x.values(): yield from leaves(v)
    elif isinstance(x, list):
        for v in x: yield from leaves(v)
    elif isinstance(x, str) and len(x) >= 8:
        yield x
secrets = list(leaves(json.load(open(sys.argv[1], encoding="utf-8"))))
raw = open(sys.argv[2], "rb").read()
bad = [v[:4] + "…" for v in secrets if v.encode() in raw]
if not secrets:
    sys.exit("secrets.json har ingen tekstværdier at sammenligne med")
if bad:
    sys.exit("fundet i kopien: " + ", ".join(bad))
print("OK: %d værdier fra secrets.json — ingen i kopien" % len(secrets))
PY
rm -f "$T/dr/copy.db"
scada-tool backup list | grep -q "$NAME" || die "scada-tool backup list viser ikke kopien"
SIZE=$(stat -c %s "$T/dr/$NAME")
echo "OK: $NAME ($SIZE bytes) er privat, konsistent og uden sessioner"

step "3. Maskine A slettes helt"
systemctl stop hypervisionplc-scada
rm -rf "$APP" "$REL" "$DATA" "$ENVF" /etc/hypervisionplc-scada /usr/local/lib/hypervisionplc-scada /var/lib/hypervisionplc-scada-update \
    /var/lib/hypervisionplc-scada-net /run/systemctl-stub /usr/local/sbin/scada-tool /usr/local/sbin/scada-maint /var/log/scada-stub.log
pkill -9 -u scada 2>/dev/null || true
sleep 1
userdel scada 2>/dev/null || true
id scada >/dev/null 2>&1 && die "brugeren scada findes stadig"
[ ! -e "$DATA" ] && [ ! -e "$APP" ] || die "maskine A er ikke væk"
curl -fsS "$URL/api/health" >/dev/null 2>&1 && die "serveren svarer stadig"
echo "OK: ingen data, ingen secrets.json, ingen tjeneste — kun $NAME er tilbage"

step "4. Maskine B: ren installation"
install_machine B
BPW=$(cat "$DATA/initial-admin-password.txt")
[ "$(sql "SELECT COUNT(*) FROM users")" = 1 ] || die "maskine B skulle kun have admin"
[ "$(sql "SELECT COUNT(*) FROM drawings")" = 0 ] || die "maskine B skulle ingen tegninger have"
echo "OK: B er ren (kun admin med en ny engangsadgangskode)"

step "5. scada-tool backup restore"
# fejlveje først: databasen skal være urørt
python3 - "$T/dr/$NAME" "$T/dr/nyere.db.gz" "$T/dr/afkortet.db.gz" "$T/dr/fremmed.db.gz" <<'PY'
import gzip, sqlite3, sys, tempfile, os
src, newer, cut, foreign = sys.argv[1:5]
raw = gzip.decompress(open(src, "rb").read())
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "x.db")
    open(p, "wb").write(raw)
    c = sqlite3.connect(p)
    c.execute("UPDATE meta SET value = '9999' WHERE key = 'schema_version'")
    c.commit(); c.close()
    open(newer, "wb").write(gzip.compress(open(p, "rb").read()))
    q = os.path.join(d, "y.db")
    c = sqlite3.connect(q); c.execute("CREATE TABLE t (x)"); c.commit(); c.close()
    open(foreign, "wb").write(gzip.compress(open(q, "rb").read()))
open(cut, "wb").write(open(src, "rb").read()[:300])
PY
for bad in nyere afkortet fremmed; do
    case "$bad" in nyere) want='NYERE' ;; afkortet) want='gyldig .gz' ;; *) want='ikke en SCADA-database' ;; esac
    if scada-tool --yes backup restore "$T/dr/$bad.db.gz" > "$T/bad.out" 2>&1; then die "restore af $bad.db.gz skulle være afvist"; fi
    cat "$T/bad.out"
    grep -q "$want" "$T/bad.out" || die "afvisningen af $bad.db.gz nævner ikke årsagen ('$want')"
    [ "$(sql "SELECT COUNT(*) FROM users")" = 1 ] || die "databasen er ændret af den afviste fil ($bad)"
    ls "$DATA"/*.restore.tmp >/dev/null 2>&1 && die "en halv kopi ($bad) ligger tilbage i $DATA"
done
scada-tool --yes backup restore "$T/dr/$NAME" || die "scada-tool backup restore fejlede"
health_ok 120 || die "serveren svarer ikke efter gendannelsen"
ls "$DATA"/backups/scada-before-restore-*.db >/dev/null 2>&1 || die "den nye maskines database blev ikke gemt før gendannelsen"

step "6. Kontrol"
[ "$(login "$DR_USER" "$DR_NEWPW" "$T/b.jar")" = 200 ] || die "brugeren $DR_USER kan ikke logge ind på B med sin egen (skiftede) adgangskode"
ROLE=$(curl -fsS -b "$T/b.jar" "$URL/api/auth/me" | jq -r '.role')
[ "$ROLE" = operator ] || die "brugerens rolle er '$ROLE', ikke operator"
curl -fsS -b "$T/b.jar" "$URL/api/drawings" | jq -e --arg id "$DRAWING" 'map(select(.id == $id)) | length == 1' >/dev/null || die "tegningen $DRAWING findes ikke på B"
[ "$(login admin "$A_ADMIN_PW" "$T/b-admin.jar")" = 200 ] || die "admin kan ikke logge ind på B med A's adgangskode"
[ "$(curl -s -o /dev/null -w '%{http_code}' -b "$T/a.jar" "$URL/api/auth/me")" = 401 ] || die "A's session virker på B (sessioner skulle ikke være med)"
[ "$(login admin "$BPW" "$T/b-old.jar")" != 200 ] || die "B's gamle engangsadgangskode virker stadig (databasen blev ikke udskiftet)"
[ "$(sql "SELECT COUNT(*) FROM audit WHERE (action = 'user.create' AND target = '$DR_USER') OR (action = 'drawing.create' AND target = '$DRAWING')")" = 2 ] \
    || die "auditloggen fra A mangler på B"
curl -fsS -b "$T/b-admin.jar" "$URL/api/backup/files" | jq -e 'type == "array"' >/dev/null || die "System › Backup virker ikke efter gendannelsen"
# secrets.json er maskine B's egen (ny): nøglen til A's kendte enheder er ikke kommet med (filens hash er en anden end A's)
[ -s "$DATA/secrets.json" ] || die "B har ingen secrets.json efter loginsene"
[ "$(sha256sum "$DATA/secrets.json" | cut -c1-64)" != "$A_SECRETS_SHA" ] || die "secrets.json på B er identisk med A's"
[ ! -e "$DATA/initial-admin-password.txt" ] || die "B's engangsadgangskode (initial-admin-password.txt) er ikke slettet efter gendannelsen"
[ "$(stat -c %a "$DATA/scada.db")" = 600 ] || die "scada.db har ikke rettighederne 0600 efter gendannelsen ($(stat -c %a "$DATA/scada.db"))"
[ "$(stat -c %U "$DATA/scada.db")" = scada ] || die "scada.db har ikke tjenestens ejer efter gendannelsen"
echo "OK: $DR_USER ($ROLE) logger ind med sin adgangskode, $DRAWING og auditloggen er der, A's session er væk"

END=$(date +%s)
ELAPSED=$((END - START))
echo
echo "Katastrofeøvelsen bestod på $ELAPSED s ($(. /etc/os-release; echo "$PRETTY_NAME"), pakke $(basename "$PKG"))"
{
    echo "### Katastrofeøvelse (DRI-2)"
    echo
    echo "- Pakke: \`$(basename "$PKG")\` på $(. /etc/os-release; echo "$PRETTY_NAME")"
    echo "- Varighed: $ELAPSED s (inkl. to installationer)"
    echo "- Katastrofekopi: \`$NAME\`, $SIZE bytes"
    echo "- Kontrolleret: bruger med egen adgangskode, tegning, auditlog, ingen sessioner, afvisning af nyere skema/afkortet/fremmed fil"
    echo
    echo '```'
    cat "$LOG"
    echo '```'
} > "$T/summary.md"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then cat "$T/summary.md" >> "$GITHUB_STEP_SUMMARY"; fi
rm -rf "$T"
