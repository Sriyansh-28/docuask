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

| Column | Meaning |
|---|---|
| `evidence` | Exact quotes from the documents. If there are several, separated by `\|\|`, any one of them is enough |
| `document` | The file in `corpus/` that the question is about |
| `part` | `tuning` is for trying things out. `final` is only scored at the end |
| `origin` | Who wrote the question and where the evidence comes from |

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
