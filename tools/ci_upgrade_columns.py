#!/usr/bin/env python3
"""A new stored field with a default needs its column made in a pre-migrate.

    tools/ci_upgrade_columns.py <merge-base>

Cloudpepper runs `-u` while the crons keep running. For a new stored field
with a default the ORM fills every existing row (`UPDATE ... WHERE c IS NULL`),
and a row a cron wrote meanwhile aborts the whole upgrade (Juffermans prod,
26-11-2026). `pan_mail_pro/upgrade.py`'s `add_column` makes the column in a
pre-migrate without touching a row, and Odoo then skips the fill.

So: every stored field this branch adds with a default other than False/None
must be named in a `pre-*.py` under `migrations/<manifest version>/`. A new
stored compute or related field on a table a cron writes is recomputed on
every row too; that cannot be made safe by a column, so it is a warning that
says to switch the cron off for that release.

Reads the model files with `ast`, at the merge base and at HEAD. Called by
tools/ci_lint.sh when BASE_REF is set.
"""
import ast
import glob
import os
import subprocess
import sys

MODULE = 'pan_mail_pro'

# Tables a cron writes while an upgrade can be running: the fetch cron
# (mailboxes, accounts on refresh, access rows, the read mirror on
# mail.message) and the heartbeat (the license).
CRON_WRITTEN = {
    'pan.mail.mailbox', 'pan.mail.account', 'pan.mail.mailbox.access',
    'pan.mail.license', 'mail.message',
}

NO_COLUMN = {'One2many', 'Many2many'}


def _const(node):
    try:
        return ast.literal_eval(node)
    except ValueError:
        return node  # an expression or a callable: a real default


def model_fields(source):
    """{(model, field): {'default': ..., 'stored_compute': bool}} for stored fields."""
    found = {}
    for cls in ast.walk(ast.parse(source)):
        if not isinstance(cls, ast.ClassDef):
            continue
        name = inherit = None
        for stmt in cls.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 \
                    and isinstance(stmt.targets[0], ast.Name):
                target = stmt.targets[0].id
                if target in ('_name', '_inherit') and isinstance(stmt.value, ast.Constant):
                    if target == '_name':
                        name = stmt.value.value
                    else:
                        inherit = stmt.value.value
        model = name or inherit
        if not model:
            continue
        for stmt in cls.body:
            if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)
                    and isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Attribute)
                    and isinstance(stmt.value.func.value, ast.Name)
                    and stmt.value.func.value.id == 'fields'):
                continue
            if stmt.value.func.attr in NO_COLUMN:
                continue
            kw = {k.arg: k.value for k in stmt.value.keywords if k.arg}
            computed = 'compute' in kw or 'related' in kw
            store = _const(kw['store']) if 'store' in kw else not computed
            if store is not True:
                continue
            found[(model, stmt.targets[0].id)] = {
                'default': _const(kw['default']) if 'default' in kw else None,
                'stored_compute': computed,
            }
    return found


def fields_at(ref):
    out = {}
    if ref is None:
        paths = glob.glob(f'{MODULE}/models/**/*.py', recursive=True)
        for path in paths:
            out.update(model_fields(open(path, encoding='utf-8').read()))
        return out
    listing = subprocess.run(
        ['git', 'ls-tree', '-r', '--name-only', ref, f'{MODULE}/models/'],
        capture_output=True, text=True, check=True).stdout.split()
    for path in listing:
        if path.endswith('.py'):
            source = subprocess.run(['git', 'show', f'{ref}:{path}'],
                                    capture_output=True, text=True, check=True).stdout
            out.update(model_fields(source))
    return out


def manifest_version():
    manifest = ast.literal_eval(open(f'{MODULE}/__manifest__.py', encoding='utf-8').read())
    return manifest['version']


def main(merge_base):
    before, after = fields_at(merge_base), fields_at(None)
    # A model new on this branch gets a new, empty table: nothing to fill.
    known_models = {model for model, _field in before}
    added = {key: spec for key, spec in after.items()
             if key not in before and key[0] in known_models}
    version = manifest_version()
    pre_text = ''
    for path in glob.glob(f'{MODULE}/migrations/{version}/pre-*.py'):
        pre_text += open(path, encoding='utf-8').read()

    failures = []
    for (model, field), spec in sorted(added.items()):
        if spec['stored_compute']:
            if model in CRON_WRITTEN:
                print(f"::warning::New stored computed field {model}.{field}: the upgrade "
                      f"recomputes every row of a table a cron writes. Switch that cron off "
                      f"for the release, check the installed version, switch it back on.")
            continue
        if spec['default'] in (None, False):
            continue
        if field not in pre_text:
            failures.append(f"{model}.{field}")

    if failures:
        for name in failures:
            print(f"::error file={MODULE}/migrations/{version}::New stored field {name} has a "
                  f"default, and no pre-migrate in migrations/{version}/ makes its column. "
                  f"Add one that calls upgrade.add_column, so -u does not rewrite every row "
                  f"while the crons run.")
        return 1
    print(f"OK: {len(added)} new stored field(s), every defaulted one has its column "
          f"made in a pre-migrate.")
    return 0


if __name__ == '__main__':
    os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
    sys.exit(main(sys.argv[1]))
