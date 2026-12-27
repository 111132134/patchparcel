from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import patchparcel as p

HERE = Path(__file__).resolve().parent


class ParcelTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.git('init', '-q')

    def git(self, *args):
        return subprocess.run(['git', '-C', self.root, *args], check=True, capture_output=True)

    def add(self, path, data):
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data if isinstance(data, bytes) else data.encode())
        self.git('add', '--', path)

    def run_cli(self, *args):
        return subprocess.run([sys.executable, HERE/'patchparcel.py', self.root, *args], capture_output=True)

    def test_non_ascii_budget_and_line_numbers(self):
        self.add('例子.py', '\n'.join('中文段落' + str(i) for i in range(30)) + '\n')
        out = self.run_cli('-q', '段落15', '--bytes', '195')
        self.assertEqual(out.returncode, 0)
        self.assertLessEqual(len(out.stdout), 195)
        self.assertIn('段落15', out.stdout.decode())
        self.assertTrue(out.stdout.endswith(b'```\n'))

    def test_tiny_budget_empty(self):
        self.add('a.py', '内容\n')
        out = self.run_cli('--bytes', '40')
        self.assertEqual((out.returncode, out.stdout), (1, b''))

    def test_secret_patterns_binary_and_untracked_skipped(self):
        self.add('.env.local', 'exclude')
        self.add('auth.json', 'exclude')
        self.add('a.png', b'exclude\0')
        self.add('b.txt', 'password = example-placeholder\nexclude')
        self.add('notes.md', 'show')
        (self.root/'new.txt').write_text('exclude')
        out, stats = p.pack(self.root, set())
        self.assertIn('show', out)
        self.assertNotIn('exclude', out)
        self.assertEqual(stats['private-name'], 2)
        self.assertEqual(stats['sensitive-pattern'], 1)

    def test_parent_symlink(self):
        self.add('src/file', 'private')
        (self.root/'src').rename(self.root/'other')
        (self.root/'src').symlink_to(self.root/'other', target_is_directory=True)
        self.assertEqual(p.pack(self.root, set())[1]['symlink'], 1)

    def test_fences_and_unusual_path(self):
        self.add('a`<x>.md', '````\ntext')
        out, _ = p.pack(self.root, set())
        self.assertIn('`````md', out)
        self.assertIn('&lt;x&gt;', out)

    def test_changed_finds_staged_and_unstaged(self):
        self.add('a', 'v1')
        self.add('b', 'v1')
        self.add('c', 'v1')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 '-c', 'commit.gpgsign=false', 'commit', '-qm', 'Fixture')
        self.add('a', 'staged')
        (self.root/'b').write_text('unstaged')
        output, stats = p.pack(self.root, set(), changed=True)
        self.assertIn('staged', output)
        self.assertIn('unstaged', output)
        self.assertNotIn('v1', output)
        self.assertEqual(stats['included'], 2)

    def commit_fixture(self):
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 '-c', 'commit.gpgsign=false', 'commit', '-qm', 'Fixture')

    def test_multiple_hunks_split_context_and_ignore_deleted_text(self):
        self.add('log.md', 'head\nold copy\nb\nc\nd\ne\nold again\nend\n')
        self.commit_fixture()
        (self.root/'log.md').write_text('head\nnew copy\nb\nc\nd\ne\nfix here\nend\n')
        out, stats = p.pack(self.root, set(), hunks=True, context=8)
        self.assertEqual(stats['included'], 2)
        self.assertIn('log.md:L1-L4', out)
        self.assertIn('log.md:L5-L8', out)
        self.assertNotIn('old', out)
        res = self.run_cli('--hunks', '--context', '0', '-q', 'fix')
        self.assertEqual(res.returncode, 0)
        self.assertIn(b'log.md:L7-L7', res.stdout)
        self.assertNotIn(b'new copy', res.stdout)

    def test_truncation_keeps_the_change(self):
        lines = [f'example {i}' for i in range(90)]
        self.add('notes', '\n'.join(lines))
        self.commit_fixture()
        lines[74] = '新行'
        (self.root/'notes').write_text('\n'.join(lines))
        out = self.run_cli('--hunks', '--context', '90', '--bytes', '124')
        self.assertEqual(out.returncode, 0)
        self.assertLessEqual(len(out.stdout), 124)
        self.assertIn('新行', out.stdout.decode())
        self.assertIn('notes:L75-L75', self.run_cli('--hunks', '--lines', '1').stdout.decode())
        self.assertEqual(self.run_cli('--hunks', '-q', 'example', '--lines', '1').returncode, 1)

    def test_hunks_exclude_deletions_and_protect_patterns(self):
        self.add('a', 'old\nkeep\n')
        self.add('b', 'clean\n')
        self.commit_fixture()
        (self.root/'a').write_text('keep\n')
        (self.root/'b').write_text('password = example-placeholder\n')
        self.add('new', 'safe text\n')
        out, stats = p.pack(self.root, set(), hunks=True)
        self.assertEqual(stats['included'], 1)
        self.assertEqual(stats['sensitive-pattern'], 1)
        self.assertIn('new:L1-L1', out)
        self.assertNotIn('keep', out)

    def test_literal_pathspec_crlf_and_staged_replacements(self):
        self.add('[a].txt', 'one\r\ntwo\r\nthree\r\n')
        self.add('a.txt', 'never\n')
        self.commit_fixture()
        self.add('[a].txt', 'one\r\nupdated\r\nthree\r\n')
        (self.root/'a.txt').write_text('ignore\nthis\nchange\n')
        out = self.run_cli('--hunks', '--context', '0', '--exclude', 'a.txt')
        self.assertIn(b'[a].txt:L2-L2', out.stdout)
        self.assertNotIn(b'ignore', out.stdout)

    def test_context_validated(self):
        self.assertEqual(self.run_cli('--context', '0').returncode, 2)
        self.assertEqual(self.run_cli('--hunks', '--context', '-1').returncode, 2)

    def test_centered_and_numbered(self):
        self.add('a.py', 'a\nb\nc\nmatch\ne\nf\n')
        out, _ = p.pack(self.root, {'match'}, lines=3)
        self.assertIn('a.py:L3-L5', out)
        self.assertIn('c\nmatch\ne', out)

    def test_terms_and_globs(self):
        self.add('src/a.py', 'one')
        self.add('src/z.py', 'one two')
        self.add('src/a.md', 'one two')
        output, _ = p.pack(self.root, {'one', 'two'}, include=['*.py'])
        self.assertLess(output.index('z.py'), output.index('a.py'))
        self.assertNotIn('a.md', output)


if __name__ == '__main__':
    unittest.main()
