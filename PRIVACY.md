# Privacy

Research Desk is a set of instructions (skills) for Claude, plus a small reference checker that runs on your own machine in Claude Code and Cowork, and as a hosted service for the Claude apps. This page says what that means for your data.

## What Research Desk collects

Nothing. There is no tracking and no account. Its author receives no data from your use of it: not your drafts, not your references, not your conversations, not the fact that you used it.

## What it reads

When you use a skill, Claude reads what you put into the conversation: your draft, your bibliography, the papers and notes you share. Research Desk only tells Claude how to work with them.

## What leaves your machine or your conversation

- **Your conversation** is handled by Anthropic under the terms and privacy policy of the Claude product you are using. Research Desk does not change that.
- **The reference checker** (Claude Code and Cowork only) sends a reference's title, DOI or arXiv id, or a few search words, to five public services, with no account of yours: Crossref (`api.crossref.org`), arXiv (`export.arxiv.org`), OpenAIRE (`api.openaire.eu`), Semantic Scholar (`api.semanticscholar.org`) and OpenAlex (`api.openalex.org`). They see your IP address and the query, as with any request. The checker never receives your draft; it stores nothing and writes no files.
- **The hosted checker** (the Claude apps) is the same program, run by the author on a rented server (Fly.io, Frankfurt region). Claude sends it a reference's title, DOI or arXiv id, or a few search words; it asks Crossref, arXiv, OpenAIRE, Semantic Scholar and OpenAlex and returns the verdict. It keeps no copy of what it was asked: its log holds the name of the tool called, the status and the time taken, with the client address kept only in memory for a rate limit. It never receives your draft and has no account, cookie or identifier for you.
- **When neither checker is reachable**, the citation skill looks references up through Claude's web search: the same kind of query (a title, a DOI, an arXiv id) goes to the search provider. The related-work skill may search a topic phrase for a missing citation.
- The skills instruct Claude never to put sentences from your draft, or a description of your unpublished work, into a search.

## What you can do

- Use the skills without web search and without the checker: references are then marked `unchecked` and nothing is looked up.
- Delete a conversation in Claude to remove it, under the terms of your Claude product.

## Contact

Questions or concerns: open an issue at https://github.com/najikay/claude-research-skills/issues

Last updated: 2026-10-06.
