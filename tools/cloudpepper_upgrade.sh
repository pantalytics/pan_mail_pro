#!/usr/bin/env bash
#
# Upgrade Mail Pro (and pan_apps with it) on Cloudpepper instances, with the
# Odoo service stopped. Run it on the server, as root, once the push to the
# release branch has been merged:
#
#   scp tools/cloudpepper_upgrade.sh root@<server>:/root/
#   ssh root@<server> bash /root/cloudpepper_upgrade.sh 19.0.57.0.1 staging-x prod-x
#
# Per instance, in the order given: wait until the new manifest is on disk,
# wait SETTLE seconds (default 90) for Cloudpepper's own restart after the
# pull, stop the service, `-u pan_mail_pro,pan_apps`, start it, and print rc,
# ERROR lines and both modules' version in the database. Never start a second
# copy for the same instance. docs/cloudpepper-deploy.md says why each step is
# there; this is the release of 2026-12-14 written down, not a fleet tool --
# the platform's hosting agent is where updates are going.
set -u
TARGET=${1:?usage: cloudpepper_upgrade.sh VERSION INSTANCE...}; shift
for N in "$@"; do
    D=/var/odoo/$N
    DB=$(awk -F' *= *' '/^db_name/{print $2}' "$D/odoo.conf")
    SVC=odona-$N.service
    LOG=/tmp/upgrade-$N-$(date +%Y%m%d%H%M%S).log
    echo "[$N] waiting for $TARGET on disk"
    F=
    for _ in $(seq 1 120); do
        F=$(find "$D/extra-addons" -maxdepth 3 -path "*/pan_mail_pro/__manifest__.py" | head -1)
        grep -q "'$TARGET'" "$F" && break
        sleep 5
    done
    grep -q "'$TARGET'" "$F" || { echo "[$N] $TARGET never arrived, skipped"; continue; }
    # Cloudpepper restarts Odoo after a pull. An upgrade that runs during that
    # restart deadlocks on ir_module_module and leaves Mail Pro out of the
    # registry (bean-forge and two stagings, 2026-12-14).
    sleep "${SETTLE:-90}"
    systemctl stop "$SVC"
    (cd "$D" && sudo -u odoo env PATH="$D/venv/bin:$PATH" venv/bin/python3 src/odoo-bin \
        --config odoo.conf -d "$DB" -u pan_mail_pro,pan_apps --stop-after-init --no-http \
        --logfile="$LOG")
    rc=$?
    systemctl start "$SVC"
    errs=$(grep -cE " (ERROR|CRITICAL) " "$LOG" || true)
    vers=$(sudo -u postgres psql -d "$DB" -Atc "select string_agg(name||'='||state||':'||latest_version, ' ' order by name) from ir_module_module where name in ('pan_apps','pan_mail_pro')")
    echo "[$N] rc=$rc errors=$errs $vers"
    grep -E " (ERROR|CRITICAL) " "$LOG" | head -3
done
