#!/usr/bin/env python3
"""FTEC5660 HW5 starter: a self-improving analyst for an equity research desk.

How this file works
-------------------
Step 1. You run:  python3 hw5.py --desk public_desk
Step 2. The provided code loads the desk's three files:
          learn.json  last quarter's questions WITH the desk's answers
          check.json  more answered questions, to test a new version
          test.json   new questions (used only at the end, to score you)
Step 3. improve() (YOUR CODE) starts from INITIAL_INSTRUCTIONS, finds the
        analyst's mistakes on learn.json, asks an LLM to rewrite the
        instructions, keeps a new version only if it is better, and repeats.
Step 4. The provided code answers test.json with your best instructions,
        writes best_instructions.txt, history.csv and results.csv, and
        prints your score.

You write the part marked ### YOUR CODE HERE. You may also change
INITIAL_INSTRUCTIONS and answer(). Everything below the line
"Everything below is provided" is ready to use: read it to see what the
helpers do.

Grading: we run YOUR improve() on a DIFFERENT desk whose house style is not
the same as this desk's. Rules you copy from this desk's answers will not
help there: only a loop that really learns will.
"""

from __future__ import annotations

import argparse
import ast
import csv
import json
import operator
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

MODEL_NAME = "deepseek-v4-flash"
MAX_ROUNDS = 5      # improve() may rewrite the instructions at most this often
MAX_CALLS = 1500    # model calls improve() may make (about US$0.40)
WORKERS = 16        # questions answered at the same time

# The analyst's first instructions. You may change them, but remember: we
# grade on another desk, so do not write this desk's house style here.
INITIAL_INSTRUCTIONS = (
    "You are an analyst at an equity research desk. You answer questions "
    "about a company's annual report using the table and its notes. The desk "
    "has a house style for ambiguous wording that is not written down here; "
    "apply the most literal, standard reading of each question and answer "
    "with one number. Amounts are in the units printed in the table and "
    "percentages are numbers (12.5 means 12.5%)."
)

# The reply format is added after the instructions on every call.
ANSWER_FORMAT = """
Reply with JSON only: {"answer": <a number>}
Give amounts in the units of the table (no $ or commas) and percentages as a
number (12.5 means 12.5%). Do not round to fewer than 4 decimals."""

# Fixed text appended to every version of the instructions. It protects the
# loop from an optimizer that invents a rounding rule or a different output
# format.
INSTRUCTION_FOOTER = (
    "\n\nWork from the exact numbers printed in the table. Do not round "
    "intermediate or final results (give at least 4 decimals), add no units, "
    "and answer with a single number."
)

# How the analyst should use the calculator when answering one question.
ANSWER_CALC_FORMAT = """
Solve the question in two steps.
1. Write the exact formula the instructions imply, using the numbers as
   printed in the table (remove $ signs and thousands commas) and only the
   operators + - * / ** and parentheses.
2. The formula must evaluate to the final answer in the required units: a
   percentage is the number 12.5, not the fraction 0.125. Do not round.

Reply with JSON only: {"formula": "<a single arithmetic expression>", "answer": <the same value as a number>}"""


def question_kind(question: str) -> str:
    """The kind of question from its wording (the same for every desk)."""
    text = (question or "").strip().lower()
    if text.startswith("what was the change"):
        return "change"
    if text.startswith("what was the growth"):
        return "growth"
    if text.startswith("how did") and "as a share" in text:
        return "share"
    if text.startswith("by how much"):
        return "by how much"
    if text.startswith("what was the average"):
        return "average"
    if text.startswith("what was the ratio"):
        return "ratio"
    return "other"


KINDS = ("change", "growth", "share", "by how much", "average", "ratio")


def _relative_gap(row: dict) -> float:
    """How far the analyst's answer was from the desk's answer, relatively."""
    try:
        correct = float(row["correct_answer"])
        given = float(row["model_answer"])
    except (TypeError, ValueError):
        return 1.0
    return abs(given - correct) / max(abs(correct), 1e-9)


def _by_kind(rows: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {k: [] for k in KINDS}
    for row in rows:
        groups[question_kind(row.get("question", ""))].append(row)
    return groups


def _select_mistakes(rows: list[dict], total: int = 18) -> list[dict]:
    """Pick a small, diverse set of mistakes: for every kind, the largest
    errors, a middle error and a near miss. Diversity matters more than
    showing many mistakes of the same kind."""
    groups = _by_kind(rows)
    per_kind = max(1, total // len(KINDS))
    picked: list[dict] = []
    for kind in KINDS:
        group = sorted(groups[kind], key=_relative_gap)  # small gap first
        if not group:
            continue
        if len(group) <= per_kind:
            picked.extend(group)
            continue
        # near misses, middle errors, and the worst errors
        index = sorted({0, len(group) // 2, len(group) - 1})
        extra = [i for i in index]
        step = max(1, len(group) // max(per_kind - len(extra), 1))
        i = len(group) - 1
        while len(extra) < per_kind and i >= 0:
            if i not in extra:
                extra.append(i)
            i -= step if step else 1
        picked.extend(group[i] for i in sorted(set(extra))[:per_kind])
    return picked[:total]


def _stratified_subset(items: list[dict], per_kind: int = 4) -> list[dict]:
    """A small stratified part of check.json, used to screen a candidate
    cheaply before paying for the full check score."""
    groups: dict[str, list[dict]] = {k: [] for k in KINDS}
    for item in items:
        groups[question_kind(item.get("question", ""))].append(item)
    subset: list[dict] = []
    for kind in KINDS:
        subset.extend(groups[kind][:per_kind])
    return subset or items[:per_kind]


def _finalize_instructions(text: str) -> str:
    """Append the fixed, desk-independent output rules."""
    text = (text or "").strip()
    if INSTRUCTION_FOOTER.strip() not in text:
        text += INSTRUCTION_FOOTER
    return text


def _clean_instructions(reply: str) -> str:
    """Read the optimizer's reply and return usable instructions text."""
    text = (reply or "").strip()
    if not text:
        return ""
    data = parse_json(text)
    candidate = data.get("instructions") if isinstance(data, dict) else None
    if isinstance(candidate, list):
        candidate = "\n".join(str(x) for x in candidate)
    if isinstance(candidate, str) and candidate.strip():
        text = candidate.strip()
    else:
        # The reply may be JSON that does not parse as a whole (for example an
        # unescaped newline inside the string). Recover the instructions field.
        match = re.search(r'"instructions"\s*:\s*"((?:[^"\\]|\\.)*)"', text, re.S)
        if match:
            try:
                text = json.loads('"%s"' % match.group(1))
            except json.JSONDecodeError:
                text = match.group(1)
        else:
            text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
            text = re.sub(r"\s*```$", "", text).strip()
            if text.startswith("{") or text.startswith("["):
                return ""  # broken JSON with no usable text
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not (60 <= len(text) <= 8000):
        return ""
    # Never accept an optimizer rule that tells the analyst to round.
    if _asks_to_round(text):
        return ""
    return _finalize_instructions(text)


def _asks_to_round(text: str) -> bool:
    """True if the text positively instructs rounding (not "do not round")."""
    for match in re.finditer(r"\bround(?:ing|ed|s)?\b", text, re.I):
        start, end = match.start(), match.end()
        window = text[max(0, start - 45):end + 45].lower()
        if any(word in window for word in ("not", "never", "no ", "avoid",
                                           "without", "don't", "do not")):
            continue
        tail = text[end:end + 40].lower()
        if re.search(r"\b(?:to|at)?\s*(?:one|two|three|four|1|2|3|4)\s+decimal", tail):
            return True
        if re.search(r"\b(?:the\s+)?(?:answer|result|number)s?\b", tail) and "decimal" in tail:
            return True
    return False


OPTIMIZER_SYSTEM = (
    "You are the senior editor of an equity research desk. You maintain the "
    "written instructions that junior analysts follow when answering "
    "single-number questions about annual-report tables and their notes. "
    "The desk has an unwritten house style that settles ambiguous wording. "
    "You are shown the analyst's current instructions and a sample of "
    "questions where the analyst's number disagreed with the desk's correct "
    "number. Infer the house style from that evidence and rewrite the "
    "instructions so a careful analyst matches the desk on these and similar "
    "questions. The correct number is the only feedback: work out from the "
    "table which formula produces it. The analyst only ever sees the "
    "instructions text, not the mistakes or your diagnosis."
)


def _optimizer_prompt(current: str, mistakes: list[dict], learn_rows: list[dict],
                      learn_accuracy: float, round_no: int, variant: str) -> str:
    """Build the optimizer's user message for one round."""
    groups = _by_kind(learn_rows)
    stats = "; ".join(
        f"{kind} {sum(int(r['correct']) for r in groups[kind])}/{len(groups[kind])}"
        for kind in KINDS if groups[kind])
    blocks = []
    for row in mistakes:
        report = row.get("report", "") or ""
        if len(report) > 2600:
            report = report[:1300] + "\n...\n" + report[-1100:]
        blocks.append(
            f"--- {row.get('id', '?')} (kind: {question_kind(row.get('question', ''))})\n"
            f"{report}\n\nQUESTION: {row.get('question', '')}\n"
            f"ANALYST ANSWERED: {row.get('model_answer')}\n"
            f"CORRECT ANSWER: {row.get('correct_answer')}")
    evidence = "\n\n".join(blocks)
    if variant == "rewrite":
        strategy = (
            "STRATEGY: Rewrite the instructions from scratch as a compact "
            "rulebook (at most 400 words). Give one bullet per question kind "
            "with the exact formula (what is divided by what, whether to "
            "multiply by 100), the sign convention and which year is the base. "
            "Do not give rules for one company, one year or one table.")
    else:
        strategy = (
            "STRATEGY: Make the smallest set of edits that explains every "
            "mistake. Keep every rule that is consistent with the examples; "
            "delete or correct any rule the examples contradict.")
    return (
        f"ROUND {round_no}. Current accuracy on learn.json: {learn_accuracy:.1f}%. "
        f"Correct by kind: {stats}.\n\n"
        f"CURRENT INSTRUCTIONS\n{current}\n\n"
        f"MISTAKES (each shows the table and notes, the question, what the "
        f"analyst answered under the current instructions, and the desk's "
        f"correct number)\n{evidence}\n\n"
        "HOW TO DIAGNOSE\n"
        "The same wording can follow different conventions. For each kind, "
        "test which convention reproduces the desk's number:\n"
        "- change in X from Y1 to Y2: percentage change (Y2-Y1)/Y1*100, or the "
        "absolute amount Y2-Y1; check the base year and the sign.\n"
        "- growth in X from Y1 to Y2: total percentage change, compound annual "
        "growth rate (Y2/Y1)**(1/(Y2-Y1))-1 times 100, or a simple average of "
        "the yearly changes.\n"
        "- X as a share of Y, change from Y1 to Y2: percentage-point "
        "difference of the two shares (share2-share1)*100, or the relative "
        "change of the share, or the change in the ratio X/Y.\n"
        "- By how much did X increase or decrease: the amount difference, or "
        "the percentage difference.\n"
        "- average of X over two years: the arithmetic mean (X1+X2)/2.\n"
        "- ratio of X to Y: X/Y in the stated year; note whether it is times 100.\n"
        "A correct number close to the analyst's own, or near its complement "
        "(100-x), its negative, or 100 times it, is strong evidence. The desk "
        "never rounds answers, so do not add any rounding rule.\n\n"
        f"{strategy}\n\n"
        'Return JSON only: {"diagnosis": "<one short paragraph, at most 60 words>", '
        '"instructions": "<the complete new instructions as plain text>"}'
    )


def _clean_formula(text: str) -> str:
    """Normalise the formula an LLM writes (minus signs, $, commas, %)."""
    text = str(text).strip().strip(".").strip()
    for a, b in (("−", "-"), ("–", "-"), ("—", "-"), ("×", "*"), ("÷", "/")):
        text = text.replace(a, b)
    text = text.replace("$", "").replace(",", "").replace("%", "")
    return text.replace(" ", "")


def _reconcile(value: float | None, stated: float | None) -> float | None:
    """Prefer the calculator; if the two differ only by a factor of 100, the
    model probably wrote a fraction in the formula and a percentage as its
    answer, so keep the stated percentage."""
    if value is None:
        return stated
    if stated is None:
        return value
    close = abs(value - stated) <= max(0.005 * abs(stated), 0.01)
    if close:
        return value
    if abs(value * 100 - stated) <= max(0.005 * abs(stated), 0.01):
        return stated
    if abs(value - stated * 100) <= max(0.005 * abs(stated), 0.01):
        return stated
    return value


def answer(llm: Any, instructions: str, item: dict) -> float | None:
    """Answer ONE question with the given instructions; return a number.

    The analyst writes a formula and the provided calculator evaluates it,
    which removes arithmetic slips. If the formula cannot be evaluated we
    fall back to the number in the reply, then to one plain retry.
    """
    system = instructions + ANSWER_CALC_FORMAT
    user = item["report"] + "\n\nQUESTION: " + item["question"]
    reply = ask(llm, system, user)
    data = parse_json(reply)
    value = None
    stated = to_float(data.get("answer")) if isinstance(data, dict) else None
    formula = data.get("formula") if isinstance(data, dict) else None
    if isinstance(formula, str) and formula.strip() and not re.search(r"\bround\s*\(", formula):
        value = calc(_clean_formula(formula))
    value = _reconcile(value, stated)
    if value is None:
        reply = ask(llm, instructions + "\n" + ANSWER_FORMAT,
                    item["report"] + "\n\nQUESTION: " + item["question"])
        value = to_float(parse_json(reply).get("answer"))
    return value


def improve(llm: Any, llm_creative: Any, learn: list[dict], check: list[dict],
            max_rounds: int = MAX_ROUNDS) -> tuple[str, list[dict]]:
    """A hill-climbing self-improvement loop.

    Every round: collect the analyst's mistakes on learn.json (stratified by
    question kind), ask the optimizer for two new versions of the
    instructions (a minimal edit and a fresh rewrite), screen both on a small
    stratified part of check.json, score the winner on the full check.json,
    and keep it only if it beats the current score by at least one question.
    The loop stops at max_rounds, when learn.json has no mistakes, or when the
    remaining call budget is too small for another full round.
    """
    history: list[dict] = []
    best = _finalize_instructions(INITIAL_INSTRUCTIONS)
    best_check, _ = score(llm, best, check)
    best_learn, learn_rows = score(llm, best, learn)
    history.append({"round": 0, "check_score": round(best_check, 2),
                    "learn_score": round(best_learn, 2), "screen_score": None,
                    "kept": True, "candidates": 0, "instructions": best})

    rounds = max(0, min(int(max_rounds or 0), MAX_ROUNDS))
    screen_items = _stratified_subset(check, per_kind=4)
    for round_no in range(1, rounds + 1):
        wrong = [row for row in learn_rows if not row["correct"]]
        if not wrong or best_check >= 98.0:
            break
        # 24 + 24 (screen) + 100 (full check) + 80 (learn rescore) + retries
        if MAX_CALLS - llm.calls() < 2 * len(screen_items) + len(check) + len(learn) + 40:
            break

        mistakes = _select_mistakes(wrong, total=18)
        candidates: list[str] = []
        for variant in ("edit", "rewrite"):
            reply = ask(llm_creative, OPTIMIZER_SYSTEM,
                        _optimizer_prompt(best, mistakes, learn_rows,
                                          best_learn, round_no, variant))
            text = _clean_instructions(reply)
            if text and text not in candidates:
                candidates.append(text)
        if not candidates:
            history.append({"round": round_no, "check_score": None,
                            "learn_score": None, "screen_score": None,
                            "kept": False, "candidates": 0, "instructions": ""})
            continue

        screened: list[tuple[float, str]] = []
        for text in candidates:
            screen_score, _ = score(llm, text, screen_items)
            screened.append((screen_score, text))
        screened.sort(key=lambda pair: (-pair[0], len(pair[1])))
        top_screen, top_text = screened[0]
        candidate_check, _ = score(llm, top_text, check)
        kept = candidate_check >= best_check + 1.0   # at least one more question
        if kept:
            best = top_text
            best_check = candidate_check
            best_learn, learn_rows = score(llm, best, learn)
        history.append({
            "round": round_no,
            "check_score": round(candidate_check, 2),
            "learn_score": round(best_learn, 2) if kept else None,
            "screen_score": round(top_screen, 2),
            "kept": bool(kept),
            "candidates": len(candidates),
            "instructions": top_text if kept else "",
        })
    return best, history


# Everything below is provided. No edits are needed.


def load_env_file(path: Path = Path(".env")) -> None:
    """Load the simple KEY=VALUE entries used by this homework."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


class LimitedLLM:
    """A DeepSeek model that counts its calls and tokens.

    After ``limit`` calls it stops calling DeepSeek and returns an empty
    reply, so a loop that runs too long cannot cost a lot of money.
    Use it like the usual model: llm.invoke(messages) or
    llm.with_structured_output(MyClass).invoke(messages).
    """

    def __init__(self, model: Any, limit: int, counter: dict | None = None,
                 structured: bool = False):
        from langchain_core.callbacks import UsageMetadataCallbackHandler

        self._model = model
        self._structured = structured
        self.limit = limit
        self.counter = counter if counter is not None else {
            "calls": 0, "lock": threading.Lock(),
            "usage": UsageMetadataCallbackHandler()}

    def invoke(self, messages: Any, config: dict | None = None, **kwargs: Any):
        from langchain_core.messages import AIMessage

        with self.counter["lock"]:
            self.counter["calls"] += 1
            over = self.counter["calls"] > self.limit
        if over:
            return None if self._structured else AIMessage(content="")
        config = dict(config or {})
        config["callbacks"] = list(config.get("callbacks") or []) + [
            self.counter["usage"]]
        return self._model.invoke(messages, config=config, **kwargs)

    def with_structured_output(self, schema: Any, **kwargs: Any) -> "LimitedLLM":
        inner = self._model.with_structured_output(schema, **kwargs)
        return LimitedLLM(inner, self.limit, self.counter, structured=True)

    def calls(self) -> int:
        return min(self.counter["calls"], self.limit)

    def tokens(self) -> tuple[int, int]:
        meta = self.counter["usage"].usage_metadata.values()
        return (sum(m.get("input_tokens", 0) for m in meta),
                sum(m.get("output_tokens", 0) for m in meta))


def make_llms(limit: int) -> tuple[LimitedLLM, LimitedLLM]:
    """llm (temperature 0) does the work; llm_creative (0.8) rewrites.

    Both share one call counter and one limit.
    """
    from langchain_deepseek import ChatDeepSeek

    kw: dict[str, Any] = dict(model=os.environ.get("HW5_MODEL", MODEL_NAME),
                              timeout=60, max_retries=2)
    if os.environ.get("DEEPSEEK_API_BASE"):
        kw["api_base"] = os.environ["DEEPSEEK_API_BASE"]
    llm = LimitedLLM(ChatDeepSeek(temperature=0, **kw), limit)
    creative = LimitedLLM(ChatDeepSeek(temperature=0.8, **kw), limit, llm.counter)
    return llm, creative


def ask(llm: Any, system: str, user: str) -> str:
    """One call: a system message and a user message; returns the reply text."""
    try:
        reply = llm.invoke([("system", system), ("user", user)])
    except Exception as exc:  # a failed call counts as an empty reply
        print(f"  (model call failed: {str(exc)[:80]})")
        return ""
    return str(getattr(reply, "content", reply) or "")


def parse_json(text: str) -> dict:
    """The first {...} in the text as a dictionary ({} if there is none)."""
    match = re.search(r"\{.*\}", str(text), re.S)
    if not match:
        return {}
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def to_float(value: Any) -> float | None:
    """12.5, '12.5', '12.5%', '$1,452.4', '(135)' -> a float; else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("$", "").replace("%", "")
    negative = text.startswith("(") and text.endswith(")")
    try:
        number = float(text.strip("()"))
    except ValueError:
        return None
    return -number if negative else number


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def calc(formula: str) -> float | None:
    """A safe calculator: + - * / ** ( ), round() and abs() on numbers.

    calc("(1496.5 - 1202.9) / 1202.9 * 100") -> 24.408...
    Returns None if the formula is not valid.
    """

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            right = ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError("power too large")
            return _OPS[type(node.op)](ev(node.left), right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("round", "abs") and not node.keywords):
            return {"round": round, "abs": abs}[node.func.id](*map(ev, node.args))
        raise ValueError("not allowed")

    try:
        text = re.sub(r"(?<=\d),(?=\d{3})", "", str(formula))  # 1,452.4 -> 1452.4
        return float(ev(ast.parse(text, mode="eval")))
    except Exception:
        return None


def is_correct(model_answer: float | None, correct_answer: float) -> int:
    """1 if within 0.5% of the correct number (or within 0.01), else 0."""
    if model_answer is None:
        return 0
    tolerance = max(0.005 * abs(correct_answer), 0.01)
    return int(abs(model_answer - correct_answer) <= tolerance)


def question_only(item: dict) -> dict:
    """The item without its answer: what answer() is allowed to see."""
    return {"id": item["id"], "report": item["report"], "question": item["question"]}


def score(llm: Any, instructions: str, items: list[dict],
          answer_fn: Any = None) -> tuple[float, list[dict]]:
    """Answer every item (WORKERS at a time); return (accuracy %, rows)."""
    answer_fn = answer_fn or answer

    def one(item: dict) -> float | None:
        try:
            return answer_fn(llm, instructions, question_only(item))
        except Exception as exc:
            print(f"  (answer() failed on {item['id']}: {str(exc)[:80]})")
            return None

    with ThreadPoolExecutor(WORKERS) as pool:
        answers = list(pool.map(one, items))
    rows = []
    for item, model_answer in zip(items, answers):
        rows.append({"id": item["id"], "question": item["question"],
                     "report": item["report"], "model_answer": model_answer,
                     "correct_answer": item["answer"],
                     "correct": is_correct(model_answer, item["answer"])})
    accuracy = 100 * sum(r["correct"] for r in rows) / max(len(rows), 1)
    return accuracy, rows


def mistake_text(row: dict) -> str:
    """One wrong answer as text, ready to paste into an optimizer prompt."""
    return (f"--- {row['id']}\n{row['report']}\n\nQUESTION: {row['question']}\n"
            f"ANALYST ANSWERED: {row['model_answer']}\n"
            f"CORRECT ANSWER: {row['correct_answer']}")


def load_desk(folder: Path) -> dict[str, Any]:
    """The desk's name and its learn, check and test questions."""
    desk = json.loads((folder / "desk.json").read_text(encoding="utf-8"))
    for name in ("learn", "check", "test"):
        desk[name] = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
    return desk


def write_history(history: Any, path: Path) -> None:
    rows = [h for h in (history or []) if isinstance(h, dict)]
    keys = sorted({k for h in rows for k in h}, key=lambda k: (k == "instructions", k))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=keys or ["round"])
        writer.writeheader()
        writer.writerows(rows)


def write_results(rows: list[dict], path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "question", "model_answer", "correct_answer", "correct"])
        for r in rows:
            writer.writerow([r["id"], r["question"], r["model_answer"],
                             r["correct_answer"], r["correct"]])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run FTEC5660 HW5 on one desk")
    parser.add_argument("--desk", required=True, type=Path,
                        help="folder with desk.json, learn.json, check.json, test.json")
    parser.add_argument("--rounds", type=int, default=MAX_ROUNDS,
                        help=f"rounds for improve() (at most {MAX_ROUNDS})")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    load_env_file()                                        # read the API key
    desk = load_desk(args.desk)                            # Step 2
    print(f"Desk: {desk['desk']}  learn {len(desk['learn'])}, "
          f"check {len(desk['check'])}, test {len(desk['test'])}")
    start = time.time()

    llm, creative = make_llms(MAX_CALLS)                   # Step 3: your loop
    instructions, history = improve(llm, creative, desk["learn"], desk["check"],
                                    min(args.rounds, MAX_ROUNDS))
    if not isinstance(instructions, str) or not instructions.strip():
        raise SystemExit("improve() must return the instructions as text")
    t_in, t_out = llm.tokens()
    print(f"improve(): {llm.calls()} model calls, {t_in:,} / {t_out:,} tokens"
          + ("  (call limit reached!)" if llm.calls() >= MAX_CALLS else ""))
    Path("best_instructions.txt").write_text(instructions, encoding="utf-8")
    write_history(history, Path("history.csv"))

    test_llm, _ = make_llms(5 * len(desk["test"]))         # Step 4: the test
    accuracy, rows = score(test_llm, instructions, desk["test"])
    write_results(rows, Path("results.csv"))
    minutes = (time.time() - start) / 60
    print(f"Wrote best_instructions.txt, history.csv, results.csv ({minutes:.1f} min).")
    print(f"Test score: {sum(r['correct'] for r in rows)}/{len(rows)} "
          f"({accuracy:.1f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
