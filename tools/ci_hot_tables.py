#!/usr/bin/env python3
"""A new column on a table a cron writes ships with a pre-migrate.

    tools/ci_hot_tables.py origin/main     # the diff of HEAD against a base ref
    tools/ci_hot_tables.py --self-test     # the check against synthetic trees

Cloudpepper runs `-u pan_mail_pro` while the live crons keep running, and
cannot pause them. A new stored field with a default (or a stored compute, a
stored related, a required field) makes Odoo fill the column for every
existing row in the upgrade's transaction; on a table the fetch cron writes
every minute that UPDATE hits a row changed under it, PostgreSQL refuses to
serialize it, the upgrade rolls back and the service restarts on code whose
column is not there (Juffermans, 26-11-2026). The fix is a pre-migrate for
the new version that creates the column first, metadata-only:
`pan_mail_pro/migrations/hot_columns.py`. This check fails a diff that adds
such a field without one.

HOT_MODELS is the one list of the tables a cron writes. A model goes on it
when a cron writes its rows often enough to meet an upgrade.
"""
import ast
import re
import subprocess
import sys
import tempfile
from pathlib import Path

MODULE = 'pan_mail_pro'

HOT_MODELS = {
    'pan.mail.mailbox': 'the cron "Mail Pro: Fetch Incoming Mail" writes it every minute',
}

# Field types without a column of their own on the model's table.
NO_COLUMN = {'One2many', 'Many2many'}


def _literal(node):
    try:
        return ast.literal_eval(node)
    except ValueError:
        return None


def _model_of(cls):
    """The model a class body adds fields to: its `_name`, else its `_inherit`
    when that names one model."""
    name = inherit = None
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 \
                and isinstance(stmt.targets[0], ast.Name):
            if stmt.targets[0].id == '_name':
                name = _literal(stmt.value)
            elif stmt.targets[0].id == '_inherit':
                inherit = _literal(stmt.value)
    if isinstance(name, str):
        return name
    if isinstance(inherit, str):
        return inherit
    if isinstance(inherit, (list, tuple)):
        # Extending several models at once: the hot one is the one that counts.
        hot = [m for m in inherit if m in HOT_MODELS]
        return hot[0] if hot else (inherit[0] if inherit else None)
    return None


def _fields(source):
    """{(model, field): fills} for every field with a column. `fills` is why
    Odoo would write every existing row when it creates the column, or None."""
    found = {}
    for cls in ast.walk(ast.parse(source)):
        if not isinstance(cls, ast.ClassDef):
            continue
        model = _model_of(cls)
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
            store = _literal(kw['store']) if 'store' in kw else None
            computed = 'compute' in kw or 'related' in kw
            if store is False or (computed and store is not True):
                continue
            fills = None
            if 'default' in kw:
                fills = 'a default'
            elif computed:
                fills = 'a stored compute' if 'compute' in kw else 'a stored related'
            elif _literal(kw['required']) is True if 'required' in kw else False:
                fills = 'required'
            found[(model, stmt.targets[0].id)] = fills
    return found


def collect(files):
    """`files` is {path: source} of the module's models."""
    found = {}
    for path, source in sorted(files.items()):
        for key, fills in _fields(source).items():
            # Two classes declaring one field: the one that fills rows wins.
            found[key] = found.get(key) or fills
    return found


def offending(base_files, head_files, version, migrations):
    """The new columns on a hot table that no pre-migrate of `version`
    creates. `migrations` is {path: source} under the module's migrations/."""
    base = collect(base_files)
    head = collect(head_files)
    pre = '\n'.join(src for path, src in migrations.items()
                    if path.endswith(f'migrations/{version}/pre-migrate.py'))
    problems = []
    for (model, field), fills in sorted(head.items()):
        if model not in HOT_MODELS or not fills or (model, field) in base:
            continue
        table = model.replace('.', '_')
        # Any first argument (cr, env.cr), the names positional or by keyword.
        calls = re.findall(r'add_column\((.*?)\)', pre, re.S)
        named = re.compile(r"['\"]%s['\"]" % re.escape(table)), \
            re.compile(r"['\"]%s['\"]" % re.escape(field))
        if not any(named[0].search(c) and named[1].search(c) for c in calls):
            problems.append(
                f'{model}.{field} is a new column with {fills} on {table}, and '
                f'{HOT_MODELS[model]}. Odoo would fill it with an UPDATE of every row '
                f'during -u while that cron runs, and the upgrade fails on a serialization '
                f'error. Create it first in {MODULE}/migrations/{version}/pre-migrate.py '
                f"with hot_columns.add_column(cr, '{table}', '{field}', <type>, <default>); "
                f'see {MODULE}/migrations/hot_columns.py.')
    return problems


def _tree(root):
    root = Path(root)
    models = {str(p.relative_to(root)): p.read_text()
              for p in (root / MODULE / 'models').rglob('*.py')}
    migrations = {str(p.relative_to(root)): p.read_text()
                  for p in (root / MODULE / 'migrations').rglob('*.py')}
    manifest = ast.literal_eval((root / MODULE / '__manifest__.py').read_text())
    return models, migrations, manifest['version']


def _git_tree(ref):
    names = subprocess.run(
        ['git', 'ls-tree', '-r', '--name-only', ref, f'{MODULE}/models'],
        check=True, capture_output=True, text=True).stdout.split()
    return {name: subprocess.run(['git', 'show', f'{ref}:{name}'], check=True,
                                 capture_output=True, text=True).stdout
            for name in names if name.endswith('.py')}


def self_test():
    """A defaulted field added to the mailbox fails without a pre-migrate and
    passes with one; an unstored field or one on a cold model never fails."""
    base = {'m.py': (
        "class M(models.Model):\n"
        "    _name = 'pan.mail.mailbox'\n"
        "    name = fields.Char()\n")}
    added = (
        "    sync_enabled = fields.Boolean(default=True)\n"
        "    label = fields.Char(compute='_c')\n"
        "    run_ids = fields.One2many('x', 'y')\n")
    head = {'m.py': base['m.py'] + added,
            'other.py': "class O(models.Model):\n    _name = 'pan.mail.other'\n"
                        "    flag = fields.Boolean(default=True)\n"}
    version = '19.0.99.0.0'
    failures = offending(base, head, version, {})
    assert len(failures) == 1 and 'pan.mail.mailbox.sync_enabled' in failures[0], failures
    pre = {f'{MODULE}/migrations/{version}/pre-migrate.py':
           "hot_columns.add_column(cr, 'pan_mail_mailbox', 'sync_enabled', 'boolean', True)"}
    assert offending(base, head, version, pre) == [], 'a pre-migrate should satisfy it'
    stale = {f'{MODULE}/migrations/19.0.98.0.0/pre-migrate.py': pre.popitem()[1]}
    assert offending(base, head, version, stale), 'an older version folder never runs'
    computed = {'m.py': base['m.py'] + "    n = fields.Integer(compute='_c', store=True)\n"}
    assert offending(base, computed, version, {}), 'a stored compute fills every row too'
    inherit = {'m.py': base['m.py'], 'i.py': (
        "class I(models.Model):\n    _inherit = 'pan.mail.mailbox'\n"
        "    x = fields.Selection([], required=True)\n")}
    assert offending(base, inherit, version, {}), 'an _inherit adds columns too'
    mixed = {'m.py': base['m.py'], 'i.py': (
        "class I(models.Model):\n    _inherit = ['pan.mail.mailbox', 'mail.activity.mixin']\n"
        "    y = fields.Boolean(default=True)\n")}
    assert offending(base, mixed, version, {}), 'a list _inherit adds columns too'
    keywords = {f'{MODULE}/migrations/{version}/pre-migrate.py':
                "hot_columns.add_column(env.cr, table='pan_mail_mailbox',\n"
                "    column='sync_enabled', field_type='boolean', default=True)"}
    assert offending(base, head, version, keywords) == [], 'keywords and env.cr count'
    print('OK: self-test of the hot table check.')

    # The same against real files, as the git path reads them.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / MODULE / 'models').mkdir(parents=True)
        (root / MODULE / 'migrations').mkdir()
        (root / MODULE / '__manifest__.py').write_text(f"{{'version': '{version}'}}")
        (root / MODULE / 'models' / 'm.py').write_text(head['m.py'])
        models, migrations, v = _tree(root)
        assert offending({'m.py': base['m.py']}, models, v, migrations)


def main(argv):
    if argv[1:] == ['--self-test']:
        self_test()
        return 0
    if len(argv) != 2:
        print(__doc__)
        return 2
    base = _git_tree(argv[1])
    models, migrations, version = _tree(Path(__file__).resolve().parents[1])
    problems = offending(base, models, version, migrations)
    for problem in problems:
        print(f'::error::{problem}')
    if not problems:
        print(f'OK: no new column on a cron-written table without a pre-migrate '
              f'({", ".join(sorted(HOT_MODELS))}).')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
