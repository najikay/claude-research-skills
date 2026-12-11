# Changelog

## 0.4.5 (checker only) — 2026-12-11
- **Faster title checks.** The order is now Crossref, OpenAIRE, then arXiv. arXiv allows one call every three seconds, so it comes after the two fast indexes and is asked only when they did not verify the paper; it still catches the newest preprints.
- **A DOI no longer depends on OpenAlex alone.** When OpenAlex does not know a DOI or cannot answer, Crossref is asked (arXiv for an arXiv DOI). A verdict or lookup that came this way names its source.
- **`citation_neighbours` has a second road.** OpenAlex stays first (it can sort citing papers by citations), but its list queries draw on a small free daily credit; when it refuses, the reference list comes from Semantic Scholar or the list deposited at Crossref, and citing papers from Semantic Scholar, with a note that they are the most cited of the 100 it listed.
- **`/health` counts each outside service** for the day: answered, served from cache, rate-limited, failed. Counts only.
- A refused Semantic Scholar call is tried once more a second later.

## 0.4.4 (checker only) — 2026-12-11
- **No OpenAlex search at all.** OpenAlex's free search budget is small (100 a day per address, 1,000 with a key), so the last-resort title search moved to two broad indexes with no daily budget and no key: OpenAIRE (7,200 requests an hour), then Semantic Scholar as a second opinion. OpenAlex is asked only for works by DOI or id and their citations, which it does not charge for. The search counter, `OPENALEX_DAILY_SEARCHES` and the budget fields of `/health` are gone.
- **`not_found` rule.** Said when OpenAIRE answered and showed its whole list under that title (20 works or fewer) with nothing close, or when Semantic Scholar answered that no title is close. If neither could say so, the verdict is `unchecked` with the reason.
- `search_works` asks Crossref, then OpenAIRE.

## 0.4.3 (checker only) — 2026-12-11
- **Title searches moved to Crossref.** OpenAlex now charges searches against a small free daily budget and rate-limits anonymous searches under load, which made calls fail or hang. A reference is now looked up by title in Crossref (free, no budget), then arXiv; an OpenAlex search runs only when neither found the paper, and is counted and capped (`OPENALEX_DAILY_SEARCHES`). OpenAlex's free calls (DOI and id lookups, citations) are unchanged.
- **One search per reference.** The reprint and the original come back in one answer and the year is judged here; the second, year-filtered search is gone. The first author and year go into the Crossref query so the original ranks first.
- **Never a false `not_found`.** "Not found" is said only when OpenAlex's broad index answered; if only Crossref or arXiv could be asked, the verdict is `unchecked` and says why.
- **No hanging.** A rate-limited answer that asks for a long wait is reported at once; only a pause of 2 s or less is retried. arXiv's title search is skipped when its shared queue is longer than 8 s.
- **Answers are cached** for 12 hours. `search_works` asks Crossref first.
- Hosted service: **handshakes are no longer refused.** The 120-a-minute ceiling counted every message, and session handshakes alone (initialize, tools/list) arrive at about 260 a minute, so over half of all requests were answered "busy". That ceiling now applies to tool calls only; all messages together have a ceiling of 3,000 a minute.
- Hosted service: the daily ceiling is 6,000 tool calls (was 3,000); `/health` also shows today's OpenAlex searches.

## 0.4.2 — 2026-10-13
- **First use lands.** Every skill now ends its reply on one `Next:` line with the words to type next, and leaves something to keep:
  - citation-check: the fix list is a checklist to tick, in order (invented, orphans, mismatches, unverified support, style), plus a block of corrected entries rebuilt only from records it actually looked up; next, re-check after fixing.
  - research-litnote: a `Keep:` line (the file name, or the name to save the block under) and a `Next:` toward the next paper, paper-compare or related-work.
  - paper-compare: the "which to cite for what" lines again as a block to paste.
  - related-work: the draft as one block ready to paste; the `[citation needed]` list as a checklist with search phrases.
  - paper-critique: the three changes that matter most as a checklist; next, revise one and ask for that section to be reviewed again.
  - decision-matrix: a decision record to keep (`chosen:` empty, `revisit:` dated only if you gave a date); next, the reversible first step, and "rescore this" when something changes.
  - llm-council: the claims still to verify as a checklist.
- decision-matrix is described for methods, tools, datasets, designs and plans, no longer job offers (Career Desk compares offers).
- The README says what to type first.
- paper-compare says nothing from memory about a paper it has no text for, in the recommendation either; related-work's search phrases are never a known paper's title; citation-check's corrected entries never put a mismatched paper in place of the user's.
- **Evals re-based.** Each case's long checklist grader is split into single-check graders that restate the facts they check, plus one that the reply ends on a `Next:` line; a test checks that every skill asks for one. 0.4.1 and 0.4.2 were run side by side on the new graders (README); the earlier 1.00 figures are withdrawn.

## 0.4.1 — 2026-10-06
- The hosted checker has two hard ceilings for the whole service: 120 messages a minute in all and 3,000 tool calls a day; past them it refuses with a plain message (citation-check then falls back to web search). The health endpoint shows the day's count.

## 0.4.0 — 2026-10-06
- **The checker everywhere.** The reference checker now also runs as a hosted service (`research-desk-checker.fly.dev`), declared in the plugin beside the local one, so citation-check verifies references in the Claude apps, where 81 % of installs are. Same code, stateless, nothing stored, a rate limit per client; `hosting/` has the Dockerfile and the Fly config to run your own copy.
- A reference whose title OpenAlex cannot verify is searched again filtered to its year, then on arXiv by title: OpenAlex lists a 2025 reprint of *Attention Is All You Need* in place of the 2017 paper, which came back `partial`; it is now `verified` from arXiv.
- Tools carry a title and read-only annotations, so Claude can call them without a prompt per call.
- The eval case `citation-check-tools` was run once against the real hosted server (five lookups over the network): all five checks passed.

## 0.3.1 — 2026-10-05
- A privacy statement (`PRIVACY.md`), linked from the README and the manifest: what the plugin reads, the two public services the reference checker calls, and that nothing is collected.
- A new eval case, `citation-check-tools`, runs citation-check with the reference checker's tools answered by a recorded stand-in, so the route that uses the tools is tested too (the other cases run with no tools). No skill or server code changed.

## 0.3.0 — 2026-10-05
- Three new skills: **paper-compare** (papers side by side, no ranking across different benchmarks), **related-work** (a section drafted only from your own sources, with `[citation needed]` where one is missing) and **paper-critique** (a referee's read of your draft: claims against evidence, ranked, with fixes).
- Every skill is now complete in the Claude apps, where the bundled reference checker cannot run: citation-check verifies through web search when it is on and marks references `unchecked` otherwise, never `verified` from memory; notes and decisions come in the reply when there are no files to write.
- Skill descriptions rewritten in the words people use ("are these references real?", "review my draft"), each saying when the skill does not apply.
- llm-council says which kind of council it ran, and treats agreement between stances of one model as weaker than agreement between models.
- A test that every skill's frontmatter is valid YAML (an unquoted colon in a description silently drops the whole frontmatter).

## 0.2.1 — 2026-10-03
- Reference lookup: a DOI or arXiv id that resolves to another paper is reported as a mismatch (it was silently passed over).
- Titles with accents, LaTeX accents (`{\"u}`) or non-Latin scripts are matched (they were never found).
- A `partial` verdict: title agrees but the year is off or no authors were given.
- The server survives any input (non-object messages, bad params), writes UTF-8 on every platform, paces arXiv at one call per three seconds, retries once on 429/503, times out per request and per batch.
- BibTeX: nested braces, `@string` macros, `@comment`/`@preamble` skipped, duplicate citekeys flagged, one bad entry never spoils the batch.
- arXiv lookups return the DOI when arXiv records one; `refs: 0` / `cites: 0` are honoured.

## 0.2.0 — 2026-10-02
- `reference-lookup` MCP server (standard-library Python): verify a reference or a whole BibTeX against OpenAlex and arXiv, look up metadata, search works, citation neighbours.
- `citation-check` uses it; harder eval; offline tests and CI.

## 0.1.0 — 2026-10-02
- Four skills: citation-check, research-litnote, decision-matrix, llm-council. Evals, Apache-2.0.
