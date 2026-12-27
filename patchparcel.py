#!/usr/bin/env python3
"""Give a reviewer a bounded Markdown parcel of tracked working-tree excerpts."""
import argparse
from collections import Counter
from dataclasses import dataclass
from fnmatch import fnmatchcase
import html
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

HEADER = '# PatchParcel\n\nTracked working-tree excerpts · lines are inclusive.\n'
FILE_LIMIT = 1024 * 1024
PRIVATE_NAMES = {
    '.git', '.ssh', '.aws', '.gnupg', '.netrc', '.npmrc', '.pypirc',
    'auth.json', 'credentials', 'credentials.json', 'id_rsa', 'id_ed25519',
    'secrets', 'secret', 'kubeconfig', 'keychain', 'service-account.json',
}
PRIVATE_EXT = ('.p12', '.pem', '.jks', '.key', '.pfx', '.keystore', '.kdbx', '.gpg')
SENSITIVE = re.compile(
    r'-----BEGIN [^-]*PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-(?:proj-)?)[A-Za-z0-9_-]{18,}'
    r'|(?im:^\s*(?:export\s+)?["\x27]?(?:\w*[_-])?(?:token|api[_-]?key|secret|password|passwd|authorization)'
    r'["\x27]?\s*[:=]\s*\S+)'
)


def git(root, *args):
    result = subprocess.run(['git', '-c', 'core.fsmonitor=false', '-C', str(root), *args],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if result.returncode:
        raise ValueError(f'git {args[0]} failed. Check the repository and revision.')
    return result.stdout


def tracked(root, changed):
    raw = git(root, 'ls-files', '--cached', '-z')
    names = set(raw.rstrip(b'\0').split(b'\0')) - {b''}
    if changed:
        diff = git(root, 'diff', '--no-ext-diff', '--no-textconv', '--name-only', '-z',
                   '--diff-filter=ACMRT', 'HEAD', '--')
        names.intersection_update(diff.split(b'\0'))
    return sorted(names)


def private(path):
    for part in path.parts:
        name = part.casefold()
        if (name in PRIVATE_NAMES or name.endswith(PRIVATE_EXT)
                or re.search(r'(^|[._-])(?:env|secrets?|credentials?)(?:[._-]|$)', name)):
            return True
    return False


def read_source(root, name, git_lines=False):
    """Skip symlink components, missing files and non-text input before selection."""
    path = Path(name)
    if path.is_absolute() or '..' in path.parts or any(not c.isprintable() for c in name):
        return None, 'unusual-path'
    if private(path):
        return None, 'private-name'
    current = root
    try:
        for part in path.parts:
            current /= part
            mode = current.lstat().st_mode
            if stat.S_ISLNK(mode):
                return None, 'symlink'
        if not stat.S_ISREG(mode):
            return None, 'non-file'
        with current.open('rb') as fh:
            raw = fh.read(FILE_LIMIT + 1)
    except FileNotFoundError:
        return None, 'deleted'
    except OSError as exc:
        raise ValueError(f'cannot read a tracked file ({type(exc).__name__})') from exc
    if len(raw) > FILE_LIMIT:
        return None, 'large'
    if b'\0' in raw:
        return None, 'binary'
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeError:
        return None, 'encoding'
    text = text.replace('\r\n', '\n')
    if git_lines and '\r' in text:
        return None, 'line-ending'
    text = text.replace('\r', '\n')
    if SENSITIVE.search(text):
        return None, 'sensitive-pattern'
    # Git counts LF, not other Unicode line separators.
    lines = text.split('\n')
    if not lines[-1]:
        lines.pop()
    return lines, None


@dataclass
class Excerpt:
    path: str
    number: int
    score: int
    lines: list[str]
    focus: tuple[int, int] = (0, 0)


def changed_ranges(root, name):
    """Inclusive, one-based additions. Never use diff body text for the parcel."""
    diff = git(root, '--literal-pathspecs', 'diff', '--no-color', '--no-ext-diff',
               '--no-textconv', '--no-renames', '--unified=0', '--text', 'HEAD', '--', name)
    for match in re.finditer(rb'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@', diff, re.MULTILINE):
        first = int(match[1])
        count = int(match[2]) if match[2] is not None else 1
        if count:
            yield first, first + count - 1


def changed_windows(root, path, content, terms, size, context):
    """Split overlapping context at the midpoint between changed ranges."""
    ranges = list(changed_ranges(root, path))
    for i, (first, last) in enumerate(ranges):
        if first < 1 or last > len(content):
            raise ValueError('git line numbers disagree with the working tree')
        left = max(1, first - context)
        right = min(len(content), last + context)
        if i:
            left = max(left, (ranges[i - 1][1] + first) // 2 + 1)
        if i + 1 < len(ranges):
            right = min(right, (last + ranges[i + 1][0]) // 2)
        item = best_window(path, content[left - 1:right], terms, size, left, (first, last))
        if item:
            yield item


def best_window(path, lines, terms, size, number=1, focus=(0, 0)):
    """Choose a continuous section, favoring distinct terms then hit lines."""
    if not lines or all(not line.strip() for line in lines):
        return None
    path_hits = {term for term in terms if term in path.casefold()}
    width = min(len(lines), size)
    low, high = 0, len(lines) - width
    if focus != (0, 0):
        # Every shortened window must still include a changed line.
        low = max(low, focus[0] - number - width + 1)
        high = min(high, focus[1] - number)
        if high < low:
            return None
    if not terms:
        start = 0 if not focus[0] else min(high, max(low, focus[0] - number - width // 2))
        return Excerpt(path, number + start, 1, lines[start:start + width], focus)
    hits = []
    for line in lines:
        folded = line.casefold()
        hits.append([term for term in terms if term in folded])
    counts = Counter()
    best, start, n_lines = -1, 0, 0
    for i, row in enumerate(hits):
        n_lines += bool(row)
        counts.update(row)
        if i >= width:
            older = hits[i - width]
            n_lines -= bool(older)
            for term in older:
                counts[term] -= 1
                if not counts[term]:
                    del counts[term]
        if not low <= i + 1 - width <= high:
            continue
        score = len(path_hits | counts.keys()) * (width + 1) + n_lines
        if score > best:
            best = score
            start = i - width + 1
    if best <= 0:
        return None
    # Center isolated hits where there is room on both sides.
    selected = [k for k in range(start, start + width) if hits[k]]
    if selected:
        start = max(low, min(high, (selected[0] + selected[-1] - width + 1) // 2))
    # Rank across files with a fixed scale, independent of file length.
    score = len(path_hits | {w for i in selected for w in hits[i]}) * (size + 1) + len(selected)
    return Excerpt(path, number + start, score, lines[start:start + width], focus)


def render(item):
    suffix = Path(item.path).suffix[1:]
    lang = suffix if re.fullmatch(r'[A-Za-z0-9_+-]{1,16}', suffix) else ''
    code = '\n'.join(item.lines)
    fence = '`' * max(3, 1 + max((len(x) for x in re.findall('`+', code)), default=0))
    quoted = html.escape(item.path).replace('`', '&#96;')
    end = item.number + len(item.lines) - 1
    return f'\n## <code>{quoted}:L{item.number}-L{end}</code>\n\n{fence}{lang}\n{code}\n{fence}\n'


def pack(root, terms, budget=16000, lines=48, changed=False, include=(), exclude=(), hunks=False, context=3):
    candidates = []
    stats = Counter()
    for raw in tracked(root, changed or hunks):
        try:
            name = raw.decode('utf-8')
        except UnicodeError:
            stats['unusual-path'] += 1
            continue
        if (include and not any(fnmatchcase(name, g) for g in include)) or any(fnmatchcase(name, g) for g in exclude):
            stats['filtered'] += 1
            continue
        content, reason = read_source(root, name, git_lines=hunks)
        if reason:
            stats[reason] += 1
            continue
        count = len(candidates)
        if hunks:
            candidates.extend(changed_windows(root, name, content, terms, lines, context))
        else:
            excerpt = best_window(name, content, terms, lines)
            if excerpt:
                candidates.append(excerpt)
        if len(candidates) == count:
            stats['no-match'] += 1
    output = [HEADER]
    remaining = budget - len(HEADER.encode())
    for excerpt in sorted(candidates, key=lambda s: (-s.score, s.path)):
        block = render(excerpt)
        if len(block.encode()) > remaining:
            # Re-rank smaller windows instead of cutting UTF-8 or a code fence.
            low, high = 1, len(excerpt.lines) - 1
            fit = None
            while low <= high:
                size = (low + high) // 2
                smaller = best_window(excerpt.path, excerpt.lines, terms, size,
                                      excerpt.number, excerpt.focus)
                if smaller is None:
                    low = size + 1
                    continue
                attempt = render(smaller)
                if len(attempt.encode()) <= remaining:
                    fit = attempt
                    low = size + 1
                else:
                    high = size - 1
            block = fit
        if block is None:
            stats['budget'] += 1
            continue
        output.append(block)
        remaining -= len(block.encode())
        stats['included'] += 1
    return ''.join(output) if len(output) > 1 else '', stats


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('repo', type=Path, nargs='?', default=Path.cwd())
    p.add_argument('-q', '--query', default='', help='space-separated literal terms')
    p.add_argument('--bytes', type=int, default=16000, help='UTF-8 output ceiling')
    p.add_argument('--lines', type=int, default=48, help='maximum lines per file')
    p.add_argument('--changed', action='store_true', help='only tracked differences from HEAD')
    p.add_argument('--hunks', action='store_true', help='one excerpt per addition or replacement against HEAD')
    p.add_argument('--context', type=int, metavar='N', help='lines around each hunk (default 3)')
    p.add_argument('--include', action='append', default=[], metavar='GLOB')
    p.add_argument('--exclude', action='append', default=[], metavar='GLOB')
    args = p.parse_args()
    if args.context is not None and (not args.hunks or not 0 <= args.context <= 2000):
        p.error('--context requires --hunks and a value from 0 to 2000')
    terms = set(args.query.casefold().split())
    if not (1 <= args.lines <= 2000) or args.bytes < 1 or len(terms) > 32:
        p.error('expected 1–2000 lines, positive byte limit and up to 32 search terms')
    try:
        root = Path(os.fsdecode(git(args.repo, 'rev-parse', '--show-toplevel').removesuffix(b'\n')))
        output, stats = pack(root, terms, args.bytes, args.lines, args.changed, args.include, args.exclude,
                             args.hunks, 3 if args.context is None else args.context)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        p.error(str(exc))
    print(f'{len(output.encode())}/{args.bytes} bytes · ' +
          ' · '.join(f'{v} {k}' for k, v in sorted(stats.items())), file=sys.stderr)
    if not output:
        print('No matching excerpts fit. Review filters and byte budget.', file=sys.stderr)
        return 1
    sys.stdout.buffer.write(output.encode('utf-8'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
