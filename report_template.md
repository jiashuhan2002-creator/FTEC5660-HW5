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

The two candidates are first scored on a 24-question stratified slice of `check.json` (four per kind); only the better one is scored on the full 100-question check set. A candidate is kept only if it beats the incumbent by at least 1.0 point (one question); otherwise it is discarded. The loop stops at five rounds, when `learn.json` is fully correct, when the check score reaches 98%, or when fewer than about 250 model calls remain. The analyst (`answer`) makes one call per question: it asks for the exact formula and its numeric value in JSON, evaluates the formula with the provided `calc()` (so arithmetic is exact), falls back to the JSON number if the formula cannot be parsed, and retries once in the plain answer format if neither works. A typical run uses about 1,330–1,390 of the 1,500 allowed calls: 180 for the two baseline scores, then 2×24 (screen) + 100 (check) + 80 (learn) for each kept round.

### 2. Check score per round and test score

{{CHECK_CHART}}

{{ROUNDS_TABLE}}

{{TEST_SUMMARY}}

{{PER_KIND_TABLE}}

### 3. What the loop learned about the public desk's house style

{{FINAL_INSTRUCTIONS}}

On the Harbour desk the recovered house style is:

- **change** — a percentage change against the earlier year, `(Y2 − Y1) / Y1 × 100`;
- **growth** — a compound annual growth rate over the span, `((Y2 / Y1) ** (1 / (Y2 − Y1)) − 1) × 100`, not the total change;
- **share change** — the difference between the two years' shares in percentage points, `(X2/Y2 − X1/Y1) × 100`;
- **by how much** — the absolute amount, `Y2 − Y1`, in the table's units;
- **average** — the arithmetic mean of the named years;
- **ratio** — `X / Y` in the stated year as a plain ratio, not multiplied by 100.

{{LEARNED_NOTES}}

### 4. One mistake the analyst still makes on `test.json`

{{RESIDUAL}}
