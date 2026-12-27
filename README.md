# PatchParcel

给同事看一段队列逻辑时，通常还得补一句“在第几行”。PatchParcel 把仓库相对路径和行号写在代码上方。可以先定好整份 Markdown 的字节上限。

在这个仓库的 Git 工作区运行下面的命令。需要 Python 3.9+ 和 Git。

```sh
python3 patchparcel.py -q next_track --include 'examples/*.py' --lines 5 --bytes 512
```

这条命令的[完整输出](docs/parcel.md)占 225 字节。

## <code>examples/queue.py:L1-L5</code>

```py
"""Sample tracked source for a parcel."""

def next_track(queue):
    if not queue:
        return None
```

另一个常用场景是给正在修改的代码做交接。把下一行的 `/path/to/repo`换成自己的仓库即可。

```sh
python3 patchparcel.py /path/to/repo --changed -q 'cache refresh' --exclude 'vendor/*' --bytes 8000
```

`--changed` 以 HEAD 为准，取暂存区和工作区变化涉及的现存文件，读取工作区当前内容。它选择的是含匹配词的连续片段，不保证包含每一行改动。重定向输出前先看终端结果，`>` 本身会清空同名文件。

## 只看改动附近

```sh
python3 patchparcel.py /path/to/repo --hunks --context 2 --lines 20 --bytes 8000
```

第 75 行改了一个字，用 `--hunks --context 2` 会看到第 73 到 77 行。即使字节预算只够放一行，工具也会优先保留第 75 行。每个新增或替换区段单独取一段。同一文件可以出现多次，重叠的上下文从中间分开。`--context 0` 只保留改动行，`--lines` 限制每段长度。输入 `-q` 会继续筛选，所以不一定收录所有改动。

只取当前文件里的内容。纯删除、已移除的文件、只有权限变动的文件不会产生片段。这个模式依赖 Git 的行号，带独立回车符的旧式文本会跳过。若怀疑有遗漏，直接用 `git diff HEAD` 复核。

**分享前自己读一遍。** 默认跳过未跟踪文件、符号链接、常见凭据文件名、部分敏感赋值、非 UTF-8 文件和超过 1 MiB 的文件。规则可能误判，也会漏掉业务数据和没有明显特征的密钥。只在可信、没有并发改写的本地仓库使用。

## Reading the budget

Run in a Git checkout. A source ZIP alone has no Git index. The byte limit covers the heading, paths, fences and text encoded as UTF-8. It does not estimate model tokens. Counts and exclusions go to stderr. Markdown goes to stdout. Exit 1 means no excerpt fit or matched, and 2 means invalid arguments or a Git error.

The query is a set of up to 32 literal, case-insensitive terms. The best window in a file favors more distinct terms, then more lines with hits. Each file contributes at most one excerpt. A smaller window may be used to stay under budget. This greedy order can leave unused bytes. Without a query, the tool starts at the top of each file. Globs match the entire relative path, including slashes.

For a review focused on edits, use `--hunks --context 2`. This implies `--changed` and takes at most one excerpt per added or replaced range, so a file can appear more than once. The default context is three lines per side. Overlapping context is split. The line limit applies per excerpt, the byte limit to the full parcel. Every selected window intersects the edit, including when the budget shrinks it. Pure deletions, mode changes and files with bare CR line endings produce no excerpts. A rename can appear as a new file. For a full patch, use Git directly.

Use `--changed` for paths differing from HEAD, including staged edits. Output is taken from files on disk. Review every excerpt before sharing it. The skip rules are heuristics and cannot guarantee that all credentials or private content are removed.

`python3 -m unittest` creates disposable local Git fixtures. [MIT](LICENSE) · #deClaude
