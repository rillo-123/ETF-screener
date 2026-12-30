# Viral swarm dialogue

## User

we were trying  a virus swarn approach

## Assistant

I found it in the Stock Screener’s **Swarm** tab. Virus-like agents jump between tickers using mutable EMA and RSI rules. Historical returns change their energy. Agents with enough energy split and mutate, and the dashboard saves the ten best-performing genomes after each run. [Current state](plan/current-state.md#L316)

The notes leave off at verifying that agents only use data available at each replay step and checking whether the winning genomes yield clear hold and jump rules. Is that the part you wanted to pick up? [Next steps](plan/next-steps.md#L37)

## User

no not that, check the branch name for a clue

## Assistant

Found it. `feature/viral-swarm` is checked out in a [separate worktree](/home/ren/ETF-screener-viral-swarm). The current workspace is on `feature/kronos-research`.

Both branches point to `50026f9`. The viral-swarm worktree is clean, and its reflog shows only branch creation. The branch name is there, but I couldn’t find any implementation specific to it.

## User

can we save this dialouge

## Assistant

Saved your messages and my replies in [viral-swarm-dialogue.md](viral-swarm-dialogue.md) in the current workspace.

## User

ok great, we made some rules for the viruses also

## Viral swarm rules recovered from the December 25 discussion

- **Ticker attachment.** A virus attaches to a ticker only when its infection rule passes. Tickers follow their historical price series independently of the viruses attached to them.
- **Energy and reproduction.** A rising ticker lets the attached virus gain energy and reproduce. On a falling ticker, the virus loses energy from the decline and pays rent to stay attached. At zero energy, it dies.
- **The soup and random jumps.** A free virus attempts a jump by sampling a ticker at random. It attaches only if the sampled ticker matches that virus’s DSLX DNA at the time of the attempt. If the ticker fails the rule, the virus stays in the soup. Free viruses use up energy while in the soup and die at zero. How often they sample is undecided.
- **Children staying with the parent.** We discussed letting children stay temporarily at an upkeep cost to the parent. If the parent's energy falls below a threshold, the children leave for the soup.
- **Genome and mutation.** The genome should reflect the DSLX entry rule. Children can inherit small changes. We discussed bounded changes to thresholds such as ATR, volume, and RSI as a starting point.

The proposed first test used DSLX compression breakout for infection and compared swarm-prioritized entries with plain DSLX entries using the same sizing and exits. Starting with one virus per ticker, paying for births from the parent's energy, and deferring mutation and child upkeep in the first test were suggestions. The discussion left the numerical thresholds and costs open.

## User clarification

the phrase "looking for an eligible ticker" is interesting, it must at that time find a ticker that matches its DNA, a virus must jump randomly,so jump is not a guaranteed success, i have not decided upon a sample frequency yet,
