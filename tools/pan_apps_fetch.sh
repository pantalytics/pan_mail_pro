#!/usr/bin/env bash
#
# Put pan_apps, the module Mail Pro depends on, into a folder an Odoo can load
# it from. It lives in another repository (pantalytics/odoo-pantalytics-app-
# store, public, so no token is needed), and every run that installs Mail Pro
# needs it on the addons path: the suite, the upgrade, the browser check.
#
#   tools/pan_apps_fetch.sh DEST [SERIES]     # DEST/pan_apps for that Odoo
#                                             # series (default: the manifest's)
#   PAN_APPS_REF=<sha> tools/pan_apps_fetch.sh DEST
#   PAN_APPS_SRC=~/odoo-pantalytics-app-store tools/pan_apps_fetch.sh DEST
#                                             # a local checkout, as it stands
#
# DEST is kept and only DEST/pan_apps is replaced, so a container that has it
# mounted keeps its mount. Never point DEST inside this repository: lint fails
# on any __manifest__.py but the module's (Odoo.sh would offer it in Apps).
set -euo pipefail

DEST=${1:?usage: tools/pan_apps_fetch.sh DEST [SERIES]}
REPO=$(cd "$(dirname "$0")/.." && pwd)
SERIES=${2:-$(python3 -c "import ast;print('.'.join(ast.literal_eval(open('$REPO/pan_mail_pro/__manifest__.py').read())['version'].split('.')[:2]))")}
# pan_apps carries one Odoo series per branch, like Mail Pro. The loader
# refuses a module whose version names another series, so the ref follows
# the series being run. PAN_APPS_REF overrides it for every series.
# 19.0 is the released pan_apps, the one every customer runs. 18.0 and 20.0
# still lack the carried apps on their release branches, so the port
# branches stay until those land there.
case "$SERIES" in
    18.0) DEFAULT_REF=claude/pan-apps-18 ;;
    19.0) DEFAULT_REF=19.0 ;;
    20.0) DEFAULT_REF=claude/pan-apps-20 ;;
    *) echo "pan_apps: no branch known for Odoo $SERIES; set PAN_APPS_REF" >&2; DEFAULT_REF= ;;
esac
PAN_APPS_REF=${PAN_APPS_REF:-$DEFAULT_REF}
[ -n "$PAN_APPS_REF" ] || exit 2
PAN_APPS_REPO=${PAN_APPS_REPO:-https://github.com/pantalytics/odoo-pantalytics-app-store.git}

mkdir -p "$DEST"
rm -rf "${DEST:?}/pan_apps"

if [ -n "${PAN_APPS_SRC:-}" ]; then
    cp -R "$PAN_APPS_SRC/pan_apps" "$DEST/"
    echo "pan_apps from $PAN_APPS_SRC (as it stands)"
else
    WORK=$(mktemp -d)
    trap 'rm -rf "$WORK"' EXIT
    # init + fetch rather than clone --branch: the ref may be a branch, a tag
    # or a full commit id, and a shallow fetch takes all three.
    git -C "$WORK" init -q
    git -C "$WORK" fetch -q --depth 1 "$PAN_APPS_REPO" "$PAN_APPS_REF"
    git -C "$WORK" archive FETCH_HEAD pan_apps | tar -x -C "$DEST"
    echo "pan_apps for Odoo $SERIES at $PAN_APPS_REF ($(git -C "$WORK" rev-parse --short FETCH_HEAD))"
fi
find "$DEST/pan_apps" -name '__pycache__' -prune -exec rm -rf {} +
chmod -R a+rX "$DEST"
grep -E "[\"']version[\"']" "$DEST/pan_apps/__manifest__.py"
