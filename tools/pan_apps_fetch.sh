#!/usr/bin/env bash
#
# Put pan_apps, the module Mail Pro depends on, into a folder an Odoo can load
# it from. It lives in another repository (pantalytics/odoo-pantalytics-app-
# store, public, so no token is needed), and every run that installs Mail Pro
# needs it on the addons path: the suite, the upgrade, the browser check.
#
#   tools/pan_apps_fetch.sh DEST              # DEST/pan_apps at $PAN_APPS_REF
#   PAN_APPS_REF=<sha> tools/pan_apps_fetch.sh DEST
#   PAN_APPS_SRC=~/odoo-pantalytics-app-store tools/pan_apps_fetch.sh DEST
#                                             # a local checkout, as it stands
#
# DEST is kept and only DEST/pan_apps is replaced, so a container that has it
# mounted keeps its mount. Never point DEST inside this repository: lint fails
# on any __manifest__.py but the module's (Odoo.sh would offer it in Apps).
set -euo pipefail

DEST=${1:?usage: tools/pan_apps_fetch.sh DEST}
# TODO: pin 19.0 once claude/pan-apps-carried is merged there.
PAN_APPS_REF=${PAN_APPS_REF:-claude/pan-apps-carried}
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
    echo "pan_apps at $PAN_APPS_REF ($(git -C "$WORK" rev-parse --short FETCH_HEAD))"
fi
find "$DEST/pan_apps" -name '__pycache__' -prune -exec rm -rf {} +
chmod -R a+rX "$DEST"
grep -E "[\"']version[\"']" "$DEST/pan_apps/__manifest__.py"
