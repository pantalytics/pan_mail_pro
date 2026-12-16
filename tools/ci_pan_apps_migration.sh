#!/usr/bin/env bash
#
# Rehearse the move onto pan_apps on a database paired the old way.
#
#   tools/ci_pan_apps_migration.sh
#   # The series is the manifest's; PAN_CI_SUFFIX lets two run side by side.
#   FROM_TAG=v19.0.42.2.0 PAN_APPS_SRC=~/odoo-pantalytics-app-store tools/ci_pan_apps_migration.sh
#
# 1. Install FROM_TAG (Mail Pro pairing to Pantalytics itself, no pan_apps),
#    give it accounts and mailboxes on all three providers (fake
#    credentials), and pair it through its own Connect against a stand-in
#    platform that signs with a key of its own (tools/pan_apps_migration/platform_stub.py).
# 2. `-u pan_mail_pro` to this checkout with pan_apps on the addons path, and
#    check every credential, mailbox and sync setting is as it was, the
#    scripts in migrations/ ran, the database is still connected, still
#    sends through its mailbox and still draws Settings, before pan_apps has
#    paired.
# 3. Pair pan_apps against the same stand-in, one heartbeat: Mail Pro's own
#    heartbeat stops and the carried `mail_pro` answer lands on its row.
# 4. On a copy of step 1's database, this checkout WITHOUT pan_apps on the
#    addons path: what `-u` and a plain start do. Recorded, not asserted.
#
# Not in CI: like tools/ci_rename_rehearsal.sh it is a rollout rehearsal.
# Docker only. PAN_APPS_REF / PAN_APPS_SRC as tools/pan_apps_fetch.sh.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
SERIES=$(python3 -c "import ast;print('.'.join(ast.literal_eval(open('$REPO/pan_mail_pro/__manifest__.py').read())['version'].split('.')[:2]))")
# The last release of the series that paired to Pantalytics itself.
case "$SERIES" in
    19.0) DEFAULT_TAG=v19.0.54.0.0 ;;
    *) DEFAULT_TAG=v${SERIES}.42.2.1 ;;
esac
FROM_TAG=${FROM_TAG:-$DEFAULT_TAG}
LOG_DIR=${LOG_DIR:-$REPO}
IMAGE="${ODOO_IMAGE:-odoo}:${SERIES}"
P=pan_pam${PAN_CI_SUFFIX:-}
NET=${P}_net DB=${P}_db ODOO=${P}_odoo
PORT=8999

WORK=$(mktemp -d)
cleanup() {
    if [ -z "${KEEP:-}" ]; then
        docker rm -fv "$ODOO" "$DB" >/dev/null 2>&1 || true
        docker network rm "$NET" >/dev/null 2>&1 || true
        rm -rf "$WORK"
    fi
}
trap cleanup EXIT

mkdir -p "$WORK/old" "$WORK/pan-apps" "$WORK/out" "$LOG_DIR"
git -C "$REPO" archive "$FROM_TAG" | tar -x -C "$WORK/old"
"$REPO/tools/pan_apps_fetch.sh" "$WORK/pan-apps" "$SERIES"
chmod -R a+rX "$WORK"
chmod 777 "$WORK/out"

docker rm -fv "$ODOO" "$DB" >/dev/null 2>&1 || true
docker network create "$NET" >/dev/null 2>&1 || true
docker run -d --name "$DB" --network "$NET" -e POSTGRES_USER=odoo \
    -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres postgres:16 >/dev/null
for _ in $(seq 1 60); do
    docker exec "$DB" pg_isready -h localhost -U odoo >/dev/null 2>&1 && break
    sleep 1
done

read -r PRIV PUB < <(docker run --rm -v "$REPO/tools/pan_apps_migration:/r:ro" \
    --entrypoint python3 "$IMAGE" /r/platform_stub.py keygen)

# One container for every step, the stand-in running beside Odoo on
# 127.0.0.1: both modules take a plain-http platform only on a local address.
docker run -d --name "$ODOO" --network "$NET" \
    -v "$WORK/old:/mnt/old:ro" -v "$REPO:/mnt/head:ro" \
    -v "$WORK/pan-apps:/mnt/pan-apps:ro" -v "$WORK/out:/mnt/out" \
    -e PAN_STUB_PRIVATE_KEY="$PRIV" -e PAN_STUB_LOG=/mnt/out/platform.jsonl \
    -e PAN_MAIL_PRO_LICENSE_URL="http://127.0.0.1:$PORT" \
    -e PAN_MAIL_PRO_LICENSE_PUBLIC_KEY="$PUB" \
    -e PAN_APPS_SERVER_URL="http://127.0.0.1:$PORT" -e PAN_APPS_PUBLIC_KEY="$PUB" \
    --entrypoint sleep "$IMAGE" infinity >/dev/null
docker exec -d "$ODOO" python3 /mnt/head/tools/pan_apps_migration/platform_stub.py \
    serve "$PORT" /mnt/out/platform.jsonl

CORE=/usr/lib/python3/dist-packages/odoo/addons
OLD_PATH="$CORE,/mnt/old"
NEW_PATH="$CORE,/mnt/head,/mnt/pan-apps"
BARE_PATH="$CORE,/mnt/head"
DBARGS=(--db_host="$DB" --db_port=5432 --db_user=odoo --db_password=odoo)

odoo() {  # $1 db, $2 addons path, rest: odoo arguments
    local db=$1 path=$2
    shift 2
    docker exec "$ODOO" odoo -d "$db" "${DBARGS[@]}" --addons-path="$path" \
        --stop-after-init --max-cron-threads=0 "$@"
}
shell() {  # $1 db, $2 addons path, $3 phase
    echo "exec(open('/mnt/head/tools/pan_apps_migration/steps.py').read()); run('$3')" \
        | docker exec -i "$ODOO" odoo shell -d "$1" "${DBARGS[@]}" --addons-path="$2" \
            --no-http --log-level=warn 2>&1
}
psql() {
    docker exec "$DB" psql -U odoo -d "$1" -tAc "$2"
}

FAILED=0
phase() {  # $1 log name; stdin: the phase's output
    tee "$LOG_DIR/pan-apps-$1.log" | grep -E '^REHEARSAL|Traceback|ERROR' || true
}
passed() {  # $1 log name: the phase ended, with no failure
    grep -q '^REHEARSAL-DONE .* 0$' "$LOG_DIR/pan-apps-$1.log"
}

echo "== 1. ${FROM_TAG}, paired the old way"
odoo rehearsal "$OLD_PATH" -i pan_mail_pro,crm --without-demo=all --log-level=warn \
    > "$LOG_DIR/pan-apps-install.log" 2>&1
shell rehearsal "$OLD_PATH" seed | phase seed
passed seed || { echo "Step 1 failed; nothing to upgrade."; exit 1; }
docker exec "$DB" createdb -U odoo -T rehearsal rehearsal_bare

echo "== 2. -u pan_mail_pro to $(git -C "$REPO" describe --always --dirty) with pan_apps"
set +e
odoo rehearsal "$NEW_PATH" -u pan_mail_pro --log-level=info > "$LOG_DIR/pan-apps-upgrade.log" 2>&1
UP=$?
set -e
echo "-u exit code: $UP"
if grep -nE ' (ERROR|CRITICAL) |Traceback' "$LOG_DIR/pan-apps-upgrade.log"; then
    echo "REHEARSAL upgrade FAIL the upgrade log has an ERROR or a Traceback"
    FAILED=1
else
    echo "REHEARSAL upgrade PASS no ERROR or Traceback in the upgrade log"
fi
grep -E 'pan_apps|module pan_mail_pro' "$LOG_DIR/pan-apps-upgrade.log" | grep -iE 'loading|install|init' | head -5 || true
shell rehearsal "$NEW_PATH" after_upgrade | phase upgrade
passed upgrade || FAILED=1

echo "== 3. pan_apps pairs and carries mail_pro"
shell rehearsal "$NEW_PATH" pair_pan_apps | phase carried
passed carried || FAILED=1

echo "== 4. this checkout without pan_apps on the addons path (copy of step 1)"
set +e
odoo rehearsal_bare "$BARE_PATH" -u pan_mail_pro --log-level=info > "$LOG_DIR/pan-apps-bare-u.log" 2>&1
echo "-u pan_mail_pro exit code: $?"
set -e
grep -nE 'pan_apps|pan_mail_pro.*(skip|depend|not available|not installable)|WARNING|ERROR' \
    "$LOG_DIR/pan-apps-bare-u.log" | head -15 || true
echo "after -u: $(psql rehearsal_bare "SELECT name||' '||state||' '||coalesce(latest_version,'') FROM ir_module_module WHERE name IN ('pan_mail_pro','pan_apps')" | tr '\n' ';')"
shell rehearsal_bare "$BARE_PATH" without_pan_apps > "$LOG_DIR/pan-apps-bare-start.log" 2>&1 || true
grep -nE '^REHEARSAL|skip|depend|not available|WARNING|ERROR' "$LOG_DIR/pan-apps-bare-start.log" | cut -c1-400 | head -30 || true

if [ "$FAILED" != 0 ]; then
    echo "pan_apps migration rehearsal: FAILED (logs in $LOG_DIR/pan-apps-*.log)"
    exit 1
fi
echo "pan_apps migration rehearsal: every check passed"
