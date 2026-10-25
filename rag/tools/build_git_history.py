"""
Per-file git history of an indexed repository at its pinned commit, for the
hub's "who changed this, and when" panels (git_history.py).

Reads one `git log --name-only` over the whole history (a blob-less clone is
enough: only commits and trees are needed) and keeps, for every file the
index contains, the number of commits, the first and last change, the top
contributors (bots left out) and the three most recent commits. Names are
the public commit author names; e-mail addresses are never stored. A file
renamed earlier counts only its commits under the current path.

    git clone --bare --filter=blob:none https://github.com/ushahidi/platform.git ~/drih-cache/ushahidi-history.git
    python tools/build_git_history.py --git ~/drih-cache/ushahidi-history.git --files files.txt \\
        --out data/git_history_ushahidi.json
"""

import argparse
import json
import subprocess
from collections import Counter, defaultdict

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402

SEPARATOR = "\x1e"


def read_log(git_dir, commit):
    """[(sha, date, author, subject, [files])] newest first."""

    out = subprocess.run(
        ["git", "--git-dir", str(git_dir), "log", "--no-renames", "--name-only",
         f"--format={SEPARATOR}%H%x09%as%x09%an%x09%s", commit],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout
    commits = []
    for block in out.split(SEPARATOR)[1:]:
        lines = block.strip("\n").split("\n")
        sha, date, author, subject = (lines[0].split("\t", 3) + ["", "", "", ""])[:4]
        commits.append((sha, date, author, subject, [line for line in lines[1:] if line.strip()]))
    return commits


def summarize(commits, wanted):
    per_file = defaultdict(list)
    for sha, date, author, subject, files in commits:
        for path in files:
            if path in wanted:
                per_file[path].append((sha, date, author, subject))
    history = {}
    for path, entries in per_file.items():
        # one person, several spellings ("mh-asmi" / "Mh-Asmi"): count case-insensitively,
        # show the spelling used most often
        humans = [author for _, _, author, _ in entries if "[bot]" not in author and author.lower() != "dependabot"]
        spellings = defaultdict(Counter)
        for author in humans:
            spellings[author.lower()][author] += 1
        authors = Counter({spellings[key].most_common(1)[0][0]: sum(spellings[key].values()) for key in spellings})
        history[path] = {
            "commits": len(entries),
            "first": entries[-1][1],
            "last": entries[0][1],
            "last_author": entries[0][2],
            "top_authors": [[name, count] for name, count in authors.most_common(3)],
            "recent": [{"sha": sha[:10], "date": date, "author": author, "subject": subject[:120]}
                       for sha, date, author, subject in entries[:3]],
        }
    return history


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--git", required=True, help="bare (blob-less) clone of the repository")
    parser.add_argument("--commit", default=config.USHAHIDI_COMMIT)
    parser.add_argument("--files", required=True, help="text file with one repository path per line (the indexed files)")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    wanted = {line.strip() for line in open(args.files, encoding="utf-8") if line.strip()}
    commits = read_log(args.git, args.commit)
    history = summarize(commits, wanted)
    payload = {"commit": args.commit, "commits_read": len(commits), "files": len(history), "history": history}
    Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
    print(json.dumps({k: v for k, v in payload.items() if k != "history"}))


if __name__ == "__main__":
    main()
