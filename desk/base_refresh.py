"""Narrow exception to linear proof history: a fast-forward refresh of the same PR.

The first parent is the previously submitted proof; the second is the new base.
Every base delta may only add regular proof files for *other* units. Thus the
catalog, checker, frozen definitions, dependency pins and prior child origins
are byte-identical, not merely equivalent according to a contributor.
"""
import re

PATH = rb'lean/PEqualBQP/Outside/(?:L_([a-z0-9_]+)|R_([a-z0-9_]+)_[1-9][0-9]{0,2})\.lean'
ADD = re.compile(rb':000000 100644 0{40} [0-9a-f]{40} A\0(' + PATH + rb')\0')
MAX_REFRESHES = 32


def only_other_additions(git, before, after, own):
    diff = git('diff-tree', '--no-abbrev', '--raw', '--no-renames', '--ignore-submodules=none',
               '-r', '-z', before, after, '--')
    unit = re.fullmatch(PATH, own.encode()).groups()
    pos = 0
    while match := ADD.match(diff, pos):
        if (match[2] or match[3]) == (unit[0] or unit[1]):
            return False
        pos = match.end()
    return pos > 0 and pos == len(diff)
