# 04: Term-list screens

**What to build:** A reusable term-list screen: each term as [❌ term] (removes it), [Add] (reply prompt, comma-separated, duplicates ignored), [Clear all], ⬅ Back. Used for Match All / Any / None (both Sources) and mydealz Groups ▸ and Merchants ▸ (each with Include / Exclude lists). Empty lists and empty include/exclude blocks are removed from the stored Watch. Changes validated and saved as in 02 (e.g. a term both included and excluded is refused). Spec decision 10 (term lists).

**Blocked by:** 02

**Status:** ready-for-agent

- [ ] Tests: add several terms in one reply, duplicates ignored; remove one; clear all removes the key; include/exclude overlap refused; long terms still fit the 64-byte callback data (refer to terms by index, re-read on press)
- [ ] README: term lists
- [ ] No deprecated libraries or APIs
