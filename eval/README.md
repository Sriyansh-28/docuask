# Eval set

`python eval/score.py` prints how well the search does. The README of the
project shows the result.

## Checking the questions by hand

Open `questions.csv` in Excel or Google Sheets. Each row has the question and,
next to it, the quote that should answer it. Write one of these in `checked`:

- `yes`: the question makes sense, and the quote answers it. If `answerable` is
  `no`, the documents really don't answer it.
- `drop`: it is wrong or unclear. The scorer then leaves it out.
- `no`: not looked at yet. Every question starts like this.

Save it as "CSV UTF-8", then run `python eval/score.py --readme`. That updates
the number of checked questions in the README.

If you dropped or changed a question, also run `python eval/gate.py --save`, because the
gate only compares questions that are still the same.

| Column | Meaning |
|---|---|
| `evidence` | Exact quotes from the documents. If there are several, separated by `\|\|`, any one of them is enough |
| `document` | The file in `corpus/` that the question is about |
| `part` | `tuning` is for trying things out. `final` is only scored at the end |
| `origin` | Who wrote the question and where the evidence comes from |

## What was tried

On the 91 tuning questions that have an answer. `python eval/compare.py` prints this
table again.

| Search | Contracts | Devices | Support | All | MRR | Recall@5 against before |
|---|---|---|---|---|---|---|
| BM25 + TF-IDF (before) | 67% | 65% | 90% | 74% | 0.57 | - |
| BM25 alone (now the fallback) | 73% | 71% | 90% | 78% | 0.56 | +4% (+1% to +9%) |
| Postgres full-text search | 77% | 61% | 87% | 75% | 0.57 | +1% (-8% to +10%) |
| **Meaning, bge-small-en-v1.5** (now) | 90% | 90% | 93% | 91% | 0.69 | +18% (+9% to +27%) |
| Meaning, all-MiniLM-L6-v2 | 80% | 87% | 97% | 88% | 0.66 | +14% (+4% to +25%) |
| Meaning, arctic-embed-xs | 83% | 84% | 90% | 86% | 0.66 | +12% (+3% to +22%) |
| Meaning, multilingual-e5-small | 73% | 81% | 93% | 82% | 0.64 | +9% (-2% to +20%) |
| bge fused with full-text search | 87% | 84% | 87% | 86% | 0.65 | +12% (+4% to +21%) |
| bge fused with BM25 | 93% | 84% | 90% | 89% | 0.67 | +15% (+9% to +23%) |

- The percentages are Recall@5. The last column compares both on the same questions,
  with a 95% interval.
- Search by meaning is clearly better than before. Which of the models is best is
  **not** clear: their differences are within the noise. bge was taken because it
  scored highest and fits the memory. MiniLM would be twice as fast.
- Full-text search is as good as the old search and not better. Mixing a keyword
  search into the vectors didn't help either. So neither was built in.
- The best of nine was picked on these questions, so part of its lead is luck. On the
  final half (`python eval/compare.py --final`) the gain is +7% (-3% to +18%), from 76%
  to 83%. It points the same way, but it is not proven there.

## The gate

`python eval/gate.py` fails when the search got worse than in `baseline.json` by more
than the noise. CI runs it on every push. If a change is worth a loss, run it with
`--save` and explain why in the pull request. The changed file shows which questions were
lost.

## Answers from a real LLM

`answers.py` asks a real LLM and saves every reply in `answers/`. The replies can then
be counted again without a key. It needs a free [Groq](https://console.groq.com/keys)
key. In PowerShell, from the project folder:

```powershell
$env:LLM_API_KEY = (Get-Credential -UserName groq -Message "Paste the Groq key as the password").GetNetworkCredential().Password
backend\.venv\Scripts\python.exe eval\answers.py --part final
backend\.venv\Scripts\python.exe eval\answers.py --part final --readme
```

The key only lives in that window and is never saved. A run takes about 25 minutes.
A free plan may not allow that many questions a day. Then it stops, and the same command
goes on the next day. Commit `answers/final.jsonl` afterwards.

## How the questions were made

- **Contracts.** Claude wrote them from CUAD's labels. "No answer" questions ask
  for a clause that has no label, and Claude searched the contract for its usual
  words too. That was needed: one contract had a sales target without a label.
- **Devices.** Claude wrote them while reading the pages. For "no answer"
  questions it searched all pages for the topic.
- **Support.** Real questions from doc2dial, with their spelling mistakes. The
  ones that only make sense inside their conversation were left out. "No answer"
  questions belong to pages that are not in this collection.
- A document's questions are all in the same half, so that nothing learned on
  the tuning half helps on the final one.

## Sources

`sources.csv` lists every document with its source. `build_corpus.py` shows how
they were picked. The texts are unchanged, apart from the removed menus and
layout of the FDA pages.

| Folder | Source | Licence |
|---|---|---|
| `contracts` | [CUAD v1](https://zenodo.org/records/4595826) by The Atticus Project, 20 of its 510 contracts | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| `support` | [doc2dial v1.0.1](https://doc2dial.github.io) by Feng et al., EMNLP 2020, 120 of its 488 pages, and 75 user questions | [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/) |
| `devices` | 56 pages of [fda.gov](https://www.fda.gov/medical-devices), as saved by the Internet Archive in September to December 2026 | Public domain, as US government work |

These are old or dated copies, for testing search. Don't use them as legal or
medical advice.
