# Privacy

Research Desk is a set of instructions (skills) for Claude, plus a small hosted reference checker that the citation skill calls to look references up. This page says what that means for your data.

## What Research Desk collects

Nothing. There is no tracking and no account. Its author receives no data from your use of it: not your drafts, not your references, not your conversations, not the fact that you used it.

## What it reads

When you use a skill, Claude reads what you put into the conversation: your draft, your bibliography, the papers and notes you share. Research Desk only tells Claude how to work with them.

## What leaves your machine or your conversation

- **Your conversation** is handled by Anthropic under the terms and privacy policy of the Claude product you are using. Research Desk does not change that.
- **The reference checker** is a small web service run by the author on a rented server (Fly.io, Frankfurt region); its code is open at https://github.com/najikay/research-desk-checker. Claude sends it a reference's title, author names, year, DOI or arXiv id, a BibTeX text, or a few search words. To answer, it asks five public services, with no account of yours: Crossref (`api.crossref.org`), OpenAIRE (`api.openaire.eu`), arXiv (`export.arxiv.org`), Semantic Scholar (`api.semanticscholar.org`) and OpenAlex (`api.openalex.org`). It keeps no copy of what it was asked: its log holds the name of the tool called, the status and the time taken, with the client address kept only in memory for a rate limit. It never receives your draft and has no account, cookie or identifier for you. Its own statement is at https://github.com/najikay/research-desk-checker/blob/main/PRIVACY.md.
- **When the checker is not reachable**, the citation skill looks references up through Claude's web search: the same kind of query (a title, a DOI, an arXiv id) goes to the search provider. The related-work skill may search a topic phrase for a missing citation.
- The skills instruct Claude never to put sentences from your draft, or a description of your unpublished work, into a search.

## What you can do

- Use the skills without web search and without the checker: references are then marked `unchecked` and nothing is looked up.
- Delete a conversation in Claude to remove it, under the terms of your Claude product.

## Contact

Questions or concerns: open an issue at https://github.com/najikay/claude-research-skills/issues

Last updated: 2026-12-11.
