#!/usr/bin/env bash
#
# A running Odoo with this module installed and enough rows in it to look at.
# The point is the settings page and the mailbox screens: a view renders or it
# does not, and the test suite cannot see a checklist that runs the full width
# of a 2000px window.
#
#   tools/ui_preview.sh          # boot (or rebuild) http://localhost:8069
#   tools/ui_preview.sh --update # re-apply views/assets after an edit
#   tools/ui_preview.sh --stop   # throw it away
#
# Login: admin / admin. The seed data is fake and the database is a throwaway;
# nothing here is a substitute for tools/ci.sh.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
# PAN_CI_SUFFIX and PAN_UI_PORT let two series run next to each other.
SUFFIX=${PAN_CI_SUFFIX:-}
PORT=${PAN_UI_PORT:-8069}
URL=http://localhost:$PORT
NET=pan_ui_net$SUFFIX; DB=pan_ui_db$SUFFIX; ODOO=pan_ui_odoo$SUFFIX; DBNAME=ui_db
SERIES=$(python3 -c "import ast;print('.'.join(ast.literal_eval(open('$REPO/pan_mail_pro/__manifest__.py').read())['version'].split('.')[:2]))")
MODE=${1:-boot}
# The CI-only addons, copied out of tools/ci_addons/ with their manifest under
# the name Odoo reads; in the repository it is `__manifest__.ci`, so no host
# offers them in Apps (tools/ci_addons_stage.sh says why).
CI_ADDONS=${PAN_UI_CI_ADDONS:-${TMPDIR:-/tmp}/pan_ui_ci_addons$SUFFIX}
# pan_apps, which Mail Pro depends on, from its own repository
# (tools/pan_apps_fetch.sh; PAN_APPS_REF or PAN_APPS_SRC pick which).
PAN_APPS_DIR=${PAN_UI_PAN_APPS:-${TMPDIR:-/tmp}/pan_ui_pan_apps$SUFFIX}

# Never the real platform: pan_apps (and Mail Pro, which takes pan_apps'
# address) are pointed at a closed port on this machine, so a click on
# Connection or a store page fails here instead of pairing with production.
# The browser check stands in what it needs (pan_mail_pro_ci_platform).
PLATFORM_ENV=(-e PAN_APPS_SERVER_URL=${PAN_UI_PLATFORM_URL:-http://127.0.0.1:9})

odoo_cli() {
    docker run --rm --network "$NET" "${PLATFORM_ENV[@]}" -v "$REPO:/mnt/extra-addons:ro" -v "$CI_ADDONS:/mnt/ci-addons:ro" -v "$PAN_APPS_DIR:/mnt/pan-apps:ro" \
        --entrypoint odoo "${ODOO_IMAGE:-odoo}:${SERIES}" -d "$DBNAME" \
        --db_host="$DB" --db_port=5432 --db_user=odoo --db_password=odoo \
        --addons-path=/usr/lib/python3/dist-packages/odoo/addons,/mnt/extra-addons,/mnt/ci-addons,/mnt/pan-apps \
        --stop-after-init --max-cron-threads=0 --log-level=warn "$@"
}

if [ "$MODE" = "--stop" ]; then
    docker rm -fv "$ODOO" "$DB" >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
    rm -rf "$CI_ADDONS" "$PAN_APPS_DIR"
    echo "stopped."
    exit 0
fi

if [ "$MODE" = "--update" ]; then
    "$REPO/tools/ci_addons_stage.sh" "$CI_ADDONS"
    "$REPO/tools/pan_apps_fetch.sh" "$PAN_APPS_DIR" "$SERIES"
    odoo_cli -u pan_mail_pro
    docker restart "$ODOO" >/dev/null
    echo "updated — reload $URL"
    exit 0
fi

docker rm -fv "$ODOO" "$DB" >/dev/null 2>&1 || true
"$REPO/tools/ci_addons_stage.sh" "$CI_ADDONS"
"$REPO/tools/pan_apps_fetch.sh" "$PAN_APPS_DIR" "$SERIES"
docker network create "$NET" >/dev/null 2>&1 || true
docker run -d --name "$DB" --network "$NET" \
    -e POSTGRES_USER=odoo -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres postgres:16 >/dev/null
echo -n "Waiting for Postgres"
for _ in $(seq 1 60); do
    docker exec "$DB" pg_isready -h localhost -U odoo >/dev/null 2>&1 && break
    echo -n "."; sleep 1
done
echo " ready."

# The second module is the dark mode Enterprise has and the community image
# does not; tools/ci_addons/pan_mail_pro_ci_dark/ says why. The third answers
# the pairing start the Inbox's gate asks the platform for, while the check
# says so; tools/ci_addons/pan_mail_pro_ci_platform/ says why.
odoo_cli -i pan_mail_pro,pan_mail_pro_ci_dark,pan_mail_pro_ci_platform --without-demo=all
docker run -d --name "$ODOO" --network "$NET" -p "$PORT:8069" "${PLATFORM_ENV[@]}" \
    -v "$REPO:/mnt/extra-addons:ro" -v "$CI_ADDONS:/mnt/ci-addons:ro" -v "$PAN_APPS_DIR:/mnt/pan-apps:ro" --entrypoint odoo "${ODOO_IMAGE:-odoo}:${SERIES}" \
    -d "$DBNAME" --db_host="$DB" --db_port=5432 --db_user=odoo --db_password=odoo \
    --addons-path=/usr/lib/python3/dist-packages/odoo/addons,/mnt/extra-addons,/mnt/ci-addons,/mnt/pan-apps \
    --max-cron-threads=0 --log-level=warn --dev=xml >/dev/null

echo -n "Waiting for Odoo"
for _ in $(seq 1 60); do
    curl -sf --noproxy '*' -o /dev/null $URL/web/login && break
    echo -n "."; sleep 1
done
echo " ready."

# A database mid-setup: a provider with its registration, the internal domains,
# a notification mailbox and two mailboxes that have stopped. Every branch of
# the checklist is on screen at once, which is what makes it worth looking at.
python3 "$REPO/tools/ui_seed.py" "$DBNAME" "$URL"

echo "$URL — admin / admin"
