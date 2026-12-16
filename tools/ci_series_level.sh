#!/usr/bin/env bash
#
# The three series go out together: a release to main's own series waits until
# the branches of the others carry the same version
# (docs/plans/multi-version.md §4).
#
#   tools/ci_series_level.sh        # fails when 18.0 or 20.0 is behind this checkout
#
# Called by the version-bump job in ci.yml on a pull request to 19.0.
set -euo pipefail
cd "$(dirname "$0")/.."
number() { python3 -c "import ast,sys;print('.'.join(ast.literal_eval(sys.stdin.read())['version'].split('.')[2:]))"; }
WANT=$(number < pan_mail_pro/__manifest__.py)
behind=0
for path in tools/series/*/; do
    series=$(basename "$path")
    # No --depth: on a full clone that cuts the history the port script reads.
    git fetch -q --no-tags origin "$series"
    have=$(git show FETCH_HEAD:pan_mail_pro/__manifest__.py | number)
    if python3 -c "import sys;v=lambda s:[int(p) for p in s.split('.')];sys.exit(v(sys.argv[1])>=v(sys.argv[2]))" "$have" "$WANT"; then
        echo "::error::$series is at $have, this release is $WANT. Run tools/port_series.sh --pr, merge the ports, then run this job again."
        behind=1
    else
        echo "$series is at $have."
    fi
done
exit $behind
