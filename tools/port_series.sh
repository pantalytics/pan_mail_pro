#!/usr/bin/env bash
#
# Bring 18.0 and 20.0 level with main: one merge commit per series, whose tree
# is main cut for it (docs/plans/multi-version.md §4).
#
#   tools/port_series.sh            # makes the local branches port/<series>-<version>
#   tools/port_series.sh --pr       # and pushes them, with a PR to each series branch
#
# Nothing is checked out here and no series branch is touched. A series branch
# that carries something main does not know stops the port: taking main's tree
# would drop it. Merge the PRs with a merge commit, never a squash: the next
# port and the drift check both read the merge base.
set -euo pipefail
cd "$(dirname "$0")/.."
PR=
case "${1:-}" in
    '') ;;
    --pr) PR=1 ;;
    *) echo "usage: port_series.sh [--pr]" >&2; exit 2 ;;
esac

git fetch -q origin
MAIN=$(git rev-parse origin/main)
WORK=$(mktemp -d)
cleanup() {
    for tree in "$WORK"/*/; do
        [ -d "$tree" ] && git worktree remove --force "$tree"
    done
    rm -rf "$WORK"
}
trap cleanup EXIT

for path in tools/series/*/; do
    series=$(basename "$path")
    if git merge-base --is-ancestor "$MAIN" "origin/$series"; then
        echo "$series already has this main."
        continue
    fi
    git worktree add -q --detach "$WORK/old-$series" "origin/$series"
    "$WORK/old-$series/tools/ci_port_drift.sh" "$MAIN"

    git worktree add -q --detach "$WORK/new-$series" "$MAIN"
    tree="$WORK/new-$series"
    "$tree/tools/cut_series.sh" "$series" >/dev/null
    git -C "$tree" add -A
    version=$(python3 -c "import ast;print(ast.literal_eval(open('$tree/pan_mail_pro/__manifest__.py').read())['version'])")
    branch="port/$series-${version#"$series".}"
    commit=$(git -C "$tree" commit-tree "$(git -C "$tree" write-tree)" \
        -p "origin/$series" -p "$MAIN" -m "Port main ${MAIN:0:8} to $series ($version)")
    git branch "$branch" "$commit"
    echo "$branch at ${commit:0:8}: $version"
    if [ -n "$PR" ]; then
        git push -q origin "$branch"
        gh pr create --base "$series" --head "$branch" --title "Port to $series: $version" \
            --body "\`main\` at ${MAIN:0:8}, cut for $series by \`tools/port_series.sh\`. Merge with a merge commit, not a squash."
    fi
done
