#!/usr/bin/env bash
#
# Which Odoo is behind on Mail Pro or pan_apps? Compares, for every instance on
# the given Cloudpepper servers, the code on disk and the version in the
# database with what the release branch of its series says now. Read-only.
#
#   tools/fleet_versions.sh HOST [HOST...]
#
# Exits 1 when anything is behind. A release of either module is done when this
# says everything is current (docs/cloudpepper-deploy.md, "When is a release
# done"). Odoo.sh is not on these servers: check it there.
set -euo pipefail
[ $# -gt 0 ] || { echo "usage: fleet_versions.sh HOST [HOST...]" >&2; exit 2; }
ORG=https://raw.githubusercontent.com/pantalytics
released() {  # repository, module, series
    curl -fsS "$ORG/$1/$3/$2/__manifest__.py" |
        python3 -c 'import ast,sys; print(ast.literal_eval(sys.stdin.read())["version"])'
}

# One line per instance and module: name, module, database, disk.
probe() {
    ssh -o BatchMode=yes -o ConnectTimeout=15 "root@$1" 'bash -s' <<'REMOTE'
cd /tmp
for D in /var/odoo/*/; do
    n=$(basename "$D")
    DB=$(awk -F' *= *' '/^db_name/{print $2}' "$D/odoo.conf" 2>/dev/null)
    [ -n "$DB" ] || continue
    sudo -u postgres psql -d "$DB" -AtF' ' -c "select name, latest_version from ir_module_module where name in ('pan_apps','pan_mail_pro') and state='installed' order by name" </dev/null |
    while read -r m db; do
        f=$(find "$D/extra-addons" -maxdepth 3 -path "*/$m/__manifest__.py" | head -1)
        disk=$([ -n "$f" ] && grep -oE "[0-9]+\.0(\.[0-9]+){3}" "$f" | head -1)
        echo "$n $m $db ${disk:--}"
    done
done
REMOTE
}

rows=$(for h in "$@"; do probe "$h" || echo "$h UNREACHABLE - -"; done)
[ -n "$rows" ] || { echo "no instance with Mail Pro or pan_apps found" >&2; exit 1; }
want=
for series in $(awk '$2 != "UNREACHABLE" {split($3, v, "."); print v[1] "." v[2]}' <<<"$rows" | sort -u); do
    want+="pan_mail_pro $series $(released pan_mail_pro pan_mail_pro "$series")"$'\n'
    want+="pan_apps $series $(released odoo-pantalytics-app-store pan_apps "$series")"$'\n'
done
awk 'FILENAME == ARGV[1] { if (NF) want[$1, $2] = $3; next }
    $2 == "UNREACHABLE" { printf "%-45s could not be read\n", $1; bad = 1; next }
    { split($3, v, "."); w = want[$2, v[1] "." v[2]]
      ok = ($3 == w && ($4 == w || $4 == "-"))
      if (!ok) bad = 1
      printf "%-45s %-13s database %-12s disk %-12s released %-12s %s\n", $1, $2, $3, $4, w, ok ? "ok" : "BEHIND" }
    END { exit bad }' <(printf '%s' "$want") <(printf '%s\n' "$rows")
