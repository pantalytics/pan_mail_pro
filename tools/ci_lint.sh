#!/usr/bin/env bash
#
# Every static check CI runs: ruff, XML well-formedness, the Odoo 19 checklist,
# the architecture boundaries, the manifest and the version bump.
#
#   tools/ci_lint.sh              # everything that needs no base ref
#   BASE_REF=19.0 tools/ci_lint.sh  # + the diff-shape and version-bump checks
#
# .github/workflows/ci.yml calls this file rather than repeating the checks, so
# a cloud session and a GitHub runner cannot disagree about what "lint passes"
# means. Run it from the repository root.
set -uo pipefail

cd "$(dirname "$0")/.."
# The module is the pan_mail_pro/ folder; everything else at the root is the
# repository around it (docs, tools, CI). Odoo hosts and the Apps store all
# want that shape -- see ARCHITECTURE.md §9.16.
M=pan_mail_pro

FAILURES=0
step() { printf '\n=== %s\n' "$1"; }
fail() { echo "::error::$1"; FAILURES=$((FAILURES + 1)); }

# ---------------------------------------------------------------------------
step "Odoo series from the manifest"
SERIES=$(python3 - <<'PY'
import ast
manifest = ast.literal_eval(open('pan_mail_pro/__manifest__.py').read())
version = manifest['version']
parts = version.split('.')
assert len(parts) == 5, f"version must be <series>.<x>.<y>.<z> style, got {version!r}"
print(f"{parts[0]}.{parts[1]}")
PY
) || fail "Could not read the version from __manifest__.py"
echo "Odoo ${SERIES}"

# ---------------------------------------------------------------------------
step "ruff"
if command -v ruff >/dev/null 2>&1; then
    ruff check . || fail "ruff found problems."
else
    fail "ruff is not installed (pip install ruff==0.14.0)."
fi

# ---------------------------------------------------------------------------
step "XML is well-formed"
python3 - <<'PY' || fail "Malformed XML."
import os, sys
from xml.etree import ElementTree
failed = checked = 0
for root, dirs, files in os.walk('.'):
    dirs[:] = [d for d in dirs if d not in {'.git', '__pycache__'}]
    for name in files:
        if not name.endswith('.xml'):
            continue
        path = os.path.join(root, name)
        checked += 1
        try:
            ElementTree.parse(path)
        except ElementTree.ParseError as exc:
            print(f"::error file={path}::{exc}")
            failed += 1
print(f"Parsed {checked} XML file(s), {failed} malformed.")
sys.exit(1 if failed else 0)
PY

# ---------------------------------------------------------------------------
step "Odoo 19 — no attrs= in views"
if grep -rn 'attrs=' --include='*.xml' .; then
    fail "'attrs=' is removed in Odoo 17+. Use invisible/readonly/required directly."
else
    echo "OK: no attrs= found."
fi

step "Odoo 19 — no numbercall on cron records"
if grep -rn 'name="numbercall"' --include='*.xml' .; then
    fail "'numbercall' is deprecated on ir.cron in Odoo 17+."
else
    echo "OK: no numbercall found."
fi

step "Odoo 19 — no _sql_constraints assignment"
if grep -rn '^\s*_sql_constraints\s*=' --include='*.py' .; then
    fail "Odoo 19 ignores _sql_constraints and only warns, so the constraint is silently absent. Use models.Constraint."
else
    echo "OK: no _sql_constraints assignment found."
fi

# ---------------------------------------------------------------------------
# An info icon whose `title` is the only place a setting is explained hides the
# explanation from the person who needs it: `title` never appears on touch, is
# unreliable for keyboard and screen-reader users, and NN/G's rule is that an
# info tip may not be a crutch for a label that does not carry its own meaning.
# So the sentence goes on the screen, in a `text-muted` line under the control.
# A decorative icon on an alert that is already visible is fine, which is why
# this looks for the pairing rather than for the icon. The one exception is
# the Help improve Mail Pro switch (DESIGN_SYSTEM.md): its label is the
# explanation, and the title carries only what it does not collect. The
# exemption is keyed on the first words of that title.
step "UI — no setting explained only inside a tooltip"
if grep -rn -A 2 'fa-info-circle' --include='*.xml' "$M/views/" | grep -v 'On for your Pantalytics workspace' | grep -E 'title="[^"]{40,}'; then
    fail "Put the sentence on the screen as a text-muted line, not in a title attribute."
else
    echo "OK: no setting hidden in a tooltip."
fi

# ---------------------------------------------------------------------------
# 19.0.7.0.0 removed the AI seam: its only caller was the triage queue, which
# went in the same release. The check outlived the code on purpose — a removal
# with no check behind it is a removal that comes back, and the way it would
# come back is an import in whichever file happens to need a suggestion.
step "Boundary — no AI vendor SDK anywhere in the module"
if grep -rn 'import anthropic\|from anthropic' --include='*.py' .; then
    fail "The module ships no AI feature; an AI vendor SDK may not be imported."
else
    echo "OK: no AI vendor SDK."
fi

step "Boundary — provider SDKs stay inside models/providers/"
if grep -rn 'graph\.microsoft\.com\|gmail\.googleapis\.com' --include='*.py' . \
   | grep -v "^./$M/models/providers/" | grep -v "^./$M/tests/"; then
    fail "Provider URLs may only appear inside models/providers/."
else
    echo "OK: provider boundary intact."
fi

# ---------------------------------------------------------------------------
# A `<SomeComponent/>` tag resolves against the `components` of the class that
# is *mounted*, not the class whose template we inherited. On Enterprise that
# is a subclass which snapshotted `components` before this module was loaded,
# so a patch adding ours arrives too late, Owl cannot resolve the tag and the
# webclient never mounts -- a white screen, nothing in the log, and CI runs on
# community so it never sees it. Bind the class to an instance attribute and
# use `t-component`.
step "No component tag inside a template borrowed from another module"
python3 - <<'PY' && echo "OK: no borrowed template names a component tag." || fail "Use <t t-component=\"attribute\"/> instead; see static/src/js/connect_banner.js."
import glob, sys
from xml.etree import ElementTree

bad = []
for path in glob.glob('pan_mail_pro/static/src/xml/*.xml'):
    for template in ElementTree.parse(path).getroot():
        inherited = template.get('t-inherit')
        if not inherited or inherited.startswith('pan_mail_pro.'):
            continue
        for element in template.iter():
            if element.tag[:1].isupper():
                bad.append(f'{path}: <{element.tag}/> added to {inherited}')
for line in bad:
    print(f'::error::{line}')
sys.exit(1 if bad else 0)
PY

# ---------------------------------------------------------------------------
step "Every model is named in ARCHITECTURE.md"
MISSING=0
# sed, not `grep -oP`: -P is GNU-only, and on macOS BSD grep rejects it and
# matches nothing -- which made this loop run zero times and report OK.
for model in $(find "$M/models" -name '*.py' -exec \
        sed -n "s/^[[:space:]]*_name = '\([^']*\)'.*/\1/p" {} + | sort -u); do
    if ! grep -qF "\`$model\`" ARCHITECTURE.md; then
        echo "::error file=ARCHITECTURE.md::Model '$model' is not documented in ARCHITECTURE.md"
        MISSING=1
    fi
done
if [ "$MISSING" -ne 0 ]; then
    fail "Add the model to the map in ARCHITECTURE.md §1, in backticks so this check can find it."
else
    echo "OK: every model is documented."
fi

# ---------------------------------------------------------------------------
# The Inbox's four pane names, where they are written outside the module.
# tests/test_inbox_panes.py holds the module's own half (the JS, the template,
# the SCSS); these two read ARCHITECTURE.md and tools/ui_check.py, which a
# module deployed on its own (Odoo.sh, the Apps store) does not have, so they
# live here and not in the suite.
step "Pane names in ARCHITECTURE.md and the browser check"
python3 - <<'PY' || fail "A pane name drifted; see tests/test_inbox_panes.py for the four."
import re, sys
PANES = ['mailbox_list', 'conversation_list', 'conversation', 'odoo_record']
ROOT_CLASS = 'o_mailpro_inbox'
bad = []
architecture = open('ARCHITECTURE.md', encoding='utf-8').read()
for name in PANES:
    if '`o_mailpro_%s`' % name not in architecture:
        bad.append('%s is not in the pane table in ARCHITECTURE.md' % name)
if '`%s`' % ROOT_CLASS not in architecture:
    bad.append('%s is not in ARCHITECTURE.md' % ROOT_CLASS)
# Nothing errors when a selector names a pane that no longer exists:
# `query_selector` answers None and the check reports the button as missing.
# That is how the rename reached 19.0 red.
ui_check = open('tools/ui_check.py', encoding='utf-8').read()
for name in sorted(set(re.findall(r'o_mailpro_pane_toggle_([a-z_]+)', ui_check))):
    if name not in PANES:
        bad.append('ui_check.py looks for the toggle of "%s", which is not a pane' % name)
for line in bad:
    print('::error::%s' % line)
if not bad:
    print('OK: the four panes are documented and the browser check names only real ones.')
sys.exit(1 if bad else 0)
PY

# ---------------------------------------------------------------------------
# Odoo.sh and the Apps store deploy the pan_mail_pro/ folder and nothing
# around it, then run the suite there. A test that opens a file one folder up
# (ARCHITECTURE.md, tools/) errors in that checkout and halts the build. The
# one that must stay -- tests/test_rename_migration.py executes the rename SQL
# against a real database -- goes through tests/common.py's `repo_file`,
# which skips where the repository is absent and fails where CI said it must
# be there. `tools/ci_odoo.sh --mode=module-only` proves it end to end.
step "No test reads outside the module folder"
# The shapes that climb out: the module path plus '..', two '..' in a row,
# a third .parent. One '..' from tests/ lands in the module and is fine.
if grep -rnE "MODULE[^)]*'\.\.'|read\('\.\.'|'\.\.', *'\.\.'|\.parent\.parent\.parent|parents\[[2-9]\]" \
        "$M/tests/" --include='*.py' | grep -v "^$M/tests/common.py:"; then
    fail "Read repository files through tests/common.py's repo_file(), or move the check to this script."
else
    echo "OK: the suite reads only what ships with the module."
fi

# ---------------------------------------------------------------------------
# Every host reads the checkout the same way: a folder holding a
# __manifest__.py is a module, and Odoo.sh puts each folder of a submodule
# that holds one on the addons path and offers it in Apps. The CI-only addons
# in tools/ci_addons/ were installable on customer databases that way (#395),
# so they keep their manifest as __manifest__.ci and tools/ci_addons_stage.sh
# restores the name in a folder outside the repository. The module's own
# manifest is the only one a checkout may hold. Tracked and untracked files,
# not ignored ones: an Odoo source clone in .local/ is not ours to ship.
step "No Odoo module outside pan_mail_pro/"
STRAY=$(git ls-files -co --exclude-standard 2>/dev/null \
        | grep -E '(^|/)__(manifest|openerp)__\.py$' | grep -vxF "$M/__manifest__.py")
if [ -n "$STRAY" ]; then
    echo "$STRAY" | while read -r f; do
        echo "::error file=$f::a manifest Odoo reads, outside $M/__manifest__.py"
    done
    fail "Odoo.sh offers every folder with a __manifest__.py in Apps. Name a CI addon's manifest __manifest__.ci (tools/ci_addons_stage.sh)."
else
    echo "OK: $M/__manifest__.py is the only manifest in the checkout."
fi

# ---------------------------------------------------------------------------
# A CI addon that overrides one of pan_apps' methods stands in for it under
# every caller, its own keywords included. pan_apps 19.0.1.9.2 gave `_call`
# `timeout` and `person`, the stand-in did not take them, and every store
# call in the browser job was a TypeError nobody saw. An override of `_call`
# takes `**kwargs` and passes them on.
step "CI stand-ins pass pan_apps' keywords on"
STUBS=$(grep -rlE "def _call\(" tools/ci_addons/ --include='*.py' 2>/dev/null)
BAD=""
for f in $STUBS; do
    grep -qE "def _call\([^)]*\*\*kwargs" "$f" || BAD="$BAD $f"
done
if [ -n "$BAD" ]; then
    fail "A _call override without **kwargs:$BAD"
else
    echo "OK: every _call stand-in takes and passes pan_apps' keywords."
fi

# ---------------------------------------------------------------------------
# Owl 3 (Odoo 20) throws on `static props`, hands props out only through
# useProps(), and reads a bare name in a template as a template local, so a
# component typed the Owl 2 way is green in the suite and draws nothing on
# 20 (the up-and-running line, 2026-11-03). tools/check_owl_seam.py reads
# every component and template on main and in the series overlays.
# ---------------------------------------------------------------------------
step "Every component and template is on the Owl seam"
python3 tools/check_owl_seam.py || fail "A component or template is off the Owl seam; see static/src/compat/owl.js."

# ---------------------------------------------------------------------------
# Odoo 20 keeps ACL rows and record rules in one file, laid over main's two by
# the cut. Nothing in the suite compares them, and a rule that stays behind is
# somebody's mail open to everybody on 20.
step "Odoo 20's access file says what the ACL and the record rules say"
python3 tools/check_series_access.py || fail "Update tools/series/20.0/pan_mail_pro/security/ir.access.csv."

# ---------------------------------------------------------------------------
# Odoo 20 ships no FontAwesome: tools/series/20.0's icons.scss draws each
# `fa fa-<name>` the module uses as a Material Symbol, and a name missing
# from that map is an invisible icon on 20 and a 0px button around it
# (docs/plans/multi-version.md). The markup stays `fa fa-<name>` on every
# series; this is what keeps the map complete when main gains an icon.
step "Every FontAwesome name has a 20 icon"
ICON_MAP=tools/series/20.0/$M/static/src/compat/icons.scss
# A row's icon is named in Python (`icon: 'fa-globe'`), so the models count too.
UNMAPPED=$(grep -rhoE --exclude-dir=__pycache__ "\bfa-[a-z0-9][a-z0-9-]*" "$M/static/src" "$M/views" "$M/models" \
           | sed 's/^fa-//' | grep -vxE 'fw|lg|spin|pulse|[0-9]x' | sort -u \
           | grep -vxF -f <(grep -oE '^    "[a-z0-9-]+"' "$ICON_MAP" | tr -d ' "') || true)
if [ -n "$UNMAPPED" ]; then
    echo "$UNMAPPED" | while read -r name; do
        echo "::error file=$ICON_MAP::fa-$name has no Material Symbol on 20"
    done
    fail "Add each name to \$mailpro-icons in $ICON_MAP (Odoo 20's own subset: addons/web/tooling/icons)."
else
    echo "OK: every fa-* name the module uses is in $ICON_MAP."
fi

# ---------------------------------------------------------------------------
step "Every test file is imported by tests/__init__.py"
# Odoo collects tests through tests/__init__.py. A file on disk that nothing
# imports does not exist as far as the runner is concerned: it lints clean, it
# is committed, CI goes green, and it never runs. That happened to the file
# asserting the sync sends no mail, so the green build proved the opposite of
# what it appeared to. ci_assert_tests.sh cannot see it -- a suite that never
# had the tests has no count to have lost.
ON_DISK=$(cd "$M/tests" && ls test_*.py 2>/dev/null | sed 's/\.py$//' | sort)
# sed, not `grep -oP`: -P is GNU-only and this must run on macOS too.
IMPORTED=$(sed -n 's/^from \. import \(test_[A-Za-z0-9_]*\).*/\1/p' "$M/tests/__init__.py" | sort)
if [ "$ON_DISK" != "$IMPORTED" ]; then
    comm -23 <(echo "$ON_DISK") <(echo "$IMPORTED") | while read -r f; do
        [ -n "$f" ] && echo "::error file=tests/__init__.py::tests/$f.py is never imported, so it never runs"
    done
    comm -13 <(echo "$ON_DISK") <(echo "$IMPORTED") | while read -r f; do
        [ -n "$f" ] && echo "::error file=tests/__init__.py::imports $f, which does not exist"
    done
    fail "Add the missing line to tests/__init__.py (or remove the stale import)."
else
    echo "OK: every test file is on the list."
fi

# ---------------------------------------------------------------------------
step "Migration folder is not above the manifest version"
VERSION=$(python3 -c "import ast,pathlib;print(ast.literal_eval(pathlib.Path('pan_mail_pro/__manifest__.py').read_text())['version'])")
# A folder carries the module's own three numbers (58.0.0), which Odoo runs on
# every series. One named after a series (19.0.58.0.0) runs on that series
# only, and the 18.0 and 20.0 branches then upgrade without it, silently: the
# 19.0.43 to 19.0.58 scripts were on their way to exactly that. The ones up to
# 19.0.32.0.0 predate the first 18 and 20 release and keep their name.
OWN=${VERSION#*.*.}
PINNED=$(ls "$M/migrations" 2>/dev/null | grep -E '^[0-9]+\.0\.[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -1)
if [ -n "$PINNED" ] && [ "$(printf '%s\n19.0.32.0.0\n' "$PINNED" | sort -V | tail -1)" != "19.0.32.0.0" ]; then
    fail "migrations/$PINNED runs on one Odoo series only. Name it ${PINNED#*.*.}."
fi
LATEST=$(ls "$M/migrations" 2>/dev/null | grep -E '^[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -1)
if [ -n "$LATEST" ]; then
    HIGHEST=$(printf '%s\n%s\n' "$OWN" "$LATEST" | sort -V | tail -1)
    if [ "$HIGHEST" != "$OWN" ]; then
        fail "migrations/$LATEST is above manifest version $VERSION."
    elif [ "$LATEST" = "$OWN" ]; then
        echo "OK: migrations/$LATEST runs on upgrade to $VERSION."
    else
        echo "OK: latest migration $LATEST is below $VERSION (already applied)."
    fi
fi

# ---------------------------------------------------------------------------
step "Manifest data files exist"
python3 - <<'PY' || fail "Manifest references files that are not on disk."
import ast, pathlib, sys
module = pathlib.Path('pan_mail_pro')
manifest = ast.literal_eval((module / '__manifest__.py').read_text())
missing = [f for f in manifest.get('data', []) if not (module / f).is_file()]
missing += [f for f in manifest.get('assets', {}).get('web.assets_backend', [])
            if not (module / f.split('/', 1)[1]).is_file()]
if missing:
    print("Referenced in __manifest__.py but missing on disk:")
    print("\n".join(f"  - {m}" for m in missing))
    sys.exit(1)
print("All manifest data/asset files exist.")
PY

# ---------------------------------------------------------------------------
step "requirements.txt lists the manifest's external dependencies"
python3 - <<'PY' || fail "requirements.txt and external_dependencies disagree."
import ast, re, sys
# Odoo.sh and Cloudpepper install from a root requirements.txt; Odoo itself
# reads the manifest. Two lists of one fact, so they are compared here.
manifest = ast.literal_eval(open('pan_mail_pro/__manifest__.py').read())
wanted = set(manifest.get('external_dependencies', {}).get('python', []))
listed = set()
for line in open('requirements.txt'):
    line = line.split('#', 1)[0].strip()
    if line:
        listed.add(re.split(r'[<>=!~;\[ ]', line, maxsplit=1)[0].lower())
if wanted != listed:
    print("missing from requirements.txt: %s" % sorted(wanted - listed))
    print("not in the manifest: %s" % sorted(listed - wanted))
    sys.exit(1)
print("requirements.txt matches external_dependencies: %s" % ', '.join(sorted(wanted)))
PY

# ---------------------------------------------------------------------------
step "Rename SQL advertises the manifest's own name"
python3 - <<'PY' || fail "tools/rename_to_mail_pro.sql disagrees with __manifest__.py."
import ast, re, sys
# The rename script runs with Odoo stopped and cannot read the manifest, so it
# carries the two Apps-screen strings as literals. This is the check that keeps
# that copy honest: without it the rename would eventually advertise a name the
# module has already dropped, which is the bug it exists to fix.
#
# The `jsonb_build_object` wrapper is part of what is asserted, not incidental
# syntax. These columns are translated, so they are jsonb, and assigning the
# bare literal this check used to demand raises `invalid input syntax for type
# json` — which is exactly how the statement shipped unable to run at all. Only
# `tests/test_rename_migration.py` proves it executes; this one proves it says
# the right thing when it does.
manifest = ast.literal_eval(open('pan_mail_pro/__manifest__.py').read())
sql = open('tools/rename_to_mail_pro.sql').read()
wrong = [f"{col} = jsonb_build_object('en_US', {manifest[key]!r})"
         for col, key in (('shortdesc', 'name'), ('summary', 'summary'))
         if not re.search(
             rf"{col}\s*=\s*jsonb_build_object\(\s*'en_US'\s*,\s*'{re.escape(manifest[key])}'\s*\)",
             sql)]
if wrong:
    print("tools/rename_to_mail_pro.sql must set:")
    print("\n".join(f"  - {w}" for w in wrong))
    sys.exit(1)
print("Rename SQL matches the manifest name and summary.")
PY

# ---------------------------------------------------------------------------
# The two checks that need something to compare against. On a GitHub runner
# BASE_REF is the PR base; in a cloud session, export it yourself.
# ---------------------------------------------------------------------------
if [ -n "${BASE_REF:-}" ]; then
    if ! MERGE_BASE=$(git merge-base "$BASE_REF" HEAD 2>/dev/null); then
        git fetch --no-tags --quiet --depth=200 origin "${BASE_REF#origin/}" 2>/dev/null || true
        MERGE_BASE=$(git merge-base "$BASE_REF" HEAD 2>/dev/null) || MERGE_BASE=""
    fi
    if [ -z "$MERGE_BASE" ]; then
        fail "No merge base with $BASE_REF; cannot check the diff shape."
    else
        step "Models changed implies tests changed (vs $BASE_REF)"
        CHANGED=$(git diff --name-only "$MERGE_BASE" HEAD)
        if echo "$CHANGED" | grep -q "^$M/models/" && ! echo "$CHANGED" | grep -q "^$M/tests/"; then
            fail "This branch changes models/ but no test. Add or update one."
        else
            echo "OK: model changes are accompanied by tests."
        fi

        step "Manifest version bumped (vs $BASE_REF)"
        tools/ci_version_bump.sh "$BASE_REF" || fail "Module code changed without a version bump."

        step "New defaulted fields get their column in a pre-migrate (vs $BASE_REF)"
        python3 tools/ci_upgrade_columns.py "$MERGE_BASE" \
            || fail "A new stored field with a default has no pre-migrate; see pan_mail_pro/upgrade.py."
    fi
else
    echo
    echo "BASE_REF not set — skipping the diff-shape and version-bump checks."
fi

echo
if [ "$FAILURES" -ne 0 ]; then
    echo "$FAILURES check(s) failed."
    exit 1
fi
echo "All static checks passed."
