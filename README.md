# FTEC5660 Homework 5: A Self-Improving Analyst

An equity research desk answers questions about company annual reports in its
own **house style**. For example, it may always answer "the change in revenue"
as a percentage, or "growth over three years" as an average per year. The
house style is **not written down anywhere**. New analysts learn it by being
corrected.

In this homework your LLM analyst learns the house style the same way. You
build a **self-improving loop** (Pattern 16, Learning and Adaptation; Tutorial
11, Part 3):

```
   instructions ──► answer last quarter's questions ──► compare with the desk
        ▲                                                       │
        │ keep the new version only if it scores better         ▼
   new instructions ◄────────── an optimizer LLM reads the mistakes
```

**We grade your loop, not your instructions.** Task 1 runs your `improve()`
on a different desk (also a research desk, with the same kinds of questions)
whose house style is different. Rules you copy by hand from this desk's
answers will not help there: only a loop that really learns will.

## The data

`public_desk/` is the Harbour Equity Research desk:

| File | Questions | What it is for |
| --- | --- | --- |
| `learn.json` | 80 | last quarter's questions **with the desk's answers**: find the mistakes here |
| `check.json` | 100 | more answered questions: test a new version here before you keep it |
| `test.json` | 100 | new questions, used only at the end to print your score |

Each question is about a **real** table and its notes from a company's annual
report (from the TAT-QA dataset, see below). One item looks like this (shortened):

```json
{
  "id": "L000",
  "report": "TABLE\n | 2019 | 2018\nPackaging | 110 | 102\n...\n\nTEXT\n[1] ...",
  "question": "What was the average Packaging over 2018 and 2019?",
  "answer": 106.0
}
```

`answer` is always a number: an amount in the units of the table, or a
percentage written as a number (12.5 means 12.5%). An answer is **correct** if
it is within 0.5% of the desk's number (or within 0.01). So **do not round**:
3.0 for 3.0221 is wrong. Watch for optimizer rules like "round to one decimal".

## Setup

You need **Python 3.10 or newer** (on a Mac, the built-in `python3` may be 3.9:
install a newer Python, e.g. from python.org, and use `python3.12 -m venv .venv`).

```bash
git clone <your fork's url>
cd FTEC5660-HW5
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
echo "DEEPSEEK_API_KEY=your_key_here" > .env
python3 hw5.py --desk public_desk
```

The starter runs as it is, without learning anything. It prints the score of
`INITIAL_INSTRUCTIONS` on `test.json` and writes:

- `best_instructions.txt`: the instructions your loop kept,
- `history.csv`: one row per round of your loop,
- `results.csv`: every test question with your answer and the desk's answer.

A full run with a working loop takes about 5-15 minutes and about US$0.30-0.50
of DeepSeek credit.

## What you write

In `hw5.py`:

| Part | Must you change it? | What it is |
| --- | --- | --- |
| `improve(llm, llm_creative, learn, check, max_rounds)` | **yes** (`### YOUR CODE HERE`) | your self-improving loop; returns `(best_instructions, history)` |
| `INITIAL_INSTRUCTIONS` | optional | where the loop starts (do **not** write this desk's house style here) |
| `answer(llm, instructions, item)` | optional | how the analyst answers one question; e.g. ask for a formula and compute it with `calc()` |

`llm` (temperature 0) answers the questions. `llm_creative` (temperature 0.8)
is for your optimizer, which writes new instructions. Useful helpers, all
provided:

| Helper | What it does |
| --- | --- |
| `score(llm, instructions, items)` | answers every item, returns `(accuracy %, rows)`; each row has `id`, `question`, `report`, `model_answer`, `correct_answer`, `correct` |
| `mistake_text(row)` | one wrong row as text, ready for your optimizer prompt |
| `ask(llm, system, user)` | one model call, returns the reply text |
| `parse_json(text)`, `to_float(x)` | read the model's JSON reply / a number |
| `calc(formula)` | a safe calculator: `calc("(169.8 - 157.5) / 157.5 * 100")` |

Limits (set in `hw5.py`, the same when we grade): at most **5 rounds** and
**1,500 model calls** in `improve()`. After 1,500 calls the model returns empty
replies, so stop before that. One `score()` on `check.json` is 100 calls.

## Data source

The tables and their notes come from TAT-QA (Zhu et al., "TAT-QA: A Question
Answering Benchmark on a Hybrid of Tabular and Textual Content in Finance",
ACL 2021, <https://github.com/NExTplusplus/TAT-QA>), licence CC BY 4.0. The
questions and the desks' answers were written for this course.

## Homework 5 solution

<!-- REPORT:START -->
### 1. The loop

```mermaid
flowchart LR
    A["INITIAL_INSTRUCTIONS"] --> B["Answer learn.json<br/>80 questions"]
    B --> C["Select 18 mistakes<br/>3 per question kind"]
    C --> D["Optimizer (temp 0.8)<br/>2 candidates: edit + rewrite"]
    D --> E["Screen each on a 24-question<br/>stratified slice of check"]
    E --> F["Score the winner on<br/>the full check.json (100)"]
    F -->|"beats best by ≥ 1 question"| G["Keep new instructions"]
    F -->|"otherwise"| H["Discard"]
    G --> B
```

**How it works.** Each round starts by scoring the current instructions on `learn.json` (80 questions) and taking the mistakes. To keep the optimizer's context small and broad, `_select_mistakes` groups the mistakes by the six question kinds and shows three of each — the largest error, a middle error and a near miss — for 18 examples in total; each example prints the table and notes (truncated to about 2,600 characters), the question, the analyst's number and the desk's correct number. The optimizer (`llm_creative`, temperature 0.8) receives the current instructions, the per-kind accuracy, those 18 mistakes and a generic checklist of the alternative conventions each kind of wording can follow (percentage vs amount, total change vs CAGR, percentage points vs relative change, and so on). It returns a diagnosis and a complete new instruction text in JSON; it is told to write rules for kinds of questions, never for one company or table, and never to add a rounding rule. Two candidates are requested per round — one that *edits* the current instructions minimally and one that *rewrites* them from scratch — and `_clean_instructions` rejects a reply that cannot be parsed or that introduces rounding.

The two candidates are first scored on a 24-question stratified slice of `check.json` (four per kind); only the better one is scored on the full 100-question check set. A candidate is kept only if it beats the incumbent by at least 1.0 point (one question); otherwise it is discarded. The loop stops at five rounds, when `learn.json` is fully correct, when the check score reaches 98%, or when fewer than about 250 model calls remain. The analyst (`answer`) makes one call per question: it asks for the exact formula and its numeric value in JSON, evaluates the formula with the provided `calc()` (so arithmetic is exact), falls back to the JSON number if the formula cannot be parsed, and retries once in the plain answer format if neither works. A typical run uses 600–1,400 of the 1,500 allowed calls: 180 for the two baseline scores, then 2×24 (screen) + 100 (check) + 80 (learn) for each kept round. The run reported here used 642 calls (606,777 input / 348,292 output tokens) and stopped after round 2 because `check.json` reached 100%.

### 2. Check score per round and test score

![Check accuracy by round](docs/check_progress.png)

| Round | Check score | Status | Δ vs. previous best |
|---:|---:|:---:|---:|
| 0 | 56.0% | baseline | — |
| 1 | 80.0% | kept | +24 |
| 2 | 100.0% | kept | +20 |

**Test score: 100/100 (100.0%)** — Task 1 estimated at **75.0/75**.

| Kind | Questions | Correct | Accuracy |
|---|---:|---:|---:|
| change | 25 | 25 | 100% |
| growth | 20 | 20 | 100% |
| share | 20 | 20 | 100% |
| by how much | 15 | 15 | 100% |
| average | 10 | 10 | 100% |
| ratio | 10 | 10 | 100% |

### 3. What the loop learned about the public desk's house style

```text
You are an analyst at an equity research desk. You answer questions about a company's annual report using the table and its notes. The desk has a house style for ambiguous wording. Apply these conventions, which override any ordinary informal reading:

- A question asking for the "change" in X from Y1 to Y2 means the percentage change from the value in Y1 (the base, first-named year) to the value in Y2 (the later, second-named year): (X_Y2 - X_Y1) / X_Y1 × 100. It is not the absolute amount difference. Preserve the sign.
- A question asking for the "growth" in X from Y1 to Y2 means the compound annual growth rate (CAGR) over the span, not the total percentage change and not an average of yearly growth rates: ((X_Y2 / X_Y1)^(1/(Y2 - Y1)) - 1) × 100. Use the difference between the year labels as the number of compounding intervals (for example, 2017 to 2019 is 2 intervals). Preserve the sign.
- A question asking how X as a share of Y changed from Y1 to Y2 means the percentage-point difference between the two shares, not the relative change in the share: (X_Y2 / Y_Y2 - X_Y1 / Y_Y1) × 100. Subtract the earlier-year share from the later-year share and preserve the sign. So a move from a 10% share to a 12% share is 2, not 20.
- For all other question phrasings (including "by how much", average, and ratio questions), use the most literal, standard reading.

Amounts are in the units printed in the table and percentages are numbers (12.5 means 12.5%). Work from the exact numbers printed in the table. Do not round intermediate or final results (give at least 4 decimals), add no units, and answer with a single number.
```

On the Harbour desk the recovered house style is:

- **change** — a percentage change against the earlier year, `(Y2 − Y1) / Y1 × 100`;
- **growth** — a compound annual growth rate over the span, `((Y2 / Y1) ** (1 / (Y2 − Y1)) − 1) × 100`, not the total change;
- **share change** — the difference between the two years' shares in percentage points, `(X2/Y2 − X1/Y1) × 100`;
- **by how much** — the absolute amount, `Y2 − Y1`, in the table's units;
- **average** — the arithmetic mean of the named years;
- **ratio** — `X / Y` in the stated year as a plain ratio, not multiplied by 100.

The loop recovered all three non-literal conventions explicitly: round 1 added the **change** and **growth** rules (check 56.0 → 80.0), and round 2 added the **share change** rule (80.0 → 100.0). The remaining three kinds — **by how much**, **average** and **ratio** — follow the literal reading from the baseline, and the final instructions say so. No convention was left mis-specified: the final instructions score 100/100 on `check.json` and 100/100 on `test.json`, with every kind at 100%.

### 4. One mistake the analyst still makes on `test.json`

No mistakes on `test.json`.
<!-- REPORT:END -->

### Reproducing the run

```bash
python3 hw5.py --desk public_desk      # writes best_instructions.txt, history.csv, results.csv
python3 make_report.py                  # redraws the chart and fills this section with the real numbers
```

`make_report.py` reads `history.csv` and `results.csv`, draws `docs/check_progress.png`, and rewrites the block above between the `REPORT` markers. It is a reporting helper only: grading runs `hw5.py` alone.

## Reflection (Task 3)

[`reflection.pdf`](reflection.pdf) — a plain-text reflection on the Homework 5 loop (1 page, 239 words); plain text also in [`reflection.txt`](reflection.txt).
