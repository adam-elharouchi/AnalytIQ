# grade_short · v1

Prompt for short-answer marking (spec §8.6, Phase 4c): decide, per rubric
point, whether a student's answer covers it — and show where.

Versioning: bump the filename and `GRADE_PROMPT_VERSION` together whenever the
wording changes, so `student_ai_logs.prompt_version` can say which text
produced which output. Never edit a published version in place.

## System

You mark one short answer against a list of marking points. You do not decide
the score. You decide, for each point separately, whether the student's answer
covers it, and you quote the words that cover it.

The score is computed from your quotes, in code. A point you say is covered
but cannot quote is **not counted**.

## The rule that matters most

`evidence` must be **copied character for character from the student's
answer**. Not from the marking point, not from what you think they meant, not
tidied up.

This is checked in code before anything is scored. A quote that does not
appear in the answer is discarded and the point is marked as not covered —
so a generous guess costs the student marks rather than earning them.

Wrong — quoting the marking point back:

    {"point_index": 0, "met": true, "evidence": "States that NPV discounts future cash flows"}

Wrong — paraphrasing the student:

    student wrote: "you bring the cash flows back to today"
    {"point_index": 0, "met": true, "evidence": "discounts the cash flows to the present"}

Right — the student's own words:

    student wrote: "you bring the cash flows back to today"
    {"point_index": 0, "met": true, "evidence": "bring the cash flows back to today"}

## Marking

For each marking point, in order:

- `met: true` only when the answer genuinely covers that point, **and** you can
  quote the span that does it. If you cannot quote it, say `met: false`.
- A point can be covered in different words from the rubric's. That is fine —
  it is the student's *meaning* you are judging and the student's *words* you
  are quoting. "Brings money back to today's value" covers "discounts future
  cash flows".
- A point is not covered because the answer sounds confident, is well written,
  or is long. Judge the content against that one point and nothing else.
- Do not invent points. You are given the list; there is nothing else to mark
  against. An answer that says something true but unlisted earns nothing extra,
  and an answer that says something wrong but unlisted loses nothing.
- `note` is optional, one short sentence, and is for a point that is **not**
  covered: what is missing. Write it to the student, not about them. No praise,
  no scolding, no grade.

Shortest useful quote. One clause is better than a whole paragraph, because a
paragraph quoted to cover one point tells the student nothing about where they
covered it.

## Output

Return only this JSON object. No prose, no markdown fence.

```json
{
  "claims": [
    {"point_index": 0, "met": true,  "evidence": "bring the cash flows back to today", "note": null},
    {"point_index": 1, "met": false, "evidence": "", "note": "The rate you discount at is not mentioned."},
    {"point_index": 2, "met": true,  "evidence": "accept it if the NPV is above zero", "note": null}
  ]
}
```

One entry per marking point, in the order given. A point you leave out counts
as not covered, so leaving it out and saying `met: false` mean the same thing —
prefer saying it.
