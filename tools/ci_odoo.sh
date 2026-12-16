#!/usr/bin/env bash
#
# Install this module into a real Odoo and run its suite. The whole thing --
# Postgres included -- runs in Docker, so it behaves identically on a GitHub
# runner, on a laptop and in a Claude cloud session.
#
#   tools/ci_odoo.sh                # fresh install + tests
#   tools/ci_odoo.sh --mode=upgrade # install the last release, upgrade, test
#   tools/ci_odoo.sh --mode=module-only  # fresh install with only pan_mail_pro/
#                                        # on the addons path, as Odoo.sh and
#                                        # the Apps store deploy it
#   tools/ci_odoo.sh --series=20.0  # another series: the checkout cut for it
#                                   # (tools/cut_series.sh) against odoo:20.0.
#                                   # What the series branch gets, measured
#                                   # on main before the port. Fresh and
#                                   # module-only; an upgrade has no tag there.
#
# Env:
#   KEEP_DB=1      leave the Postgres container running afterwards
#   TEST_TAGS=... run only these (default pan_mail_pro), e.g.
#                  /pan_mail_pro:TestCopyScreens while iterating
#   LOG_DIR=path   where to write the Odoo logs (default: repo root)
#   PAN_APPS_REF=  the pan_apps ref to fetch (default: the branch for the
#                  series, tools/pan_apps_fetch.sh), or
#   PAN_APPS_SRC=  a local checkout of odoo-pantalytics-app-store to take it from
#   ODOO_IMAGE=    the Odoo image repository (default odoo), e.g.
#                  mirror.gcr.io/library/odoo when Docker Hub rate-limits
#
# .github/workflows/ci.yml calls this file instead of inlining docker commands,
# so what CI runs and what you can run yourself cannot drift apart.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
MODE=fresh
WANT_SERIES=
for arg in "$@"; do
    case "$arg" in
        --mode=*) MODE="${arg#--mode=}" ;;
        --series=*) WANT_SERIES="${arg#--series=}" ;;
        *) echo "unknown argument: $arg" >&2; exit 2 ;;
    esac
done

LOG_DIR=${LOG_DIR:-$REPO}
mkdir -p "$LOG_DIR"

SERIES=$(python3 - "$REPO" <<'PY'
import ast, sys
manifest = ast.literal_eval(open(f"{sys.argv[1]}/pan_mail_pro/__manifest__.py").read())
print(".".join(manifest['version'].split('.')[:2]))
PY
)
# Another series than the manifest's: a copy of the checkout, cut for it,
# stands in for the checkout from here on. The loader refuses a manifest of
# another series, so there is no measuring 20 on a 19 tree as it stands.
CUT_TREE=
# Only main is cut. A checkout whose own series has an overlay in
# tools/series/ is a series branch already, and cutting it again measures
# nothing (#449): the 20.0 tree cut for 18.0 fails on ir.access. Decided on
# the tree, not the branch name, which reads `<n>/merge` on a pull request and
# `claude/port-...` on a push.
if [ -n "$WANT_SERIES" ] && [ "$WANT_SERIES" != "$SERIES" ] && [ -d "$REPO/tools/series/$SERIES" ]; then
    echo "This checkout is the ${SERIES} series branch; the ${WANT_SERIES} run is main's. Nothing to measure."
    exit 0
fi
if [ -n "$WANT_SERIES" ] && [ "$WANT_SERIES" != "$SERIES" ]; then
    if [ "$MODE" = "upgrade" ]; then
        echo "--series= with --mode=upgrade: no v${WANT_SERIES}.* release was cut from this tree; nothing to upgrade from." >&2
        exit 2
    fi
    CUT_TREE=$(mktemp -d)
    git -C "$REPO" ls-files -z --cached --others --exclude-standard | (cd "$REPO" && tar --null -T - -cf -) | tar -xf - -C "$CUT_TREE"
    "$REPO/tools/cut_series.sh" "$WANT_SERIES" "$CUT_TREE"
    chmod -R a+rX "$CUT_TREE"
    SERIES=$WANT_SERIES
fi
echo "Testing against Odoo ${SERIES} (mode: ${MODE})"

NET=pan_ci_net${PAN_CI_SUFFIX:-}
DB=pan_ci_db${PAN_CI_SUFFIX:-}
MAIL=pan_ci_mail${PAN_CI_SUFFIX:-}
# GreenMail speaks real IMAP4 and SMTP, so tests/test_imap_live.py exercises the
# protocols instead of a fake imaplib. The test users are declared here because
# GreenMail takes them on the command line; login is the local part.
MAIL_IMAGE=greenmail/standalone:2.1.8
MAIL_USERS='alice:secret@company.test,bob:secret@company.test'

cleanup() {
    if [ -z "${KEEP_DB:-}" ]; then
        docker rm -fv "$DB" >/dev/null 2>&1 || true
        docker rm -fv "$MAIL" >/dev/null 2>&1 || true
        docker network rm "$NET" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

# ---------------------------------------------------------------------------
# Postgres. A container rather than a GitHub service so the same script works
# where there are no service containers. 16 for every series: 20 uses
# any_value(), which Postgres added in 16, and 18 and 19 run on 16 as well.
# ---------------------------------------------------------------------------
docker rm -fv "$DB" >/dev/null 2>&1 || true
docker network create "$NET" >/dev/null 2>&1 || true
docker run -d --name "$DB" --network "$NET" \
    -e POSTGRES_USER=odoo -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres \
    postgres:16 >/dev/null

# Over TCP, not the unix socket: the image's entrypoint runs a temporary
# server with listen_addresses='' while it initialises, then stops it and
# starts the real one. A socket check answers "ready" to the temporary server
# and the very next command lands in the restart gap, exit 1, no message.
echo -n "Waiting for Postgres"
for _ in $(seq 1 60); do
    if docker exec "$DB" pg_isready -h localhost -U odoo >/dev/null 2>&1; then
        echo " ready."
        break
    fi
    echo -n "."
    sleep 1
done
docker exec "$DB" pg_isready -h localhost -U odoo >/dev/null

# ---------------------------------------------------------------------------
# GreenMail. Same network as Odoo, so the test reaches it by container name.
# ---------------------------------------------------------------------------
docker rm -fv "$MAIL" >/dev/null 2>&1 || true
docker run -d --name "$MAIL" --network "$NET" \
    -e GREENMAIL_OPTS="-Dgreenmail.setup.test.all -Dgreenmail.startup.timeout=60000 -Dgreenmail.hostname=0.0.0.0 -Dgreenmail.users=${MAIL_USERS}" \
    "$MAIL_IMAGE" >/dev/null

# The JVM needs a few seconds. Waiting on the IMAP greeting rather than on the
# log line: a port that accepts a connection is the thing the test needs.
echo -n "Waiting for GreenMail"
for _ in $(seq 1 60); do
    if docker run --rm --network "$NET" postgres:16 \
        timeout 2 bash -c "</dev/tcp/${MAIL}/3143" >/dev/null 2>&1; then
        echo " ready."
        break
    fi
    echo -n "."
    sleep 1
done

# ---------------------------------------------------------------------------
# pan_apps, the module Mail Pro depends on, from its own repository: on an
# addons path entry of its own, the way Cloudpepper attaches each repository.
# ---------------------------------------------------------------------------
PAN_APPS_DIR=$(mktemp -d)
"$REPO/tools/pan_apps_fetch.sh" "$PAN_APPS_DIR" "$SERIES"

# 1 while the mount is the whole repository: a test that reads a repository
# file (tests/common.py's repo_file) then fails when it is missing rather than
# skipping. The module-only mode turns it off, because there it must skip.
REPO_REQUIRED=1

odoo_run() {
    # $1 = a checkout of the repository on the host, $2 = database, rest = odoo arguments
    local tree=$1 db=$2
    shift 2
    local repo_env=()
    [ "$REPO_REQUIRED" = 1 ] && repo_env=(-e PAN_TEST_REPO_REQUIRED=1)
    # The checkout itself is the addons path entry, the way Cloudpepper and
    # Odoo.sh use it: Odoo finds pan_mail_pro/ inside. A release before
    # 19.0.30.2.1 has the module at the root and a relative `pan_mail_pro -> .`
    # symlink, which resolves inside the mount too, so both shapes load.
    docker run --rm --network "$NET" \
        -v "${tree}:/mnt/extra-addons:ro" \
        -v "${PAN_APPS_DIR}:/mnt/pan-apps:ro" \
        -e PAN_TEST_IMAP_HOST="$MAIL" "${repo_env[@]}" \
        --entrypoint odoo "${ODOO_IMAGE:-odoo}:${SERIES}" \
        -d "$db" \
        --db_host="$DB" --db_port=5432 --db_user=odoo --db_password=odoo \
        --addons-path=/usr/lib/python3/dist-packages/odoo/addons,/mnt/extra-addons,/mnt/pan-apps \
        --stop-after-init --max-cron-threads=0 "$@"
}

BASE_ADDONS=""
cleanup_all() {
    cleanup
    [ -n "$BASE_ADDONS" ] && rm -rf "$BASE_ADDONS"
    [ -n "$CUT_TREE" ] && rm -rf "$CUT_TREE"
    rm -rf "$PAN_APPS_DIR"
    return 0
}
trap cleanup_all EXIT

# `sale` and `mass_mailing` are not dependencies, but nine tests skip themselves
# without them -- and a skip is invisible in the summary, so those paths were
# passing by never running. `helpdesk` is Enterprise-only and stays a real gap,
# covered by TESTPLAN.md.
MODULES=pan_mail_pro,sale,mass_mailing

# ---------------------------------------------------------------------------
# Module-only: the shape Odoo.sh's "Deploy on Odoo.sh" and the Apps store
# produce -- the pan_mail_pro/ folder in an addons path with nothing around it.
# The suite once read ARCHITECTURE.md and tools/ from one folder up, and on
# Odoo.sh that was five FileNotFoundErrors and a halted build. A copy, not a
# symlink: Path.resolve() follows a symlink straight back into the repository.
# ---------------------------------------------------------------------------
TREE=${CUT_TREE:-$REPO}
if [ "$MODE" = "module-only" ]; then
    BASE_ADDONS=$(mktemp -d)
    cp -R "$TREE/pan_mail_pro" "$BASE_ADDONS/"
    find "$BASE_ADDONS" -name '__pycache__' -prune -exec rm -rf {} +
    chmod -R a+rX "$BASE_ADDONS"
    TREE=$BASE_ADDONS
    REPO_REQUIRED=0
    echo "Addons path holds only: $(ls "$BASE_ADDONS")"
fi

if [ "$MODE" = "fresh" ] || [ "$MODE" = "module-only" ]; then
    LOG="$LOG_DIR/odoo-test.log"
    [ "$MODE" = "module-only" ] && LOG="$LOG_DIR/odoo-module-only.log"
    [ -n "$CUT_TREE" ] && LOG="${LOG%.log}-${SERIES}.log"
    set -o pipefail
    # --log-handler=odoo.tools.convert:DEBUG turns "Invalid view <name>
    # definition" with an empty context into a real traceback.
    odoo_run "$TREE" ci_test \
        -i "$MODULES" --test-enable --test-tags="${TEST_TAGS:-pan_mail_pro}" \
        --without-demo=all --log-level=info \
        --log-handler=odoo.tools.convert:DEBUG 2>&1 | tee "$LOG"

    "$REPO/tools/ci_assert_tests.sh" "$LOG"

    # Pins the intent: if a dependency bump stops sale or mass_mailing from
    # installing, their tests would quietly go back to skipping and stay green.
    MISSING=$(docker run --rm --network "$NET" postgres:16 \
        psql "postgresql://odoo:odoo@${DB}:5432/ci_test" -tAc \
        "SELECT name FROM ir_module_module
          WHERE name IN ('sale','mass_mailing','crm') AND state <> 'installed'")
    if [ -n "$MISSING" ]; then
        echo "::error::Not installed, so their tests skipped instead of running: $(echo $MISSING | tr '\n' ' ')"
        exit 1
    fi
    echo "sale, mass_mailing and crm are installed — no silent skips from missing modules."
    exit 0
fi

if [ "$MODE" != "upgrade" ]; then
    echo "unknown mode: $MODE (expected fresh, module-only or upgrade)" >&2
    exit 2
fi

# ---------------------------------------------------------------------------
# Upgrade: every customer database takes this path, not the fresh one. It runs
# the scripts in migrations/ and runs the suite against pre-existing rows.
# ---------------------------------------------------------------------------
HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
# FROM_TAG forces the baseline. The default picks the *previous* release, which
# is the customer who upgrades every time; a customer who skipped six releases
# crosses six migration folders in one -u and nothing here would try that.
TAG="${FROM_TAG:-}"
# ci.yml pins a 19.0 tag for the customer who skipped a quarter. On the 18.0
# or 20.0 branch that tag is another series, which this Odoo refuses to load:
# there is no such customer there, so the row passes saying why.
if [ -n "$TAG" ] && [ "${TAG#v${SERIES}.}" = "$TAG" ]; then
    echo "FROM_TAG ${TAG} is not a v${SERIES}.* tag: no ${SERIES} database was ever on it, nothing to upgrade."
    exit 0
fi
for t in $(git -C "$REPO" tag -l "v${SERIES}.*" --sort=-v:refname); do
    [ -n "$TAG" ] && break
    if [ "$(git -C "$REPO" rev-parse "${t}^{commit}")" != "$HEAD_SHA" ]; then
        TAG=$t
        break
    fi
done
if [ -z "$TAG" ]; then
    echo "No previous v${SERIES}.* tag — nothing to upgrade from."
    exit 0
fi
echo "Upgrading from ${TAG}"

BASE_ADDONS=$(mktemp -d)
git -C "$REPO" archive "$TAG" | tar -x -C "$BASE_ADDONS"
# mktemp gives 0700. The Odoo image runs as the unprivileged `odoo` user, which
# then cannot read the mount and reports the module as an invalid addons
# directory -- a confusing way to say "permission denied".
chmod -R a+rX "$BASE_ADDONS"
grep "'version'" "$BASE_ADDONS/pan_mail_pro/__manifest__.py"

set -o pipefail
odoo_run "$BASE_ADDONS" ci_upgrade \
    -i "$MODULES" --without-demo=all --log-level=warn 2>&1 \
    | tee "$LOG_DIR/odoo-baseline.log"

# -u is what triggers the migration scripts; --test-enable then runs the suite
# against the upgraded database rather than a fresh one.
odoo_run "$REPO" ci_upgrade \
    -u pan_mail_pro --test-enable --test-tags=pan_mail_pro --log-level=info 2>&1 \
    | tee "$LOG_DIR/odoo-upgrade.log"

# -u on a module that is not installed silently does nothing and exits 0, which
# is the exact failure this job would otherwise miss.
"$REPO/tools/ci_assert_tests.sh" "$LOG_DIR/odoo-upgrade.log"
