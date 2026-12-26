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
