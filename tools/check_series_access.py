#!/usr/bin/env python3
"""Odoo 20's access file says what main's ACL and record rules say.

    tools/check_series_access.py        # exit 1 and one line per difference

Odoo 20 has one model for both (`ir.access`), so the 20.0 cut lays
tools/series/20.0/pan_mail_pro/security/ir.access.csv over the two files main
has, and nothing else compares them. An access row that stays behind is a
screen that fails on 20; a rule that stays behind is a colleague's mailbox or
draft everybody can read there. One row of the 20 file is one ACL row plus
the rule for the same model and group. On a series branch the two sources are
gone and there is nothing to compare. Run by tools/ci_lint.sh.
"""
import csv
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACL = ROOT / 'pan_mail_pro/security/ir.model.access.csv'
RULES = ROOT / 'pan_mail_pro/security/pan_mail_pro_security.xml'
ACCESS = ROOT / 'tools/series/20.0/pan_mail_pro/security/ir.access.csv'
OPERATIONS = (('c', 'perm_create'), ('r', 'perm_read'), ('u', 'perm_write'), ('d', 'perm_unlink'))


def model_name(xmlid):
    return xmlid.split('.')[-1].removeprefix('model_').replace('_', '.')


def squeeze(domain):
    text = ''.join((domain or '').split())
    return '' if text == "[(1,'=',1)]" else text


def read(path):
    with path.open(encoding='utf-8', newline='') as source:
        return list(csv.DictReader(source))


def rules():
    """{(model, group): domain}; a rule this cannot place is a problem."""
    found, problems = {}, []
    for record in ET.parse(RULES).iter('record'):
        if record.get('model') != 'ir.rule':
            continue
        fields = {field.get('name'): field for field in record.iter('field')}
        groups = re.findall(r"ref\('([^']+)'\)", fields['groups'].get('eval') or '') \
            if 'groups' in fields else []
        narrowed = [name for name in fields if name.startswith('perm_')
                    and fields[name].get('eval') not in ('True', '1')]
        key = (model_name(fields['model_id'].get('ref')), groups[0] if groups else '')
        if len(groups) != 1 or narrowed or key in found:
            problems.append(f"{record.get('id')}: a rule with one group, all operations and no "
                            f"second rule beside it is all this check reads; extend it")
            continue
        found[key] = squeeze(fields['domain_force'].text)
    return found, problems


def main():
    if not (ACL.exists() and ACCESS.exists()):
        print("OK: a series branch, nothing to compare.")
        return 0
    domains, problems = rules()
    access = {row['id']: row for row in read(ACCESS)}
    for row in read(ACL):
        key = (model_name(row['model_id:id']), row['group_id:id'])
        want = {
            'model_id': key[0], 'group_id/id': key[1],
            'operation': ''.join(letter for letter, perm in OPERATIONS if row[perm] == '1'),
            'domain': domains.pop(key, ''),
        }
        have = access.pop(row['id'], None)
        if have is None:
            problems.append(f"{row['id']} is missing")
            continue
        have = {**{name: have[name] for name in want}, 'domain': squeeze(have['domain'])}
        problems += [f"{row['id']}: {name} is {have[name]!r}, main says {want[name]!r}"
                     for name in want if have[name] != want[name]]
    problems += [f"{name} is on 20 only" for name in access]
    problems += [f"the rule for {model}, {group} has no access row to carry it"
                 for model, group in domains]
    for problem in problems:
        print(f"::error file={ACCESS.relative_to(ROOT)}::{problem}")
    if not problems:
        print(f"OK: {len(read(ACCESS))} access rows on 20, every ACL row and record rule of main.")
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
