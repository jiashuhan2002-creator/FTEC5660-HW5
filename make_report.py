#!/usr/bin/env python3
"""Fill the report section of README.md from history.csv and results.csv.

Run after hw5.py:
    python3 make_report.py
It draws docs/check_progress.png and replaces the text between
<!-- REPORT:START --> and <!-- REPORT:END --> in README.md.
"""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent
NAVY = "#142A3D"
GOLD = "#9A6A2F"
PAPER = "#FBF9F4"
GREY = "#8A8779"


def kind_of(question: str) -> str:
    q = question.strip().lower()
    if q.startswith("what was the change"):
        return "change"
    if q.startswith("what was the growth"):
        return "growth"
    if q.startswith("how did") and "as a share" in q:
        return "share"
    if q.startswith("by how much"):
        return "by how much"
    if q.startswith("what was the average"):
        return "average"
    if q.startswith("what was the ratio"):
        return "ratio"
    return "other"


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def chart(history: list[dict], test_score: float | None, out: Path) -> None:
    rounds, scores, kept = [], [], []
    for row in history:
        value = (row.get("check_score") or "").strip()
        if not value:
            continue
        rounds.append(int(float(row["round"])))
        scores.append(float(value))
        kept.append(str(row.get("kept", "")).strip().lower() in ("true", "1"))

    fig, ax = plt.subplots(figsize=(6.6, 2.45), dpi=220)
    fig.patch.set_facecolor(PAPER)
    ax.set_facecolor(PAPER)
    ax.plot(rounds, scores, color=NAVY, linewidth=1.6, zorder=2)
    for x, y, ok in zip(rounds, scores, kept):
        ax.scatter([x], [y], s=34, zorder=3,
                   facecolor=GOLD if ok else PAPER,
                   edgecolor=NAVY, linewidth=1.4)
    if test_score is not None:
        ax.axhline(test_score, color=GOLD, linestyle=(0, (4, 3)), linewidth=1.2, zorder=1)
        ax.text(rounds[-1] + 0.08, test_score + 1.2, f"test {test_score:.1f}%",
                color=GOLD, fontsize=7.2, ha="right", fontfamily="DejaVu Sans", weight="bold")
    ax.set_xticks(rounds)
    ax.set_xlim(min(rounds) - 0.25, max(rounds) + 0.35)
    lo = max(0, min(scores + ([test_score] if test_score is not None else [])) - 6)
    hi = min(100, max(scores + ([test_score] if test_score is not None else [])) + 5)
    ax.set_ylim(lo, hi)
    ax.set_xlabel("Round (0 = initial instructions, before any learning)",
                  fontsize=7.4, color="#3A3A34", fontfamily="DejaVu Sans")
    ax.set_ylabel("Check accuracy (%)", fontsize=7.4, color="#3A3A34", fontfamily="DejaVu Sans")
    ax.grid(axis="y", color="#D8D2C3", linewidth=0.6, zorder=0)
    ax.tick_params(labelsize=7, colors="#3A3A34", length=2.5)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#B9B2A0")
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout(pad=0.4)
    fig.savefig(out, facecolor=PAPER)
    plt.close(fig)


def fmt(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".") if abs(x - round(x)) > 1e-9 else f"{x:.1f}"


def main() -> None:
    history = read_csv(ROOT / "history.csv")
    results = read_csv(ROOT / "results.csv")
    instructions = (ROOT / "best_instructions.txt").read_text(encoding="utf-8").strip()

    correct = sum(int(float(r["correct"])) for r in results)
    total = len(results)
    test_score = 100 * correct / max(total, 1)
    chart(history, test_score, ROOT / "docs" / "check_progress.png")

    # ---- rounds table -----------------------------------------------------
    rows = ["| Round | Check score | Status | Δ vs. previous best |", "|---:|---:|:---:|---:|"]
    best = None
    for row in history:
        value = (row.get("check_score") or "").strip()
        if not value:
            continue
        score = float(value)
        deltas = "—" if best is None else f"{score - best:+.0f}"
        if best is None:
            note = "baseline"
        else:
            note = "kept" if str(row.get("kept", "")).lower() in ("true", "1") else "discarded"
        rows.append(f"| {row['round']} | {score:.1f}% | {note} | {deltas} |")
        if best is None or score > best:
            best = score
    rounds_table = "\n".join(rows)

    # ---- test summary -----------------------------------------------------
    grade = 75 * min(1.0, max(0.0, (test_score / 100 - 0.55) / (0.85 - 0.55)))
    test_summary = (f"**Test score: {correct}/{total} ({test_score:.1f}%)** — "
                    f"Task 1 estimated at **{grade:.1f}/75**.")

    # ---- per-kind table ---------------------------------------------------
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in results:
        groups[kind_of(row["question"])].append(row)
    lines = ["| Kind | Questions | Correct | Accuracy |", "|---|---:|---:|---:|"]
    for kind in ("change", "growth", "share", "by how much", "average", "ratio", "other"):
        if not groups.get(kind):
            continue
        g = groups[kind]
        c = sum(int(float(r["correct"])) for r in g)
        lines.append(f"| {kind} | {len(g)} | {c} | {100 * c / len(g):.0f}% |")
    per_kind_table = "\n".join(lines)

    final_block = "```text\n" + instructions + "\n```"

    # ---- residual mistake -------------------------------------------------
    wrong = [r for r in results if not int(float(r["correct"]))]
    if wrong:
        def gap(r: dict) -> float:
            try:
                return abs(float(r["model_answer"]) - float(r["correct_answer"])) / max(abs(float(r["correct_answer"])), 1e-9)
            except (TypeError, ValueError):
                return 1.0
        worst = max(wrong, key=gap)
        residual = (
            f"Examples still wrong on `test.json` ({len(wrong)} of {total}). "
            f"The largest miss is `{worst['id']}`: *{worst['question']}* — the analyst answered "
            f"**{worst['model_answer']}**, the desk expects **{worst['correct_answer']}**.\n\n"
            f"<!-- Explain this mistake here: which column, which definition, or which sign was wrong. -->"
        )
    else:
        residual = "No mistakes on `test.json`."

    template = (ROOT / "report_template.md").read_text(encoding="utf-8")
    notes_path = ROOT / "docs" / "learned_notes.md"
    notes = notes_path.read_text(encoding="utf-8").strip() if notes_path.is_file() else \
        "<!-- One short paragraph: which rules the loop found correctly and which rule is still slightly off. -->"
    filled = (template
              .replace("{{CHECK_CHART}}", "![Check accuracy by round](docs/check_progress.png)")
              .replace("{{ROUNDS_TABLE}}", rounds_table)
              .replace("{{TEST_SUMMARY}}", test_summary)
              .replace("{{PER_KIND_TABLE}}", per_kind_table)
              .replace("{{FINAL_INSTRUCTIONS}}", final_block)
              .replace("{{LEARNED_NOTES}}", notes)
              .replace("{{RESIDUAL}}", residual))

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    start, end = "<!-- REPORT:START -->", "<!-- REPORT:END -->"
    if start in readme and end in readme:
        head = readme.split(start)[0]
        tail = readme.split(end)[1]
        readme = f"{head}{start}\n{filled.strip()}\n{end}{tail}"
    else:
        readme = readme.rstrip() + f"\n\n{start}\n{filled.strip()}\n{end}\n"
    (ROOT / "README.md").write_text(readme, encoding="utf-8")
    print(f"test {correct}/{total} ({test_score:.1f}%), grade est. {grade:.1f}/75")
    print("remaining mistakes by kind:",
          json.dumps({k: sum(1 for r in v if not int(float(r['correct']))) for k, v in groups.items()}))


if __name__ == "__main__":
    main()
