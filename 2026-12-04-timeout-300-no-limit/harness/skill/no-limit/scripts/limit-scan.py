#!/usr/bin/env python3
"""Аудит лимитов в коде: где число ограничивает время, размер или число попыток и чем оно объяснено.

Ищет в исходниках числа рядом с limit-словами (timeout, max, retry, batch, ttl, sleep и прочие)
и классифицирует каждое:
  ОБОСНОВАНО  - рядом комментарий с причиной (замер, спека, инцидент, ссылка на тикет или URL)
  КОММЕНТАРИЙ - комментарий есть, причины в нём нет
  ГОЛОЕ       - числа рядом с лимит-словом комментарий не сопровождает вовсе

Окно поиска причины - 3 строки выше числа. Причина лимита пишется строкой-двумя над константой;
дальше 3 строк начинается чужой блок. Верхняя граница окна важнее нижней: слишком широкое окно
приписывает константе причину соседа, слишком узкое теряет многострочные комментарии.

Исключаются: 0, 1, 2 (не лимиты, а структура), перевод единиц (* 1000, / 1024, * 100) и
перечисления, где число рядом с limit-словом случайно. Исключения - эвристика, поэтому
в отчёте есть класс «исключено», а не молчание.

Использование:
  limit-scan.py [пути...] [--since REV | --staged] [--json] [--fail-on bare|commented|none]
  limit-scan.py src/ --since origin/main --fail-on bare     # только добавленные строки
Коды выхода: 0 чисто, 1 есть находки запрошенного класса, 2 аргументы.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

EXTS = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt",
        ".rb", ".sh", ".bash", ".zsh", ".yaml", ".yml", ".toml", ".sql", ".c", ".h", ".cpp"}
SKIP_DIRS = {".git", "node_modules", "dist", "build", ".venv", "venv", "__pycache__", ".mypy_cache",
             "vendor", "target", ".next", ".tox", "site-packages"}

LIMIT_WORD = (r"(?:max|min|limit|cap|timeout|deadline|ttl|expire|expiry|grace|backoff|interval|delay|"
              r"sleep|patience|budget|quota|threshold|batch|chunk|page_size|page|window|retr(?:y|ies|"
              r"ies_left)|attempt|depth|concurrency|worker|queue|buffer|maxsize|size|bytes|chars|"
              r"tokens|len|length|count|duration|age|keep|retention|horizon|period|freq|rate|"
              r"parallel|pool|precision|epsilon|tolerance|step|pause|gap|idle|stale|refresh|cooldown|"
              r"jitter|sample|probe|ping|wait|hold|lease|lock|fanout|shard|slice|segment|lookahead|"
              r"lookbehind|overflow|limit_bytes|cap_bytes)")
UNIT = r"(?:ms|us|s|sec|secs|seconds|min|mins|minutes|h|hr|hours|d|days|mb|kb|gb|bytes|chars|tokens)"
ASSIGN = re.compile(rf"\b[\w.]*{LIMIT_WORD}[\w.]*\s*(?::[^=]*)?[:=]\s*(-?\d[\d_]*(?:\.\d+)?)", re.I)
UNIT_LIT = re.compile(rf"\b\d[\d_]*(?:\.\d+)?\s*{UNIT}\b", re.I)
CALL = re.compile(rf"\b(?:setTimeout|setInterval|sleep|usleep|delay|retry|backoff|wait|pause)"
                  rf"\s*\(\s*[^)]*?\b(\d[\d_]*(?:\.\d+)?)", re.I)
CONVERSION = re.compile(r"(?:[*\/]\s*(?:100|1000|1024|60|3600)\b)|(?:\b(?:100|1000|1024)\s*[*\/])")
TRIVIAL = {"0", "1", "2"}

REASON = re.compile(
    r"(потому|поэтому|из-за|так как|т\.к\.|иначе|без этого|замер|замерен|мер[иея]|измерен|"
    r"лог|наблюда|видели|инцидент|репро|воспроизв|тест|спека|специфик|докум|вендор|провайдер|"
    r"клиент|sla|429|retry-after|запас|подушк|округл|эксперимент|бенч|benchmark|measured|"
    r"observed|because|since|otherwise|empirical|profile|почему|выбран|подобран|согласован|"
    r"требует|нужен для|стоит|упирается|упирались|падал|таймаут провайдера|"
    r"tuned|calibrat|validat|verified|profil|pinned|per spec|per docs)", re.I)
REF = re.compile(r"(#\d{2,}|https?://|[A-Z]{2,}-\d+|\b[0-9a-f]{7,40}\b|\b\d{4}-\d{2}-\d{2}\b"
                 r"|\b[\w.-]+/[\w.-]+|\b[\w-]+\.(?:md|txt|log|json|ya?ml)\b)")
COMMENT = re.compile(r"(#|//|--|\*|/\*)\s*(\S.*)$")
COMMENT_ONLY = re.compile(r"^\s*(#|//|--|\*|/\*)")


def strip_str(line):
    """Грубо убрать строковые литералы: число внутри текста ошибки - не лимит."""
    return re.sub(r"""(['"])(?:\\.|(?!\1).)*\1""", "''", line)


def hits_in(line):
    """Значения-лимиты в строке кода (без комментария)."""
    code = strip_str(line.split("#")[0] if "#" in line else line)
    found = []
    for rx in (ASSIGN, CALL, UNIT_LIT):
        for m in rx.finditer(code):
            num = m.group(m.lastindex or 0)
            found.append((num, m.group(0).strip()[:60]))
    return found


def comment_of(lines, idx, window):
    """Причина: хвост строки числа, иначе весь смежный блок комментариев выше (до window строк)."""
    same = COMMENT.search(lines[idx])
    if same:
        return same.group(2).strip()
    block = []
    for back in range(1, window + 1):
        if idx - back < 0:
            break
        line = lines[idx - back].rstrip()
        if not COMMENT_ONLY.match(line):
            break
        text = COMMENT.sub(r"\2", line).strip()
        if text:
            block.append(text)
    return "; ".join(reversed(block))[:300] if block else ""


def classify(value, line, reason):
    if value.lstrip("-") in TRIVIAL and not UNIT_LIT.search(line):
        return "исключено"
    if CONVERSION.search(line):
        return "исключено"
    if not reason:
        return "голое"
    return "обосновано" if (REASON.search(reason) or REF.search(reason)) else "комментарий"


def added_lines(mode, rev, paths):
    """Строки, добавленные в диффе: {путь: {номера}}. Плюс список файлов."""
    if mode == "staged":
        diff = subprocess.run(["git", "diff", "--unified=0", "--cached", "--", *paths],
                              capture_output=True, text=True).stdout
    else:
        diff = subprocess.run(["git", "diff", "--unified=0", f"{rev}...HEAD", "--", *paths],
                              capture_output=True, text=True).stdout
    out, cur = {}, None
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            cur = line[6:]
            out.setdefault(cur, set())
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if m and cur is not None:
                start, count = int(m.group(1)), int(m.group(2) or 1)
                out[cur].update(range(start, start + count))
    return out


def files_from(added, paths, mode):
    # An empty diff means no files in diff mode, not a request for a whole-tree scan.
    if mode != "all":
        return [Path(p) for p in added if Path(p).suffix in EXTS and Path(p).is_file()]
    if paths:
        found = []
        for p in paths:
            p = Path(p)
            if p.is_file():
                found.append(p)
            else:
                found += [f for f in p.rglob("*") if f.suffix in EXTS
                          and not any(part in SKIP_DIRS for part in f.parts)]
        return found
    return [f for f in Path(".").rglob("*") if f.suffix in EXTS
            and not any(part in SKIP_DIRS for part in f.parts)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*", default=["."])
    ap.add_argument("--since", help="только строки, добавленные с этой ревизии")
    ap.add_argument("--staged", action="store_true", help="только строки в индексе")
    ap.add_argument("--window", type=int, default=3, help="сколько строк выше искать причину")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--fail-on", choices=("bare", "commented", "none"), default="none")
    ap.add_argument("--exclude-tests", action="store_true")
    args = ap.parse_args()

    mode = "staged" if args.staged else ("since" if args.since else "all")
    added = added_lines(mode, args.since, args.paths) if mode != "all" else {}
    files = files_from(added, args.paths, mode)
    if args.exclude_tests:
        files = [f for f in files if "test" not in f.name.lower()]

    scanned = []
    report, counts = [], {"обосновано": 0, "комментарий": 0, "голое": 0, "исключено": 0}
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        scanned.append(str(path))
        rows = []
        for i, line in enumerate(lines):
            if mode != "all" and i + 1 not in added.get(str(path), set()):
                continue
            if COMMENT_ONLY.match(line):
                continue
            for value, where in hits_in(line):
                reason = comment_of(lines, i, args.window)
                klass = classify(value, line, reason)
                counts[klass] += 1
                if klass != "исключено":
                    rows.append({"file": str(path), "line": i + 1, "value": value,
                                 "where": where, "class": klass, "reason": reason[:200]})
        if rows:
            report.append({"file": str(path), "rows": rows})

    bad = counts["голое"] + (counts["комментарий"] if args.fail_on == "commented" else 0)
    if args.json:
        print(json.dumps({"counts": counts, "files": report, "mode": mode, "scannedFiles": scanned}, ensure_ascii=False, indent=1))
    else:
        print(f"# Лимиты: режим {mode}, прочитано файлов {len(scanned)}, с кандидатами {len(report)}")
        print(f"обосновано {counts['обосновано']}, с комментарием без причины {counts['комментарий']}, "
              f"голых {counts['голое']}, исключено {counts['исключено']}")
        for entry in report:
            print(f"\n## {entry['file']}")
            for r in entry["rows"]:
                print(f"  {r['line']:>5}  {r['class']:<12} {r['value']:<8} {r['where']}")
                if r["reason"]:
                    print(f"         причина: {r['reason']}")
    if args.fail_on != "none" and bad:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
